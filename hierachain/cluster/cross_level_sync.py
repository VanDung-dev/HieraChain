"""Submit Sub-chain proofs to MainChain without merging chain histories."""

from __future__ import annotations

import logging
import threading
import time
from _thread import RLock
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from typing import TYPE_CHECKING, Literal, Protocol, TypedDict, cast

from hierachain.cluster.cross_level_sync_types import (
    ConflictResolutionStrategy,
    CrossLevelSyncRequest,
    CrossLevelSyncStatus,
    ProofAnchorConflict,
    SyncConflict,
    SyncResult,
)
from hierachain.consensus.ordering.storage import _block_from_dict
from hierachain.core.proof_contract import (
    ProofBlock,
    ProofChain,
    find_proof_at_index,
    iter_proof_events,
    proof_covered_block,
)

if TYPE_CHECKING:
    from hierachain.hierarchical.main_chain.base import MainChain

logger = logging.getLogger(__name__)


class _BlockTip(Protocol):
    @property
    def index(self) -> int: ...

    @property
    def hash(self) -> str: ...

    @property
    def merkle_root(self) -> str: ...


class _BlockHistory(Protocol):
    def get_chain(self) -> Sequence[_BlockTip]: ...


class _SyncSubChain(ProofChain[ProofBlock], Protocol):
    def submit_proof_to_main(
        self, main_chain: object, /, *, zk_proof: bytes | None = None, allow_replacement: bool = False,
    ) -> bool: ...


class _ProofVerifier(Protocol):
    def verify(self, proof: bytes, public_inputs: dict[str, object], /) -> object: ...


class SyncStorage(Protocol):
    def save_block(self, block_data: dict[str, object]) -> bool: ...

    def get_block_by_index(self, index: int, chain_name: str | None = None) -> Mapping[str, object] | None: ...


class _SyncCounters(TypedDict):
    syncs_initiated: int
    syncs_completed: int
    syncs_failed: int
    blocks_synced_down: int
    blocks_synced_up: int
    proofs_verified: int
    conflicts_total: int
    conflicts_resolved: int


class SyncStats(_SyncCounters):
    status: str
    active_operations: int
    pending_conflicts: int
    connected_subchains: int
    mainchain_connected: bool


def _get_state_root(chain: object) -> str:
    """Get state root from chain."""
    get_root: Callable[[], str] | None = getattr(chain, "get_state_root", None)
    if callable(get_root):
        return get_root()
    height = _get_chain_height(chain)
    blocks = _get_blocks(chain, height - 1, height) if height else []
    if blocks:
        root: str | None = getattr(blocks[-1], "merkle_root", None)
        if root:
            return root
        if hasattr(blocks[-1], "hash"):
            return blocks[-1].hash
    raise RuntimeError("Chain does not expose a verifiable state root")


def _get_chain_height(chain: object) -> int:
    """Get current chain height."""
    get_count: Callable[[], int] | None = getattr(chain, "get_block_count", None)
    if callable(get_count):
        return get_count()
    history: _BlockHistory | None = getattr(chain, "blockchain", None)
    if history is not None:
        return len(history.get_chain())
    blocks: Sequence[_BlockTip] | None = getattr(chain, "chain", None)
    if blocks is not None:
        return len(blocks)
    raise RuntimeError("Chain does not expose its block height")


def _get_blocks(chain: object, from_idx: int, to_idx: int) -> Sequence[_BlockTip]:
    """Get blocks from chain."""
    get_blocks: Callable[[int, int], Sequence[_BlockTip]] | None = getattr(chain, "get_blocks", None)
    if callable(get_blocks):
        return get_blocks(from_idx, to_idx)
    history: _BlockHistory | None = getattr(chain, "blockchain", None)
    if history is not None:
        return history.get_chain()[from_idx:to_idx]
    blocks: Sequence[_BlockTip] | None = getattr(chain, "chain", None)
    if blocks is not None:
        return blocks[from_idx:to_idx]
    raise RuntimeError("Chain does not expose blocks for synchronization")


def _find_anchor_block(
    mainchain: object, subchain_id: str, state_root: str, proof_hash: str | None = None
) -> _BlockTip | None:
    """Find a finalized in-memory block containing the requested proof."""
    chain: list[_BlockTip] | None = getattr(mainchain, "chain", None)
    if not isinstance(chain, list):
        return None

    # ponytail: O(chain length) proof scan; add a finalized index if this path is hot.
    for block in chain:
        read_events: Callable[[], Iterable[Mapping[str, object]]] | None = getattr(block, "to_event_list", None)
        events: Iterable[Mapping[str, object]] = (
            read_events() if read_events is not None else getattr(block, "events", [])
        )
        for event in events:
            details = event.get("details", {})
            metadata = event.get("metadata", {})
            if (
                event.get("event") == "proof_submission"
                and isinstance(details, dict)
                and details.get("sub_chain_name") == subchain_id
                and (proof_hash is None or details.get("proof_hash") == proof_hash)
                and isinstance(metadata, dict)
                and metadata.get("latest_merkle_root") == state_root
            ):
                return block
    return None


def _derive_sync_cursor(mainchain: object, subchain_id: str) -> int | None:
    """Return the highest anchored block index recorded for a Sub-chain."""
    if mainchain is None:
        return None
    cursor: int | None = None
    for event in iter_proof_events(mainchain, subchain_id):
        details = event.get("details")
        metadata = event.get("metadata")
        if not isinstance(details, dict) or not isinstance(metadata, dict):
            continue
        if (
            event.get("event") == "proof_submission"
            and details.get("sub_chain_name") == subchain_id
        ):
            index = metadata.get("latest_block_index")
            if isinstance(index, int) and (cursor is None or index > cursor):
                cursor = index
    return cursor


def _verify_anchor_exists(
    mainchain: object, subchain_id: str, state_root: str, proof_hash: str | None = None
) -> bool:
    """Verify that the anchor survives a signed durable-storage readback."""
    block = _find_anchor_block(mainchain, subchain_id, state_root, proof_hash)
    storage: object = getattr(mainchain, "proof_storage", None)
    load_block: Callable[[int, str], Mapping[str, object] | None] | None = getattr(storage, "get_block_by_index", None)
    if block is None or not callable(load_block):
        return False
    try:
        name: str = getattr(mainchain, "name")
        trusted_keys: dict[str, bytes] = getattr(mainchain, "trusted_public_keys")
        stored = load_block(block.index, name)
        if not isinstance(stored, dict) or stored.get("hash") != block.hash:
            return False
        _block_from_dict(stored, trusted_keys)
        return True
    except Exception:
        logger.exception("Could not verify durable proof anchor for %s", subchain_id)
        return False


def _persist_proof_anchor(
    mainchain: MainChain, storage: object, subchain_id: str, state_root: str, proof_hash: str
) -> bool:
    """Finalize the proof and verify the persisted tip and newly appended blocks."""
    from hierachain.hierarchical.main_chain.proofs import _persist_main_chain_blocks

    if storage is None or storage is not getattr(mainchain, "proof_storage", None) or not all(
        callable(getattr(storage, name, None))
        for name in ("save_block", "get_block_by_index")
    ):
        return False

    with mainchain.lock:
        anchor = _find_anchor_block(mainchain, subchain_id, state_root, proof_hash)
        if anchor is None:
            if mainchain.finalize_block() is None:
                return False
            return _find_anchor_block(mainchain, subchain_id, state_root, proof_hash) is not None

        checkpoint = getattr(mainchain, "_verified_proof_tip", None)
        if not _persist_main_chain_blocks(mainchain):
            return False
        if checkpoint is not None and checkpoint[0] is storage and anchor.index < checkpoint[1]:
            return _verify_anchor_exists(mainchain, subchain_id, state_root, proof_hash)
        return True


# --- Resolution strategy lookup ---
_RESOLUTION_MAP: dict[ConflictResolutionStrategy, str] = {
    ConflictResolutionStrategy.MAINCHAIN_WINS: "Used MainChain state",
    ConflictResolutionStrategy.SUBCHAIN_WINS: "Used SubChain state",
    ConflictResolutionStrategy.LATEST_TIMESTAMP: "Used latest timestamp",
}


def _apply_resolution_strategy(
    conflict: SyncConflict,
    strategy: ConflictResolutionStrategy,
) -> bool:
    """Apply a conflict resolution strategy to a SyncConflict."""
    if strategy == ConflictResolutionStrategy.MANUAL:
        logger.warning("Manual conflict resolution required")
        return False

    resolution_msg = _RESOLUTION_MAP.get(strategy)
    if resolution_msg:
        conflict.resolution = resolution_msg
        conflict.resolved = True
        return True

    return False


def _subchain_overrides(
    strategy: ConflictResolutionStrategy,
    existing_event: Mapping[str, object],
    new_timestamp: float,
) -> bool | None:
    """Return True to replace an existing anchor, False to keep it, None if manual."""
    if strategy == ConflictResolutionStrategy.MANUAL:
        return None
    if strategy == ConflictResolutionStrategy.MAINCHAIN_WINS:
        return False
    if strategy == ConflictResolutionStrategy.SUBCHAIN_WINS:
        return True
    existing_timestamp = existing_event.get("timestamp", 0.0)
    if not isinstance(existing_timestamp, (int, float)):
        return True
    return new_timestamp >= existing_timestamp


def _verify_proof_with(
    verifier: _ProofVerifier, proof: bytes, public_inputs: dict[str, object]
) -> bool:
    """Verify a proof using a verifier instance."""
    if not verifier:
        return False
    result = verifier.verify(proof, public_inputs)
    is_valid: Callable[[], bool] | None = getattr(result, "is_valid", None)
    return is_valid() if is_valid is not None else bool(result)


def _get_chain_ref(
    chain_id: str,
    mainchain_ref: object,
    subchains: Mapping[str, _SyncSubChain],
) -> object:
    """Get chain reference by ID."""
    if chain_id == "mainchain":
        return mainchain_ref
    return subchains.get(chain_id)


class CrossLevelSyncManager:
    """
    Records Sub-chain proofs in MainChain. MainChain and Sub-chain blocks have
    separate histories, so raw MainChain blocks are not copied into Sub-chains.
    """

    def __init__(
        self,
        node_id: str,
        hierarchy_level: str = "subchain",
        batch_size: int = 100,
        sync_timeout: float = 30.0,
        conflict_strategy: ConflictResolutionStrategy = (
            ConflictResolutionStrategy.MAINCHAIN_WINS
        ),
        block_verifier: object = None,
        proof_verifier: _ProofVerifier | None = None,
        storage: SyncStorage | None = None,
    ) -> None:
        """
        Initialize CrossLevelSyncManager.

        Args:
            node_id: ID of this node.
            hierarchy_level: "mainchain" or "subchain".
            batch_size: Legacy option retained for caller compatibility.
            sync_timeout: Timeout for sync operations.
            conflict_strategy: How to resolve conflicts.
            block_verifier: Legacy option; parent blocks are not copied down.
            proof_verifier: Optional verifier for a supplied proof.
        """
        self.node_id: str = node_id
        self.hierarchy_level: str = hierarchy_level
        self.sync_timeout: float = sync_timeout
        self.conflict_strategy: ConflictResolutionStrategy = conflict_strategy
        self._proof_verifier: _ProofVerifier | None = proof_verifier
        self.storage: SyncStorage | None = storage

        # State
        self._status: CrossLevelSyncStatus = CrossLevelSyncStatus.IDLE
        self._state_lock: RLock = threading.RLock()
        self._active_operations: dict[CrossLevelSyncStatus, int] = {}
        self._batch_failed: bool = False
        self._current_request: CrossLevelSyncRequest | None = None
        self._pending_blocks: list[_BlockTip] = []
        self._conflicts: list[SyncConflict] = []
        self._sync_cursors: dict[str, int] = {}

        # Connected chains
        self._mainchain_ref: object = None
        self._subchains: dict[str, _SyncSubChain] = {}

        # Callbacks
        self._on_sync_complete: Callable[
            [SyncResult], None
        ] | None = None
        self._on_conflict: Callable[
            [SyncConflict], ConflictResolutionStrategy
        ] | None = None

        # Stats
        self._stats: _SyncCounters = {
            "syncs_initiated": 0,
            "syncs_completed": 0,
            "syncs_failed": 0,
            "blocks_synced_down": 0,
            "blocks_synced_up": 0,
            "proofs_verified": 0,
            "conflicts_total": 0,
            "conflicts_resolved": 0,
        }

        logger.info(
            f"CrossLevelSyncManager initialized "
            f"(level={hierarchy_level}, batch_size={batch_size})"
        )

    def connect_mainchain(self, mainchain: object) -> None:
        """Connect to the MainChain for sync operations."""
        self._mainchain_ref = mainchain
        if self.storage is not None and hasattr(mainchain, "proof_storage"):
            setattr(mainchain, "proof_storage", self.storage)
        logger.info("Connected to MainChain")

    def connect_subchain(self, subchain_id: str, subchain: _SyncSubChain) -> None:
        """Connect a Sub-chain for sync operations."""
        self._subchains[subchain_id] = subchain
        logger.info(f"Connected Sub-chain: {subchain_id}")

    def disconnect_subchain(self, subchain_id: str) -> None:
        """Disconnect a Sub-chain."""
        if subchain_id in self._subchains:
            del self._subchains[subchain_id]
            logger.info(f"Disconnected Sub-chain: {subchain_id}")

    def sync_from_mainchain(
        self,
        sub_chain_id: str,
        from_block: int = 0,
        to_block: int = -1,
    ) -> SyncResult:
        """Reject raw parent block copying while tracking aggregate activity."""
        with self._operation(CrossLevelSyncStatus.SYNCING_DOWN):
            return self._sync_from_mainchain(sub_chain_id, from_block, to_block)

    def _sync_from_mainchain(
        self, sub_chain_id: str, from_block: int, to_block: int,
    ) -> SyncResult:
        """Reject copying MainChain blocks into a Sub-chain's history."""
        start_time = time.time()
        self._increment_stat("syncs_initiated")

        validation_error = self._validate_connections(sub_chain_id)
        if validation_error:
            return self._handle_sync_failure(
                validation_error.error_message, start_time
            )

        return self._handle_sync_failure(
            "Raw MainChain block sync into a Sub-chain is unsupported; "
            "each chain has its own history and genesis.",
            start_time,
        )

    def sync_to_mainchain(
        self, sub_chain_id: str, proof: bytes | None = None
    ) -> SyncResult:
        """Submit a Sub-chain proof and track all overlapping operations."""
        with self._operation(CrossLevelSyncStatus.SYNCING_UP):
            return self._sync_to_mainchain(sub_chain_id, proof)

    def _sync_to_mainchain(
        self, sub_chain_id: str, proof: bytes | None = None,
    ) -> SyncResult:
        """
        Sync state from Sub-chain to MainChain (proof submission up).

        Args:
            sub_chain_id: Source sub-chain ID.
            proof: Optional pre-computed proof.

        Returns:
            SyncResult with operation outcome.
        """
        start_time = time.time()
        self._increment_stat("syncs_initiated")

        validation_error = self._validate_connections(sub_chain_id)
        if validation_error:
            return self._handle_sync_failure(
                validation_error.error_message, start_time
            )

        try:
            subchain = self._subchains[sub_chain_id]
            with getattr(subchain, "lock", None) or nullcontext():
                return self._sync_tip_to_mainchain(subchain, sub_chain_id, proof, start_time)

        except ProofAnchorConflict as exc:
            return self._handle_sync_failure(str(exc), start_time, conflicts_found=1)
        except Exception as e:
            logger.error("Sync to MainChain failed: %s", e)
            return self._handle_sync_failure(str(e), start_time)

    def _sync_tip_to_mainchain(
        self, subchain: _SyncSubChain, sub_chain_id: str, proof: bytes | None, start_time: float,
    ) -> SyncResult:
        latest_block = subchain.get_latest_block()
        if latest_block is None:
            return self._handle_sync_failure("Sub-chain has no block to synchronize", start_time)
        state_root = latest_block.merkle_root or latest_block.hash
        previous_block = (
            subchain.chain[-2] if len(subchain.chain) > 1 else None
        )
        public_inputs: dict[str, object] = {
            "old_state_root": (
                previous_block.merkle_root if previous_block is not None else "genesis"
            ),
            "new_state_root": state_root,
            "block_index": latest_block.index,
            "sub_chain_name": sub_chain_id,
        }

        if proof is not None:
            verifier: _ProofVerifier | None = self._proof_verifier or getattr(
                self._mainchain_ref, "zk_verifier", None
            )
            if verifier is None:
                return self._handle_sync_failure(
                    "No proof verifier configured", start_time
                )
            if not _verify_proof_with(verifier, proof, public_inputs):
                return self._handle_sync_failure(
                    "Proof verification failed", start_time
                )
            self._increment_stat("proofs_verified")

        if not callable(getattr(subchain, "submit_proof_to_main", None)):
            return self._handle_sync_failure(
                "Sub-chain does not support proof submission", start_time
            )
        if not callable(getattr(self._mainchain_ref, "add_proof", None)):
            return self._handle_sync_failure(
                "MainChain does not support proof records", start_time
            )

        prepared, allow_replacement = self._prepare_sync(
            sub_chain_id, latest_block, state_root, start_time
        )
        if prepared is not None:
            if prepared.success:
                acknowledge = getattr(subchain, "acknowledge_durable_proof", None)
                if callable(acknowledge):
                    acknowledge(self._mainchain_ref, latest_block)
            return prepared

        options = {"allow_replacement": True} if allow_replacement else {}
        if not subchain.submit_proof_to_main(
            self._mainchain_ref, zk_proof=proof, **options,
        ):
            return self._handle_sync_failure(
                "MainChain rejected or could not persist the Sub-chain proof", start_time
            )

        if not _verify_anchor_exists(
            self._mainchain_ref,
            sub_chain_id,
            state_root,
            latest_block.hash,
        ):
            return self._handle_sync_failure(
                "MainChain proof could not be verified in durable storage", start_time
            )

        return self._handle_sync_success(sub_chain_id, state_root, start_time)

    def _prepare_sync(
        self,
        sub_chain_id: str,
        latest_block: _BlockTip,
        state_root: str,
        start_time: float,
    ) -> tuple[SyncResult | None, bool]:
        """Skip already-anchored tips and handle conflicting anchors.

        Returns the terminal result and whether the caller may replace an anchor.
        """
        existing = find_proof_at_index(
            self._mainchain_ref, sub_chain_id, latest_block.index
        )
        if existing is None:
            return None, False

        details = cast(Mapping[str, object], existing.get("details") or {})
        metadata = cast(Mapping[str, object], existing.get("metadata") or {})
        existing_root = metadata.get("latest_merkle_root")
        stored_hash = details.get("proof_hash")
        existing_hash = stored_hash if isinstance(stored_hash, str) else None
        if existing_root == state_root and existing_hash == latest_block.hash:
            if not _verify_anchor_exists(
                self._mainchain_ref, sub_chain_id, state_root, latest_block.hash
            ):
                return None, False
            return self._handle_sync_success(
                sub_chain_id,
                state_root,
                start_time,
                blocks_synced=0,
                block_index=latest_block.index,
            ), False

        conflict = SyncConflict(
            conflict_id=f"{sub_chain_id}:{latest_block.index}:{existing_hash}",
            source_chain=sub_chain_id,
            target_chain=getattr(self._mainchain_ref, "name", "mainchain"),
            block_index=latest_block.index,
            source_hash=latest_block.hash,
            target_hash=existing_hash or "",
        )
        with self._state_lock:
            self._conflicts.append(conflict)
        self._increment_stat("conflicts_total")

        strategy: ConflictResolutionStrategy = self.conflict_strategy
        if self._on_conflict:
            strategy = self._on_conflict(conflict)
        override = _subchain_overrides(
            strategy,
            existing,
            getattr(latest_block, "timestamp", time.time()),
        )
        if override is None:
            return self._handle_sync_failure(
                f"Unresolved sync conflict at block {latest_block.index}",
                start_time,
                conflicts_found=1,
            ), False

        conflict.resolution = (
            "Used SubChain state" if override else "Used MainChain state"
        )
        conflict.resolved = True
        self._increment_stat("conflicts_resolved")
        if override:
            return None, True
        return self._handle_sync_failure(
            f"MainChain already anchors a different block at SubChain index {latest_block.index}",
            start_time,
            conflicts_found=1,
            conflicts_resolved=1,
        ), False

    def _handle_sync_failure(
        self, error_message: str, start_time: float, *, conflicts_found: int = 0, conflicts_resolved: int = 0,
    ) -> SyncResult:
        """Helper to handle sync failure and return result."""
        with self._state_lock:
            self._stats["syncs_failed"] += 1
            self._batch_failed = True
        return SyncResult(
            success=False,
            conflicts_found=conflicts_found,
            conflicts_resolved=conflicts_resolved,
            error_message=error_message,
            duration_seconds=time.time() - start_time,
        )

    def _handle_sync_success(
        self,
        sub_chain_id: str,
        state_root: str,
        start_time: float,
        *,
        blocks_synced: int = 1,
        block_index: int | None = None,
    ) -> SyncResult:
        """Helper to handle sync success and return result."""
        with self._state_lock:
            self._stats["blocks_synced_up"] += blocks_synced
            self._stats["syncs_completed"] += 1
            if block_index is not None:
                self._sync_cursors[sub_chain_id] = block_index

        result = SyncResult(
            success=True,
            blocks_synced=blocks_synced,
            duration_seconds=time.time() - start_time,
            state_root_after=state_root,
        )

        if self._on_sync_complete:
            try:
                self._on_sync_complete(result)
            except Exception:
                logger.exception("Sync completion callback failed after the anchor was committed")

        logger.info("Sync to MainChain complete: anchor from %s", sub_chain_id)
        return result

    def verify_cross_level_state(
        self, source_chain_id: str, target_chain_id: str
    ) -> bool:
        """
        Verify state consistency between two hierarchy levels.

        Args:
            source_chain_id: Source chain identifier.
            target_chain_id: Target chain identifier.

        Returns:
            True if states are consistent.
        """
        source = _get_chain_ref(
            source_chain_id,
            self._mainchain_ref,
            self._subchains,
        )
        target = _get_chain_ref(
            target_chain_id,
            self._mainchain_ref,
            self._subchains,
        )

        if not source or not target:
            logger.warning("Cannot verify: chain not found")
            return False

        if source_chain_id != "mainchain" and target_chain_id == "mainchain":
            with getattr(source, "lock", None) or nullcontext():
                proofs: Mapping[str, dict[str, object]] = getattr(target, "latest_proofs")
                proof = proofs.get(source_chain_id, {})
                block = proof_covered_block(cast(_SyncSubChain, source), proof)
                return block is not None and _verify_anchor_exists(
                    target, source_chain_id, block.merkle_root or block.hash, block.hash,
                )

        # For same-level comparison, roots should match
        return _get_state_root(source) == _get_state_root(target)

    def resolve_sync_conflict(self, conflict: SyncConflict) -> bool:
        """Resolve a conflict while preserving active sync status."""
        with self._operation(CrossLevelSyncStatus.RESOLVING_CONFLICT):
            resolved = self._resolve_sync_conflict(conflict)
            if not resolved:
                with self._state_lock:
                    self._batch_failed = True
            return resolved

    def _resolve_sync_conflict(self, conflict: SyncConflict) -> bool:
        """
        Resolve a sync conflict.

        Args:
            conflict: The conflict to resolve.

        Returns:
            True if conflict was resolved.
        """
        self._increment_stat("conflicts_total")

        # Use callback if available
        strategy: ConflictResolutionStrategy = self.conflict_strategy
        if self._on_conflict:
            strategy = self._on_conflict(conflict)

        resolved = _apply_resolution_strategy(conflict, strategy)

        if resolved:
            self._increment_stat("conflicts_resolved")
            logger.info(
                "Resolved conflict %s: %s",
                conflict.conflict_id,
                conflict.resolution,
            )

        return resolved

    def get_pending_conflicts(self) -> list[SyncConflict]:
        """Get list of unresolved conflicts."""
        return [c for c in self._conflicts if not c.resolved]

    def get_sync_cursor(self, sub_chain_id: str) -> int | None:
        """Return the highest block index already anchored for a Sub-chain."""
        with self._state_lock:
            if sub_chain_id in self._sync_cursors:
                return self._sync_cursors[sub_chain_id]
        cursor = _derive_sync_cursor(self._mainchain_ref, sub_chain_id)
        if cursor is not None:
            with self._state_lock:
                self._sync_cursors[sub_chain_id] = cursor
        return cursor

    def get_status(self) -> CrossLevelSyncStatus:
        """Get current sync status."""
        with self._state_lock:
            return self._status

    def get_stats(self) -> SyncStats:
        """Get sync statistics."""
        with self._state_lock:
            return {
                **self._stats,
                "status": self._status.value,
                "active_operations": sum(self._active_operations.values()),
                "pending_conflicts": len(self.get_pending_conflicts()),
                "connected_subchains": len(self._subchains),
                "mainchain_connected": self._mainchain_ref is not None,
            }

    def set_callbacks(
        self,
        on_complete: Callable[[SyncResult], None] | None = None,
        on_conflict: Callable[[SyncConflict], ConflictResolutionStrategy] | None = None,
    ) -> None:
        """Set callback functions."""
        self._on_sync_complete = on_complete
        self._on_conflict = on_conflict

    def reset(self) -> None:
        """Reset sync state."""
        with self._state_lock:
            if self._active_operations:
                raise RuntimeError("Cannot reset while sync operations are active")
            self._status = CrossLevelSyncStatus.IDLE
            self._batch_failed = False
            self._current_request = None
            self._pending_blocks.clear()
            self._conflicts.clear()
            self._sync_cursors.clear()

    def _increment_stat(
        self,
        name: Literal["syncs_initiated", "proofs_verified", "conflicts_total", "conflicts_resolved"],
    ) -> None:
        with self._state_lock:
            self._stats[name] += 1

    @contextmanager
    def _operation(self, status: CrossLevelSyncStatus) -> Iterator[None]:
        """Keep a terminal status hidden until every overlapping operation finishes."""
        with self._state_lock:
            if not self._active_operations:
                self._batch_failed = False
            self._active_operations[status] = self._active_operations.get(status, 0) + 1
            self._status = next(iter(self._active_operations))
        try:
            yield
        except Exception:
            with self._state_lock:
                self._batch_failed = True
            raise
        finally:
            with self._state_lock:
                self._active_operations[status] -= 1
                if not self._active_operations[status]:
                    del self._active_operations[status]
                self._status = (
                    next(iter(self._active_operations)) if self._active_operations
                    else CrossLevelSyncStatus.FAILED if self._batch_failed
                    else CrossLevelSyncStatus.COMPLETE
                )

    def _validate_connections(self, sub_chain_id: str) -> SyncResult | None:
        """Validate MainChain and Sub-chain are connected."""
        if not self._mainchain_ref:
            return SyncResult(
                success=False,
                error_message="MainChain not connected",
            )

        if sub_chain_id not in self._subchains:
            return SyncResult(
                success=False,
                error_message=(
                    f"Sub-chain {sub_chain_id} not connected"
                ),
            )

        return None
