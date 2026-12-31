"""
Main Chain class implementation for HieraChain Ledger.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, cast

from hierachain.config.settings import settings, validate_ledger_runtime
from hierachain.consensus.pof_client import FederationPeers
from hierachain.consensus.pof_config import build_configured_pof
from hierachain.consensus.proof_of_authority import ProofOfAuthority
from hierachain.consensus.proof_of_federation import ProofOfFederation
from hierachain.core.block import Block
from hierachain.core.identity_loader import NodeIdentity
from hierachain.core.proof_contract import ProofMetadata
from hierachain.core.utils import (
    sanitize_metadata_for_main_chain,
    validate_proof_metadata,
)
from hierachain.hierarchical.main_chain.federation import FederationRounds
from hierachain.hierarchical.main_chain.proof_ledger import ProofLedger
from hierachain.hierarchical.main_chain.registrations import (
    add_sub_chain_authority,
    registration_from_event,
    restore_sub_chain_authority,
    signed_registrations,
)
from hierachain.hierarchical.main_chain.shared_journal import acquire_journal, release_journal

if TYPE_CHECKING:
    from hierachain.cluster.cross_level_sync import SyncStorage
    from hierachain.journal.journal import EventJournal

logger = logging.getLogger(__name__)


class FinalizedMainChainBlock(TypedDict):
    block_index: int
    block_hash: str
    events_count: int
    finalized_at: float


class MainChain(ProofLedger):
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
        'registered_sub_chains',
        'sub_chain_metadata',
        '_run_slot',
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
        self._pending_finalization: tuple[Block, list[dict[str, object]]] | None = None
        self._journal: EventJournal | None = None
        self._journal_key: Path | None = None

        self._run_slot: Callable[[], Block | None] | None = None

        # Register Main Chain as the primary authority
        if isinstance(self.consensus, ProofOfAuthority):
            self.consensus.add_authority("main_chain", {
                "role": "root_authority",
                "permissions": ["proof_validation", "sub_chain_registration"],
                "created_at": time.time(),
                "public_key": self.node_identity.signing_public_key,
            })
        elif self.consensus.own_leader_id() is None:
            logger.warning("This node is not in HRC_POF_VALIDATORS, so it cannot propose or vote on MainChain blocks")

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

        return self.consensus.validate_block(block, previous_block) and (
            isinstance(self.consensus, ProofOfAuthority) or self._keeps_registrations_consistent(block.to_event_list())
        )

    def _ensure_journal(self) -> EventJournal:
        if self._journal is None:
            self._journal_key, self._journal = acquire_journal(self.name)
        return self._journal

    def _close_journal(self) -> None:
        key = self._journal_key
        self._journal = None
        self._journal_key = None
        if key is not None:
            release_journal(key)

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
        name, metadata = registration_from_event(record)
        if name in self.registered_sub_chains:
            return False
        safe_metadata = sanitize_metadata_for_main_chain(metadata)
        timestamp = record.get("timestamp")
        restore_sub_chain_authority(
            self.consensus, name, safe_metadata,
            timestamp if isinstance(timestamp, (int, float)) else time.time(),
        )
        self.registered_sub_chains.add(name)
        self.sub_chain_metadata[name] = safe_metadata
        return True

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
            try:
                add_sub_chain_authority(
                    self.consensus, sub_chain_name, safe_metadata, time.time()
                )
            except ValueError:
                self.forget_sub_chain(sub_chain_name)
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
                self.forget_sub_chain(sub_chain_name)
                logger.exception(
                    "Rolled back Sub-Chain registration for %s after event append failed",
                    sub_chain_name,
                )
                return False
            return True

    def forget_sub_chain(self, name: str) -> None:
        self.registered_sub_chains.discard(name)
        self.sub_chain_metadata.pop(name, None)
        if isinstance(self.consensus, ProofOfAuthority):
            self.consensus.remove_authority(name)

    def add_proof(
        self,
        sub_chain_name: str,
        proof_hash: str,
        metadata: Mapping[str, object] | None,
        *,
        allow_replacement: bool = False,
    ) -> bool:
        """
        Add a proof from a Sub-Chain to the Main Chain.

        This is the critical method that follows Ledger guidelines:
        - Only stores proof evidence, NOT domain data
        - Metadata contains summary data only

        Args:
            sub_chain_name: Name of the Sub-Chain submitting the proof
            proof_hash: Hash of the block being proven
            metadata: Summary metadata (NOT detailed domain data)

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
        if not isinstance(proof_hash, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", proof_hash):
            logger.warning(
                "Rejected proof: Invalid proof_hash format from '%s'",
                sub_chain_name,
            )
            return False

        # Sanitize metadata to ensure only summary data
        sanitized_metadata = cast(
            ProofMetadata, sanitize_metadata_for_main_chain(metadata)
        )

        # Record proof and update state
        return self._record_proof(
            sub_chain_name, proof_hash, sanitized_metadata, allow_replacement=allow_replacement,
        )

    def join_federation(
        self, connect: Callable[[Callable[[], str | None]], FederationPeers],
    ) -> FederationRounds | None:
        if not isinstance(self.consensus, ProofOfFederation):
            return None
        rounds = FederationRounds(self, self.consensus, connect(self.consensus.own_leader_id))
        self._run_slot = rounds.run_slot
        return rounds

    def finalize_block(self) -> "Block | None":
        """
        Finalize pending events into a new block using consensus.
        Overridden from base Blockchain to ensure PoA/PoF compliance.

        Returns:
            The newly created and added block, or None if no pending events
        """
        with self._finalization_lock:
            if isinstance(self.consensus, ProofOfFederation):
                return self._run_slot() if self._run_slot is not None else None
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
            return finalized_block

    def seal_block(self, block: Block) -> None:
        self._sign_block(block)

    def adopt_genesis(self, genesis: Block) -> bool:
        with self.lock:
            if len(self.chain) != 1 or self._verified_proof_tip is not None:
                return False
            self.chain[0] = genesis
            self._rebuild_event_indexes()
            return True

    def commit_federated_block(self, block: Block) -> bool:
        with self.lock:
            if not self.is_valid_new_block(block):
                return False
            if self.proof_storage is not None and not self.persist_main_chain_blocks(block):
                return False
            self._index_block_events(block)
            self.chain.append(block)
            self.proof_sequence = max(self.proof_sequence, self.proof_count)
            for name, (metadata, _) in signed_registrations([block]).items():
                self.registered_sub_chains.add(name)
                self.sub_chain_metadata[name] = {**self.sub_chain_metadata.get(name, {}), **metadata}
            committed = {event.get("event_id") for event in block.to_event_list()}
            self.pending_events[:] = [
                event for event in self.pending_events
                if event.get("event_id") not in committed and self._keeps_registrations_consistent([event])
            ]
            return True

    def _keeps_registrations_consistent(self, events: Sequence[Mapping[str, object]]) -> bool:
        if not any(event.get("event") == "sub_chain_registration" for event in events):
            return True
        committed = [self.chain[index] for index in self.event_type_index.get("sub_chain_registration", [])]
        try:
            signed_registrations([*committed, Block(index=len(self.chain), events=events)])
        except RuntimeError as exc:
            logger.error("Refused a Sub-Chain registration: %s", exc)
            return False
        return True

    def has_queued_proof(self, sub_chain_name: str) -> bool:
        with self.lock:
            return isinstance(self.consensus, ProofOfFederation) and any(
                event.get("event") == "proof_submission" and event.get("entity_id") == sub_chain_name
                for event in self.pending_events
            )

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
        if not isinstance(self.consensus, ProofOfAuthority):
            raise RuntimeError("Only proof_of_authority finalizes blocks on a single node")
        finalized: Block = self.consensus.finalize_block(
            block, "main_chain",
            private_key=self.node_identity.signing_keypair.private_key,
        )
        self._sign_block(finalized)
        return finalized

    def restore_registrations(self) -> None:
        """Rebuild registration state from signed sub_chain_registration events."""
        registrations = signed_registrations(self.chain)
        for name, (metadata, registered_at) in registrations.items():
            restore_sub_chain_authority(self.consensus, name, metadata, registered_at)
        self.registered_sub_chains = set(registrations)
        self.sub_chain_metadata = {name: metadata for name, (metadata, _) in registrations.items()}

    def restore_chain_blocks(self, blocks: Sequence[Block]) -> None:
        if not blocks:
            raise RuntimeError("Cannot restore an empty MainChain")
        self.chain = list(blocks)
        self._rebuild_event_indexes()
        self.refresh_durable_proofs()
        self.sync_proof_sequence()
        self.restore_registrations()

    def bind_proof_storage(self, storage: object) -> None:
        if storage is None:
            raise ValueError("Durable proof storage is required")
        self.proof_storage = cast("SyncStorage", storage)
        self._verified_proof_tip = None
        if isinstance(self.consensus, ProofOfFederation):
            configured = self.consensus.authorities
            self.consensus.bind_consensus_storage(storage, self.name)
            if self.consensus.authorities != configured:
                raise RuntimeError(
                    "HRC_POF_VALIDATORS does not match the federation members stored with this ledger"
                )
            self._restore_federation_genesis(self.consensus)

    def _restore_federation_genesis(self, consensus: ProofOfFederation) -> None:
        genesis = consensus.load_round_state().genesis
        if genesis is not None and len(self.chain) == 1:
            self.adopt_genesis(genesis)

    def is_sub_chain_registered(self, name: str) -> bool:
        return isinstance(name, str) and name in self.registered_sub_chains

    def sub_chain_registration(self, name: str) -> dict[str, object] | None:
        registration = self.sub_chain_metadata.get(name)
        return deepcopy(registration) if isinstance(registration, dict) else None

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
