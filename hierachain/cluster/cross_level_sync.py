"""Submit Sub-chain proofs to MainChain without merging chain histories."""

from __future__ import annotations

import logging
import threading
import time
from _thread import RLock
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, nullcontext
from typing import Literal, Protocol, TypedDict, cast, runtime_checkable

from hierachain.cluster.cross_level_sync_types import (
    ConflictResolutionStrategy,
    CrossLevelSyncRequest,
    CrossLevelSyncStatus,
    ProofAnchorConflict,
    SyncConflict,
    SyncResult,
)
from hierachain.core.proof_contract import (
    ProofBlock,
    ProofChain,
    ProofMainChain,
    find_proof_at_index,
)

logger = logging.getLogger(__name__)


class _BlockTip(Protocol):
    @property
    def index(self) -> int:
        ...

    @property
    def hash(self) -> str:
        ...

    @property
    def merkle_root(self) -> str:
        ...


@runtime_checkable
class _ProofSubmitter(Protocol):
    def submit_proof_to_main(
        self, main_chain: ProofMainChain, /, *, allow_replacement: bool = False,
    ) -> bool:
        ...


@runtime_checkable
class _ProofRecorder(Protocol):
    def add_proof(
        self, sub_chain_name: str, proof_hash: str,
        metadata: object, *, allow_replacement: bool = False,
    ) -> bool:
        ...


@runtime_checkable
class _AnchorVerifier(Protocol):
    def has_durable_proof_anchor(self, subchain_id: str, state_root: str, proof_hash: str) -> bool:
        ...


class _SyncSubChain(ProofChain[ProofBlock], Protocol):
    def submit_proof_to_main(
        self, main_chain: ProofMainChain, /, *, allow_replacement: bool = False,
    ) -> bool:
        ...


@runtime_checkable
class SyncStorage(Protocol):
    def save_block(self, block_data: dict[str, object]) -> bool:
        ...

    def get_block_by_index(self, index: int, chain_name: str | None = None) -> Mapping[str, object] | None:
        ...


class _SyncCounters(TypedDict):
    syncs_initiated: int
    syncs_completed: int
    syncs_failed: int
    blocks_synced_up: int
    conflicts_total: int
    conflicts_resolved: int


class SyncStats(_SyncCounters):
    status: str
    active_operations: int
    pending_conflicts: int
    connected_subchains: int
    mainchain_connected: bool


def _verify_anchor_exists(mainchain: object, subchain_id: str, state_root: str, proof_hash: str) -> bool:
    """Verify that the anchor survives a signed durable-storage readback."""
    return isinstance(mainchain, _AnchorVerifier) and mainchain.has_durable_proof_anchor(
        subchain_id, state_root, proof_hash
    )


# --- Resolution strategy lookup ---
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


class CrossLevelSyncManager:
    """
    Records Sub-chain proofs in MainChain. MainChain and Sub-chain blocks have
    separate histories, so raw MainChain blocks are not copied into Sub-chains.
    """

    def __init__(
        self,
        node_id: str,
        hierarchy_level: str = "subchain",
        conflict_strategy: ConflictResolutionStrategy = (
            ConflictResolutionStrategy.MAINCHAIN_WINS
        ),
        storage: SyncStorage | None = None,
    ) -> None:
        """
        Initialize CrossLevelSyncManager.

        Args:
            node_id: ID of this node.
            hierarchy_level: "mainchain" or "subchain".
            conflict_strategy: How to resolve conflicts.
        """
        self.node_id: str = node_id
        self.hierarchy_level: str = hierarchy_level
        self.conflict_strategy: ConflictResolutionStrategy = conflict_strategy
        self.storage: SyncStorage | None = storage

        # State
        self._status: CrossLevelSyncStatus = CrossLevelSyncStatus.IDLE
        self._state_lock: RLock = threading.RLock()
        self._active_operations: dict[CrossLevelSyncStatus, int] = {}
        self._batch_failed: bool = False
        self._current_request: CrossLevelSyncRequest | None = None
        self._pending_blocks: list[_BlockTip] = []
        self._conflicts: list[SyncConflict] = []

        # Connected chains
        self._mainchain_ref: object = None
        self._subchains: dict[str, _SyncSubChain] = {}

        # Stats
        self._stats: _SyncCounters = {
            "syncs_initiated": 0,
            "syncs_completed": 0,
            "syncs_failed": 0,
            "blocks_synced_up": 0,
            "conflicts_total": 0,
            "conflicts_resolved": 0,
        }

        logger.info(f"CrossLevelSyncManager initialized (level={hierarchy_level})")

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

    def sync_to_mainchain(self, sub_chain_id: str) -> SyncResult:
        """Submit a Sub-chain proof and track all overlapping operations."""
        with self._operation(CrossLevelSyncStatus.SYNCING_UP):
            return self._sync_to_mainchain(sub_chain_id)

    def _sync_to_mainchain(self, sub_chain_id: str) -> SyncResult:
        """
        Sync state from Sub-chain to MainChain (proof submission up).

        Args:
            sub_chain_id: Source sub-chain ID.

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
                return self._sync_tip_to_mainchain(subchain, sub_chain_id, start_time)

        except ProofAnchorConflict as exc:
            return self._handle_sync_failure(str(exc), start_time, conflicts_found=1)
        except Exception as e:
            logger.error("Sync to MainChain failed: %s", e)
            return self._handle_sync_failure(str(e), start_time)

    def _sync_tip_to_mainchain(
        self, subchain: _SyncSubChain, sub_chain_id: str, start_time: float,
    ) -> SyncResult:
        latest_block = subchain.get_latest_block()
        if latest_block is None:
            return self._handle_sync_failure("Sub-chain has no block to synchronize", start_time)
        state_root = latest_block.merkle_root or latest_block.hash
        if not isinstance(subchain, _ProofSubmitter):
            return self._handle_sync_failure(
                "Sub-chain does not support proof submission", start_time
            )
        if not isinstance(self._mainchain_ref, _ProofRecorder):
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
            cast(ProofMainChain, self._mainchain_ref), **options,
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
            cast(ProofMainChain, self._mainchain_ref), sub_chain_id, latest_block.index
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
            ), False

        conflict: SyncConflict = SyncConflict(
            conflict_id=f"{sub_chain_id}:{latest_block.index}:{existing_hash}",
            source_chain=sub_chain_id,
            target_chain=getattr(self._mainchain_ref, "name", "mainchain"),
            block_index=latest_block.index,
            source_hash=latest_block.hash,
            target_hash=existing_hash or "",
        )
        with self._state_lock:
            existing_conflict = next(
                (item for item in self._conflicts if item.conflict_id == conflict.conflict_id),
                None,
            )
            if existing_conflict is not None:
                conflict = existing_conflict
                conflict.source_hash = latest_block.hash
            else:
                self._conflicts.append(conflict)
        self._increment_stat("conflicts_total")

        strategy: ConflictResolutionStrategy = self.conflict_strategy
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
        with self._state_lock:
            self._conflicts = [
                item for item in self._conflicts if item.conflict_id != conflict.conflict_id
            ]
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
    ) -> SyncResult:
        """Helper to handle sync success and return result."""
        with self._state_lock:
            self._stats["blocks_synced_up"] += blocks_synced
            self._stats["syncs_completed"] += 1

        result = SyncResult(
            success=True,
            blocks_synced=blocks_synced,
            duration_seconds=time.time() - start_time,
            state_root_after=state_root,
        )

        logger.info("Sync to MainChain complete: anchor from %s", sub_chain_id)
        return result

    def get_pending_conflicts(self) -> list[SyncConflict]:
        """Get list of unresolved conflicts."""
        return [c for c in self._conflicts if not c.resolved]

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

    def _increment_stat(
        self,
        name: Literal["syncs_initiated", "conflicts_total", "conflicts_resolved"],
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
