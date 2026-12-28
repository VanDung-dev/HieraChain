"""
Main Chain class implementation for HieraChain Ledger.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Iterable, Mapping, Sequence
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, cast

from hierachain.adapters.database.contract import LedgerStorage
from hierachain.cluster.cross_level_sync_types import ProofAnchorConflict
from hierachain.config.settings import settings, validate_ledger_runtime
from hierachain.consensus.ordering.storage import _block_from_dict, _verify_chain_links
from hierachain.consensus.pof_client import finalize_with_quorum, push_finalized_block_from_env
from hierachain.consensus.proof_of_authority import ProofOfAuthority
from hierachain.consensus.proof_of_federation import ProofOfFederation, build_configured_pof
from hierachain.core.block import Block
from hierachain.core.blockchain import Blockchain, BlockchainStats
from hierachain.core.event_contract import event_timestamp
from hierachain.core.identity_loader import NodeIdentity
from hierachain.core.proof_contract import ProofMetadata, find_proof_at_index, iter_proof_events
from hierachain.core.utils import (
    get_block_events,
    sanitize_metadata_for_main_chain,
    validate_proof_metadata,
)
from hierachain.security.verify.zk_verifier import ZKVerificationError, ZKVerifier

if TYPE_CHECKING:
    from hierachain.cluster.cross_level_sync import SyncStorage
    from hierachain.journal.journal import EventJournal

logger = logging.getLogger(__name__)

_JOURNAL_INSTANCES: dict[str, "EventJournal"] = {}
_JOURNAL_REFCOUNTS: dict[str, int] = {}
_JOURNAL_REGISTRY_LOCK = threading.Lock()


def _is_valid_hash_format(hash_str: str) -> bool:
    """Validate that a string is a proper SHA-256 hex digest (64 hex chars)."""
    if not isinstance(hash_str, str) or len(hash_str) != 64:
        return False
    try:
        int(hash_str, 16)
        return True
    except (ValueError, TypeError):
        return False

def _find_proof_in_events(
    events: Iterable[Mapping[str, object]], proof_hash: str, sub_chain_name: str
) -> bool:
    """Check if a proof exists in a list of events."""
    for event in events:
        details = event.get("details")
        if (
            event.get("event") == "proof_submission"
            and isinstance(details, dict)
            and details.get("proof_hash") == proof_hash
            and details.get("sub_chain_name") == sub_chain_name
        ):
            return True
    return False

def _filter_proofs_by_sub_chain(
    events: list[dict[str, object]], sub_chain_name: str
) -> list[dict[str, object]]:
    """Filter events list for proof submissions from a specific sub-chain."""
    return [
        event
        for event in events
        if (
            event.get("event") == "proof_submission"
            and isinstance(details := event.get("details"), dict)
            and details.get("sub_chain_name") == sub_chain_name
        )
    ]

def _verify_required_zk_submissions(zk_verifier: ZKVerifier | None, block: Block) -> bool:
    for event in block.to_event_list():
        if event.get("event") != "proof_submission":
            continue
        sub_chain_name = event.get("sub_chain")
        proof_hash = event.get("proof_hash", "")
        metadata = event.get("metadata")
        encoded = event.get("zk_proof")
        if (
            not isinstance(sub_chain_name, str)
            or not isinstance(proof_hash, str)
            or not isinstance(metadata, Mapping)
            or not isinstance(encoded, str)
        ):
            return False
        try:
            proof = bytes.fromhex(encoded)
        except ValueError:
            return False
        if not _verify_zk_proof_helper(zk_verifier, sub_chain_name, proof_hash, metadata, proof):
            return False
    return True

def _verify_zk_proof_helper(
    zk_verifier: ZKVerifier | None,
    sub_chain_name: str,
    proof_hash: str,
    metadata: Mapping[str, object],
    zk_proof: bytes | None
) -> bool:
    """Verify ZK proof if enabled and provided."""
    if not settings.ENABLE_ZK_PROOFS:
        return False

    if not settings.ZK_PROOF_REQUIRED_FOR_MAINCHAIN:
        logger.warning(
            "ZK Proofs are ENABLED but NOT REQUIRED for MainChain. "
            "SubChain '%s' proof will be accepted without ZK verification. "
            "This may pose a security risk if misconfigured.",
            sub_chain_name
        )

    if zk_verifier is None:
        logger.error("ZK Proofs enabled but ZKVerifier not initialized")
        return False

    # Check if ZK proof is required
    if settings.ZK_PROOF_REQUIRED_FOR_MAINCHAIN and zk_proof is None:
        logger.critical("CRITICAL: Rejected proof from '%s'. ZK proof is REQUIRED but missing.", sub_chain_name)
        return False

    if zk_proof is None:
        return False

    public_inputs = {
        "old_state_root": metadata.get("previous_merkle_root", ""),
        "new_state_root": metadata.get("latest_merkle_root", proof_hash),
        "block_index": metadata.get("latest_block_index", 0),
        "sub_chain_name": sub_chain_name
    }

    try:
        is_valid = zk_verifier.verify(zk_proof, public_inputs)
        if not is_valid:
            logger.error(
                "ZK Proof FAILED for '%s' "
                "block %s",
                sub_chain_name,
                public_inputs["block_index"],
            )
            return False
        logger.info(
            "ZK Proof VERIFIED for '%s' "
            "block %s",
            sub_chain_name,
            public_inputs["block_index"],
        )
        return True
    except ZKVerificationError as e:
        logger.error(
            "ZK Verification error for '%s' "
            "block %s: %s",
            sub_chain_name,
            public_inputs["block_index"],
            e,
        )
        return False


def authority_metadata_for(metadata: Mapping[str, object], registered_at: float) -> dict[str, object]:
    authority_metadata: dict[str, object] = {
        "role": "sub_chain",
        "permissions": ["proof_submission"],
        "registered_at": registered_at,
        "metadata": deepcopy(dict(metadata)),
    }
    public_key = metadata.get("public_key")
    if isinstance(public_key, str) and public_key:
        authority_metadata["public_key"] = public_key
    return authority_metadata


class ProofReceipt(TypedDict):
    proof_id: str | None
    proof_hash: str
    timestamp: float
    block_index: int
    latest_block_index: int | None
    zk_proof_included: bool


class RecentProof(TypedDict):
    block_index: int
    sub_chain: str
    proof_hash: str
    metadata: Mapping[str, object]
    timestamp: float


class SubChainSummary(TypedDict, total=False):
    sub_chain_name: str
    registered: bool
    total_proofs: int
    metadata: dict[str, object]
    latest_proof: dict[str, object] | None
    registration_time: object


class MainChainStats(BlockchainStats):
    role: str
    registered_sub_chains: int
    sub_chains: list[str]
    total_proofs: int
    consensus_type: str
    authorities: int


class _MainChainIntegrity(TypedDict):
    name: str
    blocks: int
    valid: bool
    latest_hash: str


class HierarchicalIntegrityReport(TypedDict):
    main_chain: _MainChainIntegrity
    sub_chains: dict[str, SubChainSummary]
    total_proofs: int
    registered_sub_chains: int
    system_integrity: str



class FinalizedMainChainBlock(TypedDict):
    block_index: int
    block_hash: str
    events_count: int
    finalized_at: float


class MainChain(Blockchain):
    """
    Main Chain implementation for the HieraChain Ledger.

    The Main Chain acts as the root authority (like a CEO in an organization) and:
    - Only stores proofs from Sub-Chains, NOT detailed domain data
    - Maintains the integrity of the entire hierarchical system
    - Provides proof verification and chain coordination
    - Uses Proof of Authority consensus suitable for business applications
    """
    chain_kind = "main"

    __slots__ = (
        'consensus',
        '_finalization_lock',
        'latest_proofs',
        'proof_count',
        'proof_index',
        'proof_sequence',
        'proof_storage',
        'recent_proofs',
        'registered_sub_chains',
        'sub_chain_metadata',
        'zk_verifier',
        '_verified_proof_tip',
        '_pending_finalization',
        '_journal',
        '_journal_key',
    )

    def __init__(
        self,
        name: str = "MainChain",
        consensus_type: str | None = None,
        node_identity: NodeIdentity | None = None,
        trusted_public_keys: dict[str, bytes] | None = None,
    ) -> None:
        """
        Initialize the Main Chain.

        Args:
            name: Name identifier for the Main Chain
            consensus_type: Optional consensus type override ("proof_of_authority" or "proof_of_federation")
        """
        target_consensus = consensus_type or settings.MAINCHAIN_CONSENSUS
        validate_ledger_runtime(settings, target_consensus)
        super().__init__(name, node_identity, trusted_public_keys)

        # Dynamic Consensus Loading
        if target_consensus == "proof_of_federation":
            self.consensus: ProofOfAuthority | ProofOfFederation = build_configured_pof(
                "MainChain_PoF",
                signing_key_hex=self.node_identity.signing_keypair.private_key,
            )
        else:
            self.consensus = ProofOfAuthority("MainChain_PoA", block_interval=settings.BLOCK_INTERVAL)

        self.registered_sub_chains: set[str] = set()
        self.sub_chain_metadata: dict[str, dict[str, object]] = {}
        self.proof_count: int = 0
        self.proof_sequence: int = 0
        self.latest_proofs: dict[str, ProofReceipt] = {}
        self.recent_proofs: list[RecentProof] = []
        self.proof_index: dict[str, list[int]] = {}  # sub_chain_name -> block_indices
        self.proof_storage: SyncStorage | None = None
        self._verified_proof_tip: tuple[SyncStorage | None, int, str] | None = None
        self._pending_finalization: tuple[Block, list[dict[str, object]]] | None = None
        self._finalization_lock = threading.RLock()
        self._journal: EventJournal | None = None
        self._journal_key: str | None = None

        # ZK Proof Verifier (initialized if ZK proofs are enabled)
        self.zk_verifier: ZKVerifier | None = None
        if settings.ENABLE_ZK_PROOFS:
            self.zk_verifier = ZKVerifier(mode=settings.ZK_MODE)
            logger.info(
                "MainChain initialized with ZK Verification in '%s' mode",
                settings.ZK_MODE,
            )

        # Register Main Chain as the primary authority/validator
        if hasattr(self.consensus, "add_authority"):
            if isinstance(self.consensus, ProofOfFederation):
                own_key_registered = any(
                    metadata.get("public_key") == self.node_identity.signing_public_key
                    for metadata in self.consensus.validator_metadata.values()
                )
            else:
                own_key_registered = False
            if not own_key_registered:
                authority_metadata = {
                    "role": "root_authority",
                    "permissions": ["proof_validation", "sub_chain_registration"],
                    "created_at": time.time(),
                    "public_key": self.node_identity.signing_public_key,
                }
                if isinstance(self.consensus, ProofOfFederation):
                    self.consensus.add_authority(
                        "main_chain", authority_metadata, effective_height=0
                    )
                else:
                    self.consensus.add_authority("main_chain", authority_metadata)

    def is_valid_new_block(
        self, block: Block, public_key: bytes | None = None
    ) -> bool:
        """
        Validate a new block including consensus rules.

        Args:
            block: Block to validate
            public_key: Trusted PEM public key for block.creator_id, if signed.

        Returns:
            True if block is valid, False otherwise
        """
        # 1. Base structural validation
        if not super().is_valid_new_block(block, public_key=public_key):
            return False

        # 2. Consensus validation
        previous_block = self.get_latest_block()

        if not self.consensus.validate_block(block, previous_block):
            return False

        if not settings.ZK_PROOF_REQUIRED_FOR_MAINCHAIN:
            return True
        return _verify_required_zk_submissions(self.zk_verifier, block)

    def _journal_storage_dir(self) -> str:
        import re

        sanitized = re.sub(r"[^A-Za-z0-9_-]", "_", self.name)
        return f"mainchain_{sanitized}/journal"

    def _ensure_journal(self) -> EventJournal:
        if self._journal is not None:
            return self._journal
        from hierachain.journal.journal import EventJournal

        storage_dir = self._journal_storage_dir()
        key = f"{Path.cwd()}/{storage_dir}/main_chain_journal.arrow"
        with _JOURNAL_REGISTRY_LOCK:
            shared: EventJournal | None = _JOURNAL_INSTANCES.get(key)
            if shared is None:
                shared = EventJournal(
                    storage_dir=storage_dir,
                    active_log_name="main_chain_journal.arrow",
                )
                _JOURNAL_INSTANCES[key] = shared
                _JOURNAL_REFCOUNTS[key] = 1
            else:
                _JOURNAL_REFCOUNTS[key] = _JOURNAL_REFCOUNTS.get(key, 0) + 1
        self._journal = shared
        self._journal_key = key
        return shared

    def _close_journal(self) -> None:
        if self._journal is None:
            return
        journal = self._journal
        key = getattr(self, "_journal_key", None)
        self._journal = None
        self._journal_key = None
        if key is None:
            journal.close()
            return
        with _JOURNAL_REGISTRY_LOCK:
            if _JOURNAL_INSTANCES.get(key) is not journal:
                journal.close()
                return
            remaining = _JOURNAL_REFCOUNTS.get(key, 1) - 1
            if remaining > 0:
                _JOURNAL_REFCOUNTS[key] = remaining
                return
            del _JOURNAL_INSTANCES[key]
            _JOURNAL_REFCOUNTS.pop(key, None)
        journal.close()

    def _persist_pending_event(self, event: dict[str, object]) -> bool:
        if self.proof_storage is None:
            return True
        try:
            return self._ensure_journal().log_event(event)
        except Exception:
            logger.exception("Could not journal MainChain pending event %s", event.get("event"))
            return False

    def _restore_pending_from_journal(self) -> None:
        """Rebuild unfinalized pending events and registrations from the journal."""
        if self.proof_storage is None:
            return
        with self.lock:
            journal = self._ensure_journal()
            finalized_ids: set[str] = set()
            for block in self.chain:
                for finalized in block.to_event_list():
                    finalized_id = finalized.get("event_id")
                    if isinstance(finalized_id, str) and finalized_id:
                        finalized_ids.add(finalized_id)
            pending_ids: set[str] = set()
            for pending in self.pending_events:
                pending_id = pending.get("event_id")
                if isinstance(pending_id, str) and pending_id:
                    pending_ids.add(pending_id)
            for record in journal.replay():
                event_type = record.get("event")
                record_id = record.get("event_id")
                if isinstance(record_id, str) and record_id in finalized_ids:
                    continue
                if event_type == "sub_chain_registration":
                    if not self._restore_registration_record(record):
                        continue
                elif event_type == "proof_submission":
                    if self._proof_record_finalized(record):
                        continue
                    self._note_restored_proof_sequence(record)
                if isinstance(record_id, str) and record_id in pending_ids:
                    continue
                self.pending_events.append(record)
                if isinstance(record_id, str) and record_id:
                    pending_ids.add(record_id)

    def _restore_registration_record(self, record: dict[str, object]) -> bool:
        name = record.get("entity_id")
        details = record.get("details")
        metadata = details.get("metadata") if isinstance(details, dict) else None
        if (
            not isinstance(name, str)
            or not name
            or not isinstance(details, dict)
            or details.get("sub_chain_name") != name
            or not isinstance(metadata, dict)
        ):
            raise RuntimeError("Invalid MainChain journal registration record")
        if name in self.registered_sub_chains:
            return False
        safe_metadata = sanitize_metadata_for_main_chain(metadata)
        timestamp = record.get("timestamp")
        authority_metadata = authority_metadata_for(
            safe_metadata,
            timestamp if isinstance(timestamp, (int, float)) else time.time(),
        )
        try:
            if isinstance(self.consensus, ProofOfFederation):
                self.consensus.add_authority(
                    name, authority_metadata, effective_height=len(self.chain)
                )
            else:
                self.consensus.add_authority(name, authority_metadata)
        except ValueError as exc:
            raise RuntimeError(f"Could not restore sub-chain authority: {name}") from exc
        self.registered_sub_chains.add(name)
        self.sub_chain_metadata[name] = safe_metadata
        return True

    def _proof_record_finalized(self, record: dict[str, object]) -> bool:
        details = record.get("details")
        metadata = record.get("metadata")
        sub_chain_name = details.get("sub_chain_name") if isinstance(details, dict) else None
        proof_hash = details.get("proof_hash") if isinstance(details, dict) else None
        if not isinstance(sub_chain_name, str) or not isinstance(proof_hash, str):
            raise RuntimeError("Invalid MainChain journal proof record")
        anchored_index = metadata.get("latest_block_index") if isinstance(metadata, dict) else None
        if type(anchored_index) is int:
            existing = find_proof_at_index(self, sub_chain_name, anchored_index)
            if existing is not None:
                existing_details = existing.get("details")
                return isinstance(existing_details, dict) and existing_details.get("proof_hash") == proof_hash
        return self._proof_already_recorded(sub_chain_name, proof_hash)

    def _note_restored_proof_sequence(self, record: dict[str, object]) -> None:
        details = record.get("details")
        proof_id = details.get("proof_id") if isinstance(details, dict) else None
        if isinstance(proof_id, str) and proof_id.startswith("PROOF-"):
            try:
                self.proof_sequence = max(self.proof_sequence, int(proof_id.removeprefix("PROOF-")))
            except ValueError:
                pass

    def register_sub_chain(
        self, sub_chain_name: str, metadata: Mapping[str, object] | None = None
    ) -> bool:
        """
        Register a Sub-Chain with the Main Chain.

        Args:
            sub_chain_name: Name of the Sub-Chain to register
            metadata: Metadata about the Sub-Chain

        Returns:
            True if Sub-Chain was registered successfully, False otherwise
        """
        with self.lock:
            if sub_chain_name in self.registered_sub_chains:
                return False

            safe_metadata = sanitize_metadata_for_main_chain(metadata or {})
            self.registered_sub_chains.add(sub_chain_name)
            self.sub_chain_metadata[sub_chain_name] = safe_metadata

            # Add Sub-Chain as an authority for proof submission
            effective_height = len(self.chain)
            try:
                if isinstance(self.consensus, ProofOfFederation):
                    authority_added = self.consensus.add_authority(
                        sub_chain_name,
                        authority_metadata_for(safe_metadata, time.time()),
                        effective_height=effective_height,
                    )
                else:
                    authority_added = self.consensus.add_authority(
                        sub_chain_name, authority_metadata_for(safe_metadata, time.time())
                    )
            except ValueError:
                self.registered_sub_chains.discard(sub_chain_name)
                self.sub_chain_metadata.pop(sub_chain_name, None)
                logger.exception(
                    "Rejected Sub-Chain registration for %s: invalid authority metadata",
                    sub_chain_name,
                )
                return False

            # Create registration event
            registration_event = {
                "entity_id": sub_chain_name,
                "event": "sub_chain_registration",
                "timestamp": time.time(),
                "details": {
                    "sub_chain_name": sub_chain_name,
                    "registered_by": "main_chain",
                    "metadata": safe_metadata
                }
            }

            try:
                self.add_event(registration_event)
            except Exception:
                self.registered_sub_chains.discard(sub_chain_name)
                self.sub_chain_metadata.pop(sub_chain_name, None)
                if authority_added:
                    if isinstance(self.consensus, ProofOfFederation):
                        self.consensus.remove_authority(
                            sub_chain_name, effective_height=effective_height
                        )
                    else:
                        self.consensus.remove_authority(sub_chain_name)
                logger.exception(
                    "Rolled back Sub-Chain registration for %s after event append failed",
                    sub_chain_name,
                )
                return False
            return True

    def add_proof(
        self,
        sub_chain_name: str,
        proof_hash: str,
        metadata: Mapping[str, object] | None,
        zk_proof: bytes | None = None,
        *,
        allow_replacement: bool = False,
    ) -> bool:
        """
        Add a proof from a Sub-Chain to the Main Chain.

        This is the critical method that follows Ledger guidelines:
        - Only stores proof evidence, NOT domain data
        - Metadata contains summary data only
        - NOW WITH ZK PROOF VERIFICATION for trustless security

        Args:
            sub_chain_name: Name of the Sub-Chain submitting the proof
            proof_hash: Hash of the block being proven
            metadata: Summary metadata (NOT detailed domain data)
            zk_proof: Optional ZK proof bytes for trustless verification

        Returns:
            True if proof was added successfully, False otherwise
        """
        if sub_chain_name not in self.registered_sub_chains:
            logger.warning(
                "Rejected proof: SubChain '%s' not registered",
                sub_chain_name,
            )
            return False

        if not isinstance(metadata, dict):
            logger.warning(
                "Rejected proof: Invalid metadata type from '%s'",
                sub_chain_name,
            )
            return False

        if not validate_proof_metadata(metadata):
            logger.warning(
                "Rejected proof: Invalid metadata from '%s'",
                sub_chain_name,
            )
            return False

        # Validate proof_hash is a proper SHA-256 hex digest
        if not _is_valid_hash_format(proof_hash):
            logger.warning(
                "Rejected proof: Invalid proof_hash format from '%s'",
                sub_chain_name,
            )
            return False

        # === ZK PROOF VERIFICATION ===
        zk_verified = self._verify_zk_proof(
            sub_chain_name, proof_hash, metadata, zk_proof
        )
        if settings.ZK_PROOF_REQUIRED_FOR_MAINCHAIN and not zk_verified:
            return False
        if settings.ENABLE_ZK_PROOFS and zk_proof is not None and not zk_verified:
            return False

        # Sanitize metadata to ensure only summary data
        sanitized_metadata = cast(
            ProofMetadata, sanitize_metadata_for_main_chain(metadata)
        )

        # Record proof and update state
        return self._record_proof_on_main_chain(
            sub_chain_name, proof_hash, sanitized_metadata, zk_verified, zk_proof,
            allow_replacement=allow_replacement,
        )

    def _verify_zk_proof(
        self,
        sub_chain_name: str,
        proof_hash: str,
        metadata: Mapping[str, object],
        zk_proof: bytes | None
    ) -> bool:
        """Verify ZK proof if enabled and provided."""
        return _verify_zk_proof_helper(
            self.zk_verifier, sub_chain_name, proof_hash, metadata, zk_proof
        )

    def verify_proof(self, proof_hash: str, sub_chain_name: str) -> bool:
        """
        Verify a proof exists in the Main Chain.

        Args:
            proof_hash: Hash of the proof to verify
            sub_chain_name: Name of the Sub-Chain that submitted the proof

        Returns:
            True if proof exists and is valid, False otherwise
        """
        return self._verify_proof_in_main_chain(proof_hash, sub_chain_name)

    def get_proofs_by_sub_chain(self, sub_chain_name: str) -> list[dict[str, object]]:
        """
        Get all proofs submitted by a specific Sub-Chain.

        Args:
            sub_chain_name: Name of the Sub-Chain

        Returns:
            List of proof events from the specified Sub-Chain
        """
        return self._get_proofs_by_sub_chain_from_main_chain(sub_chain_name)

    def anchored_hashes(self, sub_chain_name: str, start_index: int = 0) -> dict[int, str]:
        anchored: dict[int, str] = {}
        for index in self.proof_index.get(sub_chain_name, []):
            if index < start_index:
                continue
            for proof in _filter_proofs_by_sub_chain(self.chain[index].to_event_list(), sub_chain_name):
                details = cast(Mapping[str, object], proof["details"])
                metadata = cast(Mapping[str, object], proof["metadata"])
                block_index = metadata.get("latest_block_index")
                if type(block_index) is int:
                    anchored[block_index] = cast(str, details["proof_hash"])
        return anchored

    def get_sub_chain_summary(self, sub_chain_name: str) -> SubChainSummary:
        """
        Get summary information about a Sub-Chain.

        Args:
            sub_chain_name: Name of the Sub-Chain

        Returns:
            Summary information about the Sub-Chain
        """
        return self._get_sub_chain_summary_from_main_chain(sub_chain_name)

    def finalize_block(self) -> "Block | None":
        """
        Finalize pending events into a new block using consensus.
        Overridden from base Blockchain to ensure PoA/PoF compliance.

        Returns:
            The newly created and added block, or None if no pending events
        """
        with self._finalization_lock:
            unsigned_block: Block | None = None
            with self.lock:
                if self._pending_finalization is None:
                    if not self.pending_events:
                        return None
                    events = self.pending_events.copy()
                    unsigned_block = self.create_block(events)
                else:
                    finalized_block, events = self._pending_finalization
            if unsigned_block is not None:
                try:
                    finalized_block = self._finalize_with_consensus(unsigned_block)
                except RuntimeError as exc:
                    logger.warning("MainChain consensus finalization failed: %s", exc)
                    return None
                if not finalized_block:
                    return None
            with self.lock:
                latest_block = self.get_latest_block()
                if (
                    finalized_block.index != latest_block.index + 1
                    or finalized_block.previous_hash != latest_block.hash
                ):
                    return None
                if unsigned_block is not None and not self.is_valid_new_block(finalized_block):
                    return None
                if self.proof_storage is not None:
                    self._pending_finalization = (finalized_block, events)
                    if not self.persist_main_chain_blocks(finalized_block):
                        return None
                self._index_block_events(finalized_block)
                self.chain.append(finalized_block)
                committed = {id(event) for event in events}
                self.pending_events[:] = [
                    event for event in self.pending_events if id(event) not in committed
                ]
                self._pending_finalization = None
                chain_snapshot = list(self.chain)
            if isinstance(self.consensus, ProofOfFederation):
                try:
                    push_finalized_block_from_env(
                        self.consensus, chain_snapshot, finalized_block, self.name
                    )
                except Exception as exc:
                    logger.warning("PoF block propagation failed: %s", exc)
            return finalized_block

    def get_main_chain_stats(self) -> MainChainStats:
        """
        Get comprehensive statistics about the Main Chain.

        Returns:
            Dictionary containing Main Chain statistics
        """
        return self._get_main_chain_stats_for_chain()

    def finalize_main_chain_block(self) -> FinalizedMainChainBlock | None:
        """
        Finalize a block on the Main Chain using PoA consensus.

        Returns:
            Information about the finalized block, or None if no pending events
        """
        finalized_block = self.finalize_block()
        if finalized_block is None:
            return None
        return {
            "block_index": finalized_block.index,
            "block_hash": finalized_block.hash,
            "events_count": finalized_block.event_count(),
            "finalized_at": time.time()
        }

    def _finalize_with_consensus(self, block: Block) -> Block:
        """Finalize and sign the immutable block after consensus adds its event."""
        if isinstance(self.consensus, ProofOfAuthority):
            finalized: Block = self.consensus.finalize_block(
                block, "main_chain",
                private_key=self.node_identity.signing_keypair.private_key,
            )
        else:
            finalized = finalize_with_quorum(
                self.consensus, block, self.name, previous_block=self.get_latest_block()
            )
        self._sign_block(finalized)
        return finalized


    def get_hierarchical_integrity_report(self) -> HierarchicalIntegrityReport:
        """
        Generate an integrity report for the entire hierarchical system.

        Returns:
            Comprehensive integrity report
        """
        return self._get_hierarchical_integrity_report_for_chain()

    def _proof_already_recorded(
        self, sub_chain_name: str, proof_hash: str
    ) -> bool:
        """Find an existing pending or recorded proof while the MainChain is locked."""
        return _find_proof_in_events(iter_proof_events(self, sub_chain_name), proof_hash, sub_chain_name)

    def _record_proof_on_main_chain(
        self,
        sub_chain_name: str,
        proof_hash: str,
        sanitized_metadata: ProofMetadata,
        zk_verified: bool,
        zk_proof: bytes | None,
        *,
        allow_replacement: bool = False,
    ) -> bool:
        """Record a proof on the Main Chain."""
        with self.lock:
            anchored_index = sanitized_metadata.get("latest_block_index")
            existing = (
                find_proof_at_index(self, sub_chain_name, anchored_index) if type(anchored_index) is int else None
            )
            if existing is not None:
                details = cast(Mapping[str, object], existing["details"])
                metadata = cast(Mapping[str, object], existing["metadata"])
                if (
                    details.get("proof_hash") == proof_hash
                    and metadata.get("latest_merkle_root") == sanitized_metadata.get("latest_merkle_root")
                ):
                    return True
                if not allow_replacement:
                    raise ProofAnchorConflict(
                        f"MainChain already anchors a different block at SubChain index {anchored_index}"
                    )
            elif self._proof_already_recorded(sub_chain_name, proof_hash):
                return True
            proof_id = f"PROOF-{self.proof_sequence + 1}"
            current_time = time.time()
            event: dict[str, object] = {
                "entity_id": sub_chain_name,
                "event": "proof_submission",
                "timestamp": current_time,
                "type": "sub_chain_proof",
                "sub_chain": sub_chain_name,
                "proof_hash": proof_hash,
                "metadata": sanitized_metadata,
                "zk_verified": zk_verified,
                "zk_proof": zk_proof.hex() if zk_proof is not None else None,
                "details": {
                    "sub_chain_name": sub_chain_name,
                    "proof_hash": proof_hash,
                    "proof_id": proof_id,
                    "submitted_at": current_time,
                    "zk_verified": zk_verified,
                },
            }

            try:
                self.add_event(event)
            except Exception:
                logger.exception("Could not durably record proof for %s", sub_chain_name)
                return False
            self.proof_sequence += 1
            return True

    def _find_proof_anchor_block(
        self, subchain_id: str, state_root: str, proof_hash: str | None = None
    ) -> Block | None:
        for block in self.chain:
            try:
                events = block.to_event_list()
            except AttributeError:
                continue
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

    def _verify_proof_anchor_exists(
        self, storage: object, subchain_id: str, state_root: str, proof_hash: str | None = None
    ) -> bool:
        block = self._find_proof_anchor_block(subchain_id, state_root, proof_hash)
        load_block = getattr(storage, "get_block_by_index", None)
        if block is None or not callable(load_block):
            return False
        try:
            stored = load_block(block.index, self.name)
            if not isinstance(stored, dict) or stored.get("hash") != block.hash:
                return False
            _block_from_dict(stored, self.trusted_public_keys)
            return True
        except Exception:
            logger.exception("Could not verify durable proof anchor for %s", subchain_id)
            return False

    def persist_proof_anchor(
        self, storage: object, subchain_id: str, state_root: str, proof_hash: str
    ) -> bool:
        if storage is None or storage is not self.proof_storage:
            return False
        load_block = getattr(storage, "get_block_by_index", None)
        save_block = getattr(storage, "save_block", None)
        if not callable(load_block) or not callable(save_block):
            return False
        with self.lock:
            anchor = self._find_proof_anchor_block(subchain_id, state_root, proof_hash)
            if anchor is None:
                if self.finalize_block() is None:
                    return False
                return self._find_proof_anchor_block(subchain_id, state_root, proof_hash) is not None
            checkpoint = self._verified_proof_tip
            if not self.persist_main_chain_blocks():
                return False
            if checkpoint is not None and checkpoint[0] is storage and anchor.index < checkpoint[1]:
                return self._verify_proof_anchor_exists(storage, subchain_id, state_root, proof_hash)
            return True

    def persist_main_chain_blocks(self, candidate: Block | None = None) -> bool:
        storage = self.proof_storage
        if storage is None:
            return False
        checkpoint = self._verified_proof_tip
        start_index: int = 0
        previous_hash: str = "0"
        if checkpoint is not None and checkpoint[0] is storage:
            _, tip_index, tip_hash = checkpoint
            if tip_index >= len(self.chain) or self.chain[tip_index].hash != tip_hash:
                return False
            tip = storage.get_block_by_index(tip_index, self.name)
            if not isinstance(tip, dict) or tip.get("hash") != tip_hash:
                return False
            _block_from_dict(tip, self.trusted_public_keys)
            start_index = tip_index + 1
            previous_hash = tip_hash

        blocks = self.chain[start_index:]
        if candidate is not None:
            blocks.append(candidate)
        confirmed = []
        for index, block in enumerate(blocks, start=start_index):
            if block.index != index or block.previous_hash != previous_hash:
                return False
            stored: Mapping[str, object] | None = storage.get_block_by_index(block.index, self.name)
            if stored is None:
                data = dict(block.to_dict())
                data["chain_name"] = self.name
                data["metadata"] = {
                    "merkle_root": block.merkle_root,
                    "creator_id": block.creator_id,
                    "signature": block.signature,
                }
                if storage.save_block(data) is not True:
                    return False
                stored = storage.get_block_by_index(block.index, self.name)
            if not isinstance(stored, dict) or stored.get("hash") != block.hash:
                return False
            confirmed.append(_block_from_dict(stored, self.trusted_public_keys))
            previous_hash = block.hash

        if confirmed:
            self._index_verified_proofs(confirmed, reset=start_index == 0)
            confirmed_tip = confirmed[-1]
            self._verified_proof_tip = (storage, confirmed_tip.index, confirmed_tip.hash)
        return True

    def refresh_durable_proofs(self) -> None:
        """Build public proof counters and indexes from verified stored blocks."""
        self._index_verified_proofs(self.chain, reset=True)
        tip = self.chain[-1]
        self._verified_proof_tip = (self.proof_storage, tip.index, tip.hash)

    def _index_verified_proofs(self, blocks: Iterable[Block], *, reset: bool = False) -> None:
        index: dict[str, list[int]] = {}
        latest: dict[str, ProofReceipt] = {}
        recent: list[RecentProof] = []
        for block in blocks:
            for event in block.to_event_list():
                if event.get("event") != "proof_submission":
                    continue
                details = event.get("details")
                sub_name = details.get("sub_chain_name") if isinstance(details, dict) else None
                proof_hash = details.get("proof_hash") if isinstance(details, dict) else None
                if not isinstance(sub_name, str) or not isinstance(proof_hash, str):
                    raise ValueError("Invalid durable MainChain proof")
                block_indices = index.setdefault(sub_name, [])
                if not block_indices or block_indices[-1] != block.index:
                    block_indices.append(block.index)
                proof_id = details.get("proof_id") if isinstance(details, dict) else None
                metadata = event.get("metadata", {})
                anchored_index = metadata.get("latest_block_index") if isinstance(metadata, dict) else None
                timestamp = event_timestamp(event)
                latest[sub_name] = {
                    "proof_id": proof_id if isinstance(proof_id, str) else None,
                    "proof_hash": proof_hash,
                    "timestamp": timestamp,
                    "block_index": block.index,
                    "latest_block_index": anchored_index if type(anchored_index) is int else None,
                    "zk_proof_included": event.get("zk_proof") is not None,
                }
                recent.append({
                    "block_index": block.index,
                    "sub_chain": sub_name,
                    "proof_hash": proof_hash,
                    "metadata": cast(Mapping[str, object], metadata),
                    "timestamp": timestamp,
                })
        if reset:
            self.proof_count = 0
            self.proof_index = {}
            self.latest_proofs = {}
            self.recent_proofs = []
        for sub_name, indices in index.items():
            current = self.proof_index.setdefault(sub_name, [])
            current.extend(indices)
        self.proof_count += len(recent)
        self.latest_proofs.update(latest)
        self.recent_proofs = (self.recent_proofs + recent)[-10:]

    def _verify_proof_in_main_chain(
        self, proof_hash: str, sub_chain_name: str
    ) -> bool:
        """Verify a proof exists in the Main Chain using the proof index."""
        # Use index to avoid full self scan
        block_indices = self.proof_index.get(sub_chain_name, [])
        for idx in block_indices:
            if idx < len(self.chain):
                events: list[dict[str, object]] = self._durable_block_events(self.chain[idx])
                if _find_proof_in_events(events, proof_hash, sub_chain_name):
                    return True

        # Fallback to self scan in case proof was minted into an unindexed block
        for block in self.chain:
            events = self._durable_block_events(block)
            if _find_proof_in_events(events, proof_hash, sub_chain_name):
                return True

        return False

    def _get_proofs_by_sub_chain_from_main_chain(
        self, sub_chain_name: str
    ) -> list[dict[str, object]]:
        """Get all proofs submitted by a specific Sub-Chain using the proof index."""
        proofs: list[dict[str, object]] = []

        # Use index to avoid full self scan
        block_indices = self.proof_index.get(sub_chain_name, [])
        for idx in block_indices:
            if idx < len(self.chain):
                events = self._durable_block_events(self.chain[idx])
                proofs.extend(_filter_proofs_by_sub_chain(events, sub_chain_name))

        return proofs

    def _durable_block_events(
        self, block: Block, *, strict: bool = False
    ) -> list[dict[str, object]]:
        """Read only signed block events confirmed in durable storage."""
        storage = self.proof_storage
        if storage is None or not isinstance(storage, LedgerStorage):
            if strict:
                raise RuntimeError("Durable MainChain storage is unavailable")
            return []
        try:
            saved = storage.get_block_by_index(block.index, self.name)
            if not isinstance(saved, dict) or saved.get("hash") != block.hash:
                if strict:
                    raise RuntimeError(f"MainChain block {block.index} is missing or inconsistent")
                return []
            verified = _block_from_dict(saved, self.trusted_public_keys)
            return verified.to_event_list()
        except Exception:
            if strict:
                raise
            logger.exception("Could not read durable MainChain block %s", block.index)
            return []

    def _get_sub_chain_summary_from_main_chain(
        self, sub_chain_name: str
    ) -> SubChainSummary:
        """Get summary information about a Sub-Chain from the Main Chain."""
        if sub_chain_name not in self.registered_sub_chains:
            return {}

        proofs = self._get_proofs_by_sub_chain_from_main_chain(sub_chain_name)

        return {
            "sub_chain_name": sub_chain_name,
            "registered": True,
            "total_proofs": len(proofs),
            "metadata": self.sub_chain_metadata.get(sub_chain_name, {}),
            "latest_proof": proofs[-1] if proofs else None,
            "registration_time": self.sub_chain_metadata.get(sub_chain_name, {}).get(
                "registered_at"
            ),
        }

    def _get_main_chain_stats_for_chain(self) -> MainChainStats:
        """Get comprehensive statistics about the Main Chain."""
        base_stats = self.get_chain_stats()
        # ponytail: Scan durable blocks for truthful counts; cache a verified tip if this becomes hot.
        proof_count = sum(
            event.get("event") == "proof_submission"
            for block in self.chain
            for event in self._durable_block_events(block)
        )

        return {
            **base_stats,
            "role": "main_chain",
            "registered_sub_chains": len(self.registered_sub_chains),
            "sub_chains": list(self.registered_sub_chains),
            "total_proofs": proof_count,
            "consensus_type": self.consensus.name,
            "authorities": self.consensus.get_validator_count(),
        }

    def _get_hierarchical_integrity_report_for_chain(self) -> HierarchicalIntegrityReport:
        """Generate an integrity report for the entire hierarchical system."""
        sub_chains: dict[str, SubChainSummary] = {}
        for sub_chain_name in self.registered_sub_chains:
            sub_chains[sub_chain_name] = self._get_sub_chain_summary_from_main_chain(
                sub_chain_name,
            )

        return {
            "main_chain": {
                "name": self.name,
                "blocks": len(self.chain),
                "valid": self.is_chain_valid(),
                "latest_hash": self.get_latest_block().hash,
            },
            "sub_chains": sub_chains,
            "total_proofs": self.proof_count,
            "registered_sub_chains": len(self.registered_sub_chains),
            "system_integrity": "healthy"
            if self.is_chain_valid()
            else "compromised",
        }

    def restore_registrations(self) -> None:
        """Rebuild registration state from signed sub_chain_registration events."""
        registrations: dict[str, tuple[dict[str, object], float]] = {}
        for block in self.chain:
            for event in get_block_events(block):
                if event.get("event") != "sub_chain_registration":
                    continue
                name = event.get("entity_id")
                details = event.get("details")
                metadata = details.get("metadata") if isinstance(details, dict) else None
                if (
                    not isinstance(name, str)
                    or not name
                    or not isinstance(details, dict)
                    or details.get("sub_chain_name") != name
                    or not isinstance(metadata, dict)
                    or (
                        "sub_chain_name" in metadata
                        and metadata["sub_chain_name"] != name
                    )
                    or (
                        "domain_type" in metadata
                        and (
                            not isinstance(metadata["domain_type"], str)
                            or not metadata["domain_type"]
                        )
                    )
                ):
                    raise RuntimeError("Invalid signed sub-chain registration event")
                event_timestamp = event.get("timestamp")
                try:
                    valid_timestamp: bool = (
                        isinstance(event_timestamp, (int, float))
                        and not isinstance(event_timestamp, bool)
                        and math.isfinite(event_timestamp)
                    )
                except OverflowError:
                    valid_timestamp = False
                if not valid_timestamp:
                    raise RuntimeError("Invalid sub-chain registration timestamp")
                previous = registrations.get(name)
                previous_domain = previous[0].get("domain_type") if previous else None
                current_domain = metadata.get("domain_type")
                if (
                    previous_domain is not None
                    and current_domain is not None
                    and previous_domain != current_domain
                ):
                    raise RuntimeError(
                        f"Conflicting signed domain types for sub-chain {name}"
                    )
                restored_metadata = deepcopy(previous[0]) if previous else {}
                restored_metadata.update(deepcopy(metadata))
                registrations[name] = (restored_metadata, float(cast(int | float, event_timestamp)))

        for name, (metadata, registered_at) in registrations.items():
            consensus = self.consensus
            if isinstance(consensus, ProofOfAuthority):
                authorities: set[str] = consensus.authorities
                authority_metadata: dict[str, dict[str, object]] | None = (
                    consensus.authority_metadata
                )
            elif isinstance(consensus, ProofOfFederation):
                authorities = set(consensus.validators)
                authority_metadata = consensus.validator_metadata
            else:
                authorities = getattr(consensus, "authorities", set())
                authority_metadata = getattr(consensus, "authority_metadata", None)
            restored_authority = authority_metadata_for(metadata, registered_at)
            if name in authorities:
                if isinstance(authority_metadata, dict):
                    authority_metadata.setdefault(name, restored_authority)
            elif isinstance(consensus, ProofOfFederation):
                try:
                    added = consensus.add_authority(
                        name,
                        restored_authority,
                        effective_height=len(self.chain),
                    )
                except ValueError as exc:
                    raise RuntimeError(
                        f"Could not restore sub-chain authority: {name}"
                    ) from exc
                if added is not True:
                    raise RuntimeError(
                        f"Could not restore sub-chain authority: {name}"
                    )
            elif consensus.add_authority(name, restored_authority) is not True:
                raise RuntimeError(
                    f"Could not restore sub-chain authority: {name}"
                )

        self.registered_sub_chains = set(registrations)
        self.sub_chain_metadata = {
            name: metadata for name, (metadata, _registered_at) in registrations.items()
        }

    def persist_main_chain_blocks_post_call(self) -> None:
        return None

    def bind_proof_storage(self, storage: object) -> None:
        if storage is None:
            raise ValueError("Durable proof storage is required")
        self.proof_storage = cast("SyncStorage", storage)
        self._verified_proof_tip = None
        consensus = getattr(self, "consensus", None)
        if isinstance(consensus, ProofOfFederation):
            consensus.bind_consensus_storage(storage, self.name)

    def durable_proof_storage(self) -> object | None:
        storage = self.proof_storage
        if storage is None:
            return None
        return storage

    def is_sub_chain_registered(self, name: str) -> bool:
        return isinstance(name, str) and name in self.registered_sub_chains

    def sub_chain_registration(self, name: str) -> dict[str, object] | None:
        registration = self.sub_chain_metadata.get(name)
        return deepcopy(registration) if isinstance(registration, dict) else None

    def latest_proof_receipt(self, sub_chain_name: str) -> dict[str, object] | None:
        with self.lock:
            receipt = self.latest_proofs.get(sub_chain_name)
            return dict(receipt) if isinstance(receipt, Mapping) else None

    def restore_chain_blocks(self, blocks: Sequence[Block]) -> None:
        if not blocks:
            raise RuntimeError("Cannot restore an empty MainChain")
        self.chain = list(blocks)
        self._rebuild_event_indexes()
        refresher = getattr(self, "refresh_durable_proofs", None)
        if callable(refresher):
            refresher()
        else:
            self.latest_proofs = {}
        MainChain.sync_proof_sequence(self)
        MainChain.restore_registrations(self)
        rebuild_endorsed = getattr(self.consensus, "rebuild_endorsed_hashes", None)
        if callable(rebuild_endorsed):
            rebuild_endorsed(self.chain)

    def sync_proof_sequence(self) -> None:
        count = self.proof_count
        if type(count) is not int or count < 0:
            raise RuntimeError("Invalid MainChain proof counter")
        self.proof_sequence = count

    def restore_from_storage(self, storage: object) -> None:
        if storage is None:
            raise RuntimeError("Durable main chain storage is unavailable")
        load_chain = getattr(storage, "load_chain", None)
        if not callable(load_chain):
            raise RuntimeError("Durable main chain storage is unavailable")
        consensus = getattr(self, "consensus", None)
        if isinstance(consensus, ProofOfFederation):
            consensus.bind_consensus_storage(storage, self.name)
        saved = load_chain(self.name)
        if not isinstance(saved, dict):
            raise RuntimeError("Could not load main chain from durable storage")
        rows = saved.get("chain", [])
        if rows:
            blocks = [_block_from_dict(row, self.trusted_public_keys) for row in rows]
            if blocks[0].index != 0 or any(block.index != index for index, block in enumerate(blocks)):
                raise RuntimeError("Main chain block indices are incomplete")
            _verify_chain_links(blocks)
            self.chain = blocks
            self._rebuild_event_indexes()
            self.refresh_durable_proofs()
            self.proof_sequence = self.proof_count
            self.restore_registrations()
            rebuild_endorsed = getattr(self.consensus, "rebuild_endorsed_hashes", None)
            if callable(rebuild_endorsed):
                rebuild_endorsed(blocks)
        self._restore_pending_from_journal()


    def __str__(self) -> str:
        """String representation of the Main Chain."""
        return (
            f"MainChain(blocks={len(self.chain)}, "
            f"sub_chains={len(self.registered_sub_chains)}, proofs={self.proof_count})"
        )

    def __repr__(self) -> str:
        """Detailed string representation of the Main Chain."""
        return (
            f"MainChain(name={self.name}, blocks={len(self.chain)}, "
            f"sub_chains={len(self.registered_sub_chains)}, proofs={self.proof_count}, "
            f"valid={self.is_chain_valid()})"
        )
