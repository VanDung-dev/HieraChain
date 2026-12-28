"""
SubChain class — domain-specific blockchain for HieraChain.
"""

from __future__ import annotations

import copy
import logging
import math
import os
import re
import threading
import time
from _thread import LockType, RLock
from collections.abc import Callable, Mapping
from queue import Empty
from typing import TYPE_CHECKING, Iterable, Sequence, TypedDict, cast

if TYPE_CHECKING:
    from hierachain.hierarchical.main_chain.base import MainChain

from hierachain.adapters.database.contract import LedgerStorage
from hierachain.cluster.cross_level_sync_types import ProofAnchorConflict
from hierachain.config.settings import settings, validate_ledger_runtime
from hierachain.consensus import OrderingNode, OrderingService, OrderingStatus
from hierachain.consensus.ordering.storage import _verify_chain_links
from hierachain.consensus.ordering.types import EventAdmission
from hierachain.consensus.pof_client import finalize_with_quorum
from hierachain.consensus.proof_of_authority import ProofOfAuthority
from hierachain.consensus.proof_of_federation import ProofOfFederation, build_configured_pof
from hierachain.core.block import Block
from hierachain.core.blockchain import Blockchain
from hierachain.core.event_contract import bound_internal_event_id, event_timestamp
from hierachain.core.identity_loader import NodeIdentity
from hierachain.core.proof_contract import (
    has_unanchored_events,
    is_proof_acknowledgement,
    proof_acknowledgement_id,
    registration_matches,
)
from hierachain.core.utils import create_event, sanitize_metadata_for_main_chain, validate_event_structure
from hierachain.hierarchical.sub_chain.snapshot import read_snapshot, sign_snapshot, verify_snapshot, write_snapshot
from hierachain.hierarchical.sub_chain.stats import (
    DomainStatistics,
    _get_domain_stats_summary,
)
from hierachain.hierarchical.world_state import EntityState, WorldState
from hierachain.network.remote_anchor import (
    RemoteAnchorError,
    RemoteMainChainClient,
    build_anchor_envelope,
    load_anchor_receipt,
    save_anchor_receipt,
)
from hierachain.security.zk_prover import ZKProver

logger = logging.getLogger(__name__)


class FinalizedSubChainBlock(TypedDict):
    block_index: int
    block_hash: str
    events_count: int
    finalized_at: float
    domain_type: str


class _ProofAcknowledgementDetails(TypedDict):
    main_chain_name: str
    proof_hash: str
    block_index: int
    submitted_at: float
    zk_proof_included: bool


class ProofAcknowledgement(TypedDict):
    entity_id: str
    event: str
    event_id: str
    details: _ProofAcknowledgementDetails


def _short_hash(block: Block) -> str:
    short = getattr(block, "short_hash", None)
    if callable(short):
        return short()
    value = block.hash
    return value[:16]


def _main_chain_registered(main_chain: object, name: str) -> bool:
    checker = getattr(main_chain, "is_sub_chain_registered", None)
    if callable(checker):
        return bool(checker(name))
    registered = getattr(main_chain, "registered_sub_chains", ())
    return name in registered


def _main_chain_registration(main_chain: object, name: str) -> object:
    getter = getattr(main_chain, "sub_chain_registration", None)
    if callable(getter):
        return getter(name)
    metadata = getattr(main_chain, "sub_chain_metadata", {})
    return metadata.get(name) if isinstance(metadata, dict) else None


def _main_chain_proof_receipt(main_chain: object, name: str) -> Mapping[str, object]:
    getter = getattr(main_chain, "latest_proof_receipt", None)
    if callable(getter):
        receipt = getter(name)
        return receipt if isinstance(receipt, Mapping) else {}
    receipts = getattr(main_chain, "latest_proofs", {})
    receipt = receipts.get(name, {}) if isinstance(receipts, Mapping) else {}
    return receipt if isinstance(receipt, Mapping) else {}


def _consumer_loop(sub_chain: "SubChain") -> None:
    SubChain._run_consumer_loop(sub_chain)


class SubChain(Blockchain):
    """
    Sub-Chain implementation for the HieraChain Ledger.

    Sub-Chains act as domain experts (like department heads) and:
    - Handle domain-specific business operations
    - Store detailed domain events and data
    - Submit cryptographic proofs to Main Chain
    - Use entity_id as metadata field within events (not as block identifier)
    """
    chain_kind = "sub"
    _PENDING_EVENTS_LIMIT = 1000

    __slots__ = (
        '_async_sync_lock',
        '_block_processing_lock',
        '_next_auto_proof_attempt',
        '_next_proof_acknowledgement_attempt',
        '_pending_proof_acknowledgements',
        '_shutdown_event',
        'auto_proof_submission',
        'completed_operations',
        'consensus',
        'consumer_thread',
        'custom_config',
        'domain_type',
        'last_proof_block_index',
        'last_proof_submission',
        'main_chain_connection',
        'ordering_service',
        'proof_submission_interval',
        'running',
        'world_state',
    )

    def __init__(
        self,
        name: str,
        domain_type: str = "generic",
        config: Mapping[str, object] | None = None,
        node_identity: NodeIdentity | None = None,
    ) -> None:
        """Initialize a Sub-Chain."""
        if not re.match(r"^[a-zA-Z0-9_\-]+$", name):
            raise ValueError(
                f"Invalid SubChain name '{name}'. "
                "Allowed: alphanumeric, underscore, hyphen."
            )

        consensus_type = cast(str, (config or {}).get("consensus_type", "proof_of_authority"))
        validate_ledger_runtime(settings, consensus_type)
        super().__init__(
            name,
            node_identity=node_identity,
            trusted_public_keys=cast(dict[str, bytes] | None, (config or {}).get("trusted_public_keys")),
        )
        self.domain_type: str = domain_type
        self.custom_config: Mapping[str, object] | None = config

        # Consensus Loading: SubChain defaults to PoA for intra-organization domain events
        if consensus_type == "proof_of_federation":
            new_consensus: ProofOfAuthority | ProofOfFederation = build_configured_pof(
                f"{name}_PoF",
                signing_key_hex=self.node_identity.signing_keypair.private_key,
            )
        else:
            new_consensus = ProofOfAuthority(f"{name}_PoA", block_interval=settings.BLOCK_INTERVAL)
        self.consensus: ProofOfAuthority | ProofOfFederation = new_consensus

        self.main_chain_connection: object = None
        self.auto_proof_submission: bool = False
        self.proof_submission_interval: float = 60.0
        self.last_proof_submission: float = time.time()
        self.last_proof_block_index: int = 0
        self._next_auto_proof_attempt: float = 0.0
        self._next_proof_acknowledgement_attempt: float = 0.0
        self._pending_proof_acknowledgements: dict[str, ProofAcknowledgement] = {}
        self.completed_operations: int = 0

        if hasattr(self.consensus, "add_authority"):
            if isinstance(self.consensus, ProofOfFederation):
                own_key_registered = any(
                    metadata.get("public_key") == self.node_identity.signing_public_key
                    for metadata in self.consensus.validator_metadata.values()
                )
            else:
                own_key_registered = False
            if not own_key_registered:
                self.consensus.add_authority(
                    name,
                    {
                        "role": "sub_chain_authority",
                        "domain_type": domain_type,
                        "permissions": ["domain_operations", "event_creation"],
                        "created_at": time.time(),
                        "public_key": self.node_identity.signing_public_key,
                    },
                )

        self.world_state: WorldState = WorldState()
        self._block_processing_lock: RLock = threading.RLock()
        self._async_sync_lock: LockType = threading.Lock()
        self._start_ordering()

    def _start_ordering(self) -> None:
        previous_consumer = getattr(self, "consumer_thread", None)
        if previous_consumer is not None:
            previous_consumer.join(timeout=10)
            if previous_consumer.is_alive():
                logger.warning("Previous sub-chain consumer thread did not stop within 10s")
        with self.lock:
            previous_pending = list(self.pending_events)

        self._shutdown_event = threading.Event()
        self._init_ordering_service()
        try:
            # The local genesis may already match the orderer's bootstrap tip,
            # so sync can legitimately skip rebuilding the projection.
            if previous_consumer is None:
                for block in self.chain:
                    self.world_state.apply_block(block)

            # A valid journal backlog must finish instead of restarting replay every ten seconds.
            if not self.ordering_service.wait_for_active(timeout=None):
                raise RuntimeError(f"Ordering recovery did not become active for {self.name}")

            self.sync_chain()
            if previous_pending:
                recovered_ids = {id(event) for event in previous_pending}
                with self.lock:
                    self.pending_events[:] = [event for event in self.pending_events if id(event) not in recovered_ids]
        except Exception:
            self.ordering_service.shutdown()
            raise

        self.running = True
        self.consumer_thread = threading.Thread(
            target=_consumer_loop, args=(self,), daemon=True
        )
        self.consumer_thread.start()

    def is_valid_new_block(
        self, block: Block, public_key: bytes | None = None
    ) -> bool:
        if not super().is_valid_new_block(block, public_key=public_key):
            return False
        previous_block = self.get_latest_block()
        if not self.consensus.validate_block(block, previous_block):
            logger.warning("Consensus validation failed for block %d", block.index)
            return False
        return True

    def _block_spacing_seconds(self) -> float:
        timing_factor = 0.5 if isinstance(self.consensus, ProofOfAuthority) else 0.8
        return max(0.0, self.consensus.block_spacing() * timing_factor)

    def _projection_snapshot_data(self) -> dict[str, object]:
        return {"world_state": self.world_state.get_all_states()}

    def _write_snapshot_now(self) -> bool:
        if not self.chain:
            return False
        tip = self.chain[-1]
        payload: dict[str, object] = {
            "version": 1,
            "chain_name": self.name,
            "tip_index": tip.index,
            "tip_hash": tip.hash,
            **self._projection_snapshot_data(),
        }
        signed = sign_snapshot(payload, self.node_identity.block_signing_keypair)
        return write_snapshot(self.name, signed)

    def _maybe_write_snapshot(self, block: Block) -> None:
        interval = settings.SNAPSHOT_INTERVAL_BLOCKS
        if interval > 0 and block.index > 0 and block.index % interval == 0:
            self._write_snapshot_now()

    def _finalize_ordered_block(self, block: Block, previous_block: Block | None) -> Block:
        """Complete consensus before the orderer signs and persists the block."""
        if previous_block is None:
            raise ValueError("Sub-chain ordering requires a persisted genesis block")
        interval = self._block_spacing_seconds()
        delay = previous_block.timestamp + interval - time.time()
        if delay > 0 and self._shutdown_event.wait(delay):
            raise RuntimeError("Sub-chain stopped during consensus finalization")
        block.refresh_header(time.time())
        if isinstance(self.consensus, ProofOfAuthority):
            finalized_block: Block = self.consensus.finalize_block(
                block, self.name, private_key=self.node_identity.signing_keypair.private_key,
            )
        else:
            if isinstance(self.consensus, ProofOfFederation):
                self.consensus.bind_consensus_storage(
                    self.ordering_service.storage_handler.storage, self.name
                )
            try:
                finalized_block = finalize_with_quorum(
                    self.consensus, block, self.name, previous_block=previous_block
                )
            except RuntimeError as exc:
                raise ValueError(f"Consensus rejected ordered block {block.index}") from exc
        # Authority signatures cover the original header, including its creator.
        finalized_block.adopt_creator(block.creator_id)
        if not self.consensus.validate_block(finalized_block, previous_block):
            raise ValueError(f"Consensus rejected ordered block {finalized_block.index}")
        return finalized_block

    def stop(self) -> None:
        """Drain committed blocks and release background workers and writer leases."""
        try:
            self.finalize_sub_chain_block()
        except Exception as e:
            logger.warning("Error draining commit_queue during stop: %s", e)

        self.shutdown()

    @property
    def is_shutting_down(self) -> bool:
        return hasattr(self, '_shutdown_event') and self._shutdown_event.is_set()

    @property
    def block_processing_lock(self) -> RLock:
        return self._block_processing_lock

    def _apply_committed_block(self, block: Block) -> None:
        """Apply projections for one committed block. Subclasses extend this."""
        self.world_state.apply_block(block)

    def shutdown(self) -> None:
        """Shutdown the sub-chain and cleanup resources."""
        self._shutdown_event.set()
        self.running = False
        if self.consumer_thread:
            self.consumer_thread.join(timeout=10)
            if self.consumer_thread.is_alive():
                logger.warning("Sub-chain consumer thread did not stop within 10s during shutdown")
        if hasattr(self, "ordering_service"):
            self.ordering_service.shutdown()

    def _init_ordering_service(self) -> None:
        """Initialize the local Ordering Service for this Sub-Chain."""
        local_node = OrderingNode(
            node_id=f"{self.name}_orderer",
            endpoint="localhost",
            is_leader=True,
            weight=1.0,
            status=OrderingStatus.ACTIVE,
            last_heartbeat=time.time()
        )

        storage_backend, db_url = settings.get_ledger_storage()
        base_data_dir = os.path.realpath("data")
        safe_name = re.sub(r"[^a-zA-Z0-9_\-]", "", self.name)
        db_dir = os.path.normpath(os.path.join(base_data_dir, safe_name))

        if not db_dir.startswith(base_data_dir):
            raise ValueError("Invalid SubChain name: path traversal detected")
        os.makedirs(db_dir, exist_ok=True)
        os.makedirs(os.path.join(db_dir, "journal"), exist_ok=True)

        sqlite_path = os.path.join(db_dir, "hierachain.db")
        if storage_backend == "sqlite":
            db_url = sqlite_path

        default_config = {
            "storage_dir": os.path.join(db_dir, "journal"),
            "block_size": 50,
            "batch_timeout": 1.0,
            "worker_threads": 2,
            "db_url": db_url,
            "storage_backend": storage_backend,
            "chain_name": self.name,
            "trusted_public_keys": self.trusted_public_keys,
            "block_spacing": self._block_spacing_seconds(),
        }

        overrides = getattr(self, "custom_config", None) or {}
        config = {**default_config, **overrides}
        if "db_url" in overrides and "storage_backend" not in overrides:
            config["storage_backend"] = None
        elif "storage_backend" in overrides and "db_url" not in overrides:
            configured_backend = config["storage_backend"]
            if configured_backend == "sqlite":
                config["db_url"] = sqlite_path
            elif configured_backend in {"postgres", "postgresql"} and storage_backend in {"sqlite", "memory"}:
                config["db_url"] = ""

        self.ordering_service = OrderingService(
            nodes=[local_node],
            config=config,
            node_identity=self.node_identity,
            genesis_block=self.chain[0],
            block_finalizer=self._finalize_ordered_block,
            retain_bootstrap=True,
        )
        if isinstance(self.consensus, ProofOfFederation):
            self.consensus.bind_consensus_storage(
                self.ordering_service.storage_handler.storage, self.name
            )

    def add_event(self, event: Mapping[str, object], *, internal: bool = False) -> str:
        """Add event to Sub-Chain."""
        return self.add_event_result(event, internal=internal).event_id

    def add_event_result(
        self, event: Mapping[str, object], *, internal: bool = False
    ) -> EventAdmission:
        if not isinstance(event, dict):
            raise ValueError("Event must be a dictionary")

        # Do not retain or normalize the caller's mutable event object.
        event_snapshot: dict[str, object] = copy.deepcopy(event)

        if "timestamp" not in event_snapshot:
            event_snapshot["timestamp"] = time.time()

        if "entity_id" not in event_snapshot:
            event_snapshot["entity_id"] = event_snapshot.get("sender", "system")
        if "event" not in event_snapshot:
            event_snapshot["event"] = event_snapshot.get("type", "generic_event")

        if not validate_event_structure(event_snapshot):
            raise ValueError("Invalid event structure")

        logger.debug(
            "SubChain %s adding event: %s", self.name, event_snapshot.get("event")
        )

        # Publish and record under the same lock so the commit consumer cannot
        # finalize an event before it is visible in pending_events.
        with self.lock:
            result = self.ordering_service.receive_event_result(
                event_data=event_snapshot, channel_id=self.name, submitter_org=self.name,
                internal=internal,
            )
            event_id = result.event_id
            event_snapshot["event_id"] = event_id

            if self.ordering_service.is_event_in_flight(event_id) and not any(
                pending.get("event_id") == event_id
                for pending in self.pending_events
                if isinstance(pending, dict)
            ):
                self.pending_events.append(event_snapshot)
                overflow = len(self.pending_events) - self._PENDING_EVENTS_LIMIT
                if overflow > 0:
                    del self.pending_events[:overflow]

        return result

    def configure_proof_submission(self, interval: int, auto: bool) -> None:
        if interval < 0 or not isinstance(auto, bool):
            raise ValueError("Invalid proof submission configuration")
        self.proof_submission_interval = interval
        self.auto_proof_submission = auto

    def rollback_main_chain_connection(self, main_chain: object, previous: object) -> None:
        if self.main_chain_connection is main_chain:
            self.main_chain_connection = previous

    def connect_to_main_chain(self, main_chain: "MainChain") -> bool:
        return SubChain._connect_sub_chain_to_main(self, main_chain)







    def submit_proof_to_main(
        self,
        main_chain: "MainChain",
        metadata_filter: Callable[["SubChain"], Mapping[str, object]] | None = None,
        zk_proof: bytes | None = None,
        *,
        allow_replacement: bool = False,
    ) -> bool:
        # The tip check, duplicate check, MainChain append, and durable
        # read-back form one per-SubChain operation. The inherited lock is an
        # RLock because proof submission re-enters normal chain operations.
        with self.lock:
            return SubChain._submit_proof_for_sub_chain(
                self,
                main_chain, metadata_filter, zk_proof, allow_replacement=allow_replacement,
            )

    def submit_proof_to_remote_mainchain(
        self,
        client: "RemoteMainChainClient",
        metadata_filter: Callable[["SubChain"], Mapping[str, object]] | None = None,
        zk_proof: bytes | None = None,
    ) -> bool:
        """Anchor the latest block proof on a remote Main Chain over HTTP."""
        with self.lock:
            return SubChain._submit_proof_to_remote_main(self, client, metadata_filter, zk_proof)

    def anchor_to_witness(self, client: RemoteMainChainClient) -> bool:
        with self.lock:
            envelope = SubChain._remote_anchor_envelope(self, None, None)
        if envelope is None:
            return False
        save_anchor_receipt(self.name, client.submit_anchor(envelope))
        return True

    def acknowledge_durable_proof(self, main_chain: "MainChain", block: Block) -> None:
        with self.lock:
            SubChain._update_local_state_after_proof(self, main_chain, block, None)

    def should_submit_proof(self) -> bool:
        current_time = time.time()
        time_since_last = current_time - self.last_proof_submission

        latest_block = self.get_latest_block()
        has_unsubmitted_block = (
            latest_block is not None
            and latest_block.index > self.last_proof_block_index
        )

        return time_since_last >= self.proof_submission_interval and has_unsubmitted_block

    def auto_submit_proof_if_needed(self) -> bool:
        with self.lock:
            SubChain._reconcile_proof_acknowledgements(self, force=False)
            if (
                not self.auto_proof_submission
                or self.main_chain_connection is None
                or not self.should_submit_proof()
            ):
                return False
            now = time.monotonic()
            if now < self._next_auto_proof_attempt or not has_unanchored_events(self, self.last_proof_block_index):
                return False
            submitted: bool = False
            try:
                submitted = self.submit_proof_to_main(cast("MainChain", self.main_chain_connection))
                return submitted
            except ProofAnchorConflict as exc:
                logger.warning("Could not automatically anchor %s: %s", self.name, exc)
                return False
            finally:
                self._next_auto_proof_attempt = 0.0 if submitted else time.monotonic() + 5.0

    def get_entity_history(self, entity_id: str) -> list[dict[str, object]]:
        entity_events = self.get_events_by_entity(entity_id)
        entity_events.sort(key=event_timestamp)
        return entity_events

    def get_domain_statistics(self) -> DomainStatistics:
        base_stats = self.get_chain_stats()
        domain_summary = _get_domain_stats_summary(
            self.chain, self.domain_type, self.completed_operations, sub_chain=self
        )

        return {
            **base_stats,
            **domain_summary,
            "main_chain_connected": self.main_chain_connection is not None,
            "last_proof_submission": self.last_proof_submission,
            "proof_submission_interval": self.proof_submission_interval,
        }

    def finalize_sub_chain_block(self) -> FinalizedSubChainBlock | None:
        with self._async_sync_lock:
            return SubChain._finalize_sub_chain_block_for_chain(self)

    def _process_and_finalize_block(self, block: Block) -> bool:
        return SubChain._process_and_finalize_single_block(self, block)

    def flush_pending_and_finalize(self, timeout: float = 3.0) -> FinalizedSubChainBlock | None:
        return SubChain._flush_pending_and_finalize_for_sub_chain(self, timeout)

    def _force_ordering_block_creation(self, timeout: float) -> None:
        self.ordering_service.force_block_creation(timeout=timeout)

    def sync_chain(self) -> None:
        self._sync_chain()

    def _process_and_finalize_single_block(self, block: "Block") -> bool:
        """Apply an already finalized, signed and persisted ordering block unchanged."""
        with self.block_processing_lock:
            if self.add_block(block):
                self._apply_committed_block(block)
                self._maybe_write_snapshot(block)
                committed_ids = {
                    event.get("event_id")
                    for event in block.to_event_list()
                    if isinstance(event.get("event_id"), str)
                }
                if committed_ids:
                    with self.lock:
                        self.pending_events[:] = [
                            pending
                            for pending in self.pending_events
                            if pending.get("event_id") not in committed_ids
                        ]
                self.auto_submit_proof_if_needed()
                return True
            self.ordering_service.status = OrderingStatus.MAINTENANCE
            signal_stop = getattr(self.ordering_service, "signal_stop", None)
            if callable(signal_stop):
                signal_stop()
            else:
                getattr(self.ordering_service, "should_stop").set()
        logger.error("Failed to add ordered block %d", block.index)
        return False

    def _finalize_sub_chain_block_for_chain(self) -> FinalizedSubChainBlock | None:
        """Finalize and return a block for the Main Chain."""
        last_block: Block | None = None

        # Serialize dequeue and application so concurrent flush/consumer calls keep FIFO order.
        with self.block_processing_lock:
            while True:
                block = self.ordering_service.get_next_block()
                if not block:
                    break
                if not SubChain._process_and_finalize_single_block(self, block):
                    break
                last_block = block

        if last_block is None:
            return None

        return {
            "block_index": last_block.index,
            "block_hash": last_block.hash,
            "events_count": last_block.event_count(),
            "finalized_at": time.time(),
            "domain_type": self.domain_type,
        }

    def _flush_pending_and_finalize_for_sub_chain(
        self, timeout: float
    ) -> FinalizedSubChainBlock | None:
        """Flush pending events and finalize the block."""
        logger.debug("flush_pending_and_finalize for %s", self.name)
        initial_len = len(self.chain)
        if not self.ordering_service.force_block_creation(timeout=timeout):
            return None

        with self.block_processing_lock:
            result = SubChain._finalize_sub_chain_block_for_chain(self)
            if result is not None:
                self._write_snapshot_now()
                return result
            if len(self.chain) <= initial_len:
                return None
            last_block = self.chain[-1]
            self._write_snapshot_now()
            return {
                "block_index": last_block.index,
                "block_hash": last_block.hash,
                "events_count": last_block.event_count(),
                "finalized_at": time.time(),
                "domain_type": self.domain_type,
            }

    def _run_consumer_loop(self) -> None:
        """Background loop to continuously pull and finalize blocks."""
        while self.running and not self.is_shutting_down:
            try:
                finalized = self.finalize_sub_chain_block()
                if finalized is None and self.ordering_service.status == OrderingStatus.ACTIVE:
                    self.auto_submit_proof_if_needed()
                self._shutdown_event.wait(0.5)
            except Exception as e:
                logger.error("Error in block consumer loop: %s", e)
                self._shutdown_event.wait(1.0)

    def _check_divergence_and_rehydrate(
        self, latest_local: Block, latest_db: Block
    ) -> bool:
        """Check for state divergence between local and database. Returns True if rehydrate is needed."""
        if latest_local.index > latest_db.index:
            local_at_db_tip = next(
                (block for block in getattr(self, "chain", []) if block.index == latest_db.index),
                None,
            )
            if local_at_db_tip is None or local_at_db_tip.hash != latest_db.hash:
                logger.warning(
                    "Chain %s has divergent state! DB index: %d, DB hash: %s, local hash: %s. Will rehydrate.",
                    self.name,
                    latest_db.index,
                    _short_hash(latest_db),
                    _short_hash(local_at_db_tip) if local_at_db_tip else "None",
                )
                return True
            logger.info(
                "Chain %s already up to date with more blocks. Local index: %d, DB index: %d",
                self.name, latest_local.index, latest_db.index,
            )
            return False

        if latest_local.index == latest_db.index:
            local_hash = latest_local.hash
            db_hash = latest_db.hash
            if local_hash == db_hash:
                logger.info(
                    "Chain %s already up to date. Local index: %d, hash: %s",
                    self.name, latest_local.index, _short_hash(latest_local),
                )
                return False
            logger.warning(
                "Chain %s has divergent block at index %d! Local hash: %s, DB hash: %s. Rehydrating.",
                self.name, latest_local.index,
                _short_hash(latest_local),
                _short_hash(latest_db)
            )
            return True

        return True

    def _snapshot_tip(
        self, chain_name: str, blocks: list[Block], public_key_hex: str
    ) -> tuple[str, int, dict[str, EntityState]] | None:
        snapshot = read_snapshot(chain_name)
        if snapshot is None or snapshot.get("version") != 1:
            return None
        if snapshot.get("chain_name") != chain_name or not verify_snapshot(snapshot, public_key_hex):
            logger.warning("Discarding unsigned or invalid snapshot for chain %s", chain_name)
            return None
        tip_index = snapshot.get("tip_index")
        tip_hash = snapshot.get("tip_hash")
        states = snapshot.get("world_state")
        if (
            type(tip_index) is not int
            or not isinstance(tip_hash, str)
            or not isinstance(states, dict)
            or any(not isinstance(state, dict) for state in states.values())
            or not 0 <= tip_index < len(blocks)
        ):
            return None
        block = blocks[tip_index]
        if block.index != tip_index or block.hash != tip_hash:
            return None
        return tip_hash, tip_index, cast(dict[str, EntityState], states)

    def _apply_rehydrated_blocks(self, all_blocks: list[Block]) -> None:
        """Refresh local state from blocks verified by the ordering storage handler."""
        if all_blocks and (
            all_blocks[0].previous_hash != "0"
            or any(type(block.index) is not int or block.index != index for index, block in enumerate(all_blocks))
        ):
            raise ValueError(f"Chain {self.name} has an invalid block sequence during rehydration")
        _verify_chain_links(all_blocks)
        snapshot_tip = SubChain._snapshot_tip(
            self,
            self.name, all_blocks,
            self.node_identity.block_signing_keypair.public_key,
        )
        with self.lock:
            self.chain.clear()
            self.world_state.clear()
            for block in all_blocks:
                self.chain.append(block)
            if snapshot_tip is not None:
                tip_hash, tip_index, states = snapshot_tip
                self.world_state.restore(states, tip_index, tip_hash)
                for block in all_blocks[tip_index + 1:]:
                    self.world_state.apply_block(block)
            else:
                for block in all_blocks:
                    self.world_state.apply_block(block)
            rebuild_endorsed = getattr(self.consensus, "rebuild_endorsed_hashes", None)
            if callable(rebuild_endorsed):
                rebuild_endorsed(all_blocks)
            Blockchain._rebuild_event_indexes(self)

    def _rehydrate_chain_from_ordering_service(
        self, _latest_block_os: Block | None
    ) -> None:
        """Rehydrate the local chain from the Ordering Service."""
        ordering_service = self.ordering_service
        all_blocks: list[Block] | None = ordering_service.take_bootstrap_blocks()
        if all_blocks is None:
            loader = getattr(ordering_service, "persisted_blocks", None)
            if callable(loader):
                all_blocks = loader(start_index=0)
            else:
                storage_handler = getattr(ordering_service, "storage_handler")
                all_blocks = storage_handler.get_blocks_from_db(start_index=0)

        if not all_blocks:
            return

        latest_local = self.get_latest_block()
        latest_db = all_blocks[-1]

        should_rehydrate = SubChain._check_divergence_and_rehydrate(self, latest_local, latest_db)
        if not should_rehydrate:
            return

        SubChain._apply_rehydrated_blocks(self, all_blocks)

        logger.info(
            "Rehydrated %d blocks from Ordering Service. Latest index: %d",
            len(all_blocks), all_blocks[-1].index if all_blocks else 0,
        )

    def _sync_chain(self) -> None:
        """Synchronize local chain with Ordering Service (Rehydration)."""
        SubChain._rehydrate_chain_from_ordering_service(self, None)
        SubChain._discard_rehydrated_blocks_from_queue(self)

    def _discard_rehydrated_blocks_from_queue(self) -> None:
        """Drop queued blocks already present in the rehydrated chain."""
        # Called from SubChain.__init__ before registration or consumer startup, so
        # no caller can submit new events while this startup queue is reconciled.
        queue = self.ordering_service.commit_queue
        rehydrated_hashes = {block.index: block.hash for block in self.chain}
        pending_blocks = []
        conflicting_indexes = []

        while True:
            try:
                block = queue.get_nowait()
            except Empty:
                break

            queue.task_done()
            if block.index not in rehydrated_hashes:
                pending_blocks.append(block)
            elif block.hash != rehydrated_hashes[block.index]:
                pending_blocks.append(block)
                conflicting_indexes.append(block.index)

        for block in pending_blocks:
            queue.put(block)

        if conflicting_indexes:
            raise ValueError(
                "Queued ordering blocks conflict with rehydrated blocks: "
                f"{conflicting_indexes}"
            )

    def start_operation(
        self,
        entity_id: str,
        operation_type: str,
        details: Mapping[str, object] | None = None,
        transaction_id: str | None = None,
    ) -> bool:
        event = create_event(
            entity_id=entity_id,
            event_type="operation_start",
            details={
                "operation_type": operation_type,
                "domain_type": self.domain_type,
                "started_by": self.name,
                "operation_details": details or {},
                "started_at": time.time()
            }
        )
        if transaction_id is not None:
            event["transaction_id"] = transaction_id
            event["transaction_step"] = "start"

        self.add_event(event)
        return True

    def complete_operation(self,
        entity_id: str,
        operation_type: str,
        result: Mapping[str, object] | None = None,
        transaction_id: str | None = None,
    ) -> bool:
        event = create_event(
            entity_id=entity_id,
            event_type="operation_complete",
            details={
                "operation_type": operation_type,
                "domain_type": self.domain_type,
                "completed_by": self.name,
                "result": result or {},
                "completed_at": time.time()
            }
        )
        if transaction_id is not None:
            event["transaction_id"] = transaction_id
            event["transaction_step"] = "complete"

        self.add_event(event)
        self.completed_operations += 1
        return True

    def start_domain_operation(self,
        entity_id: str,
        operation_type: str,
        details: Mapping[str, object] | None = None,
        transaction_id: str | None = None,
    ) -> bool:
        return self.start_operation(
            entity_id, operation_type, details, transaction_id=transaction_id
        )

    def complete_domain_operation(self,
        entity_id: str,
        operation_type: str,
        result: Mapping[str, object] | None = None,
        transaction_id: str | None = None,
    ) -> bool:
        return self.complete_operation(
            entity_id, operation_type, result, transaction_id=transaction_id
        )

    def _status_update_details(self,
        old_status: str,
        new_status: str,
        reason: str | None,
        details: Mapping[str, object] | None,
    ) -> dict[str, object]:
        return {
            "old_status": old_status,
            "new_status": new_status,
            "reason": reason,
            "status_changed_at": time.time(),
            "domain_type": self.domain_type,
            "updated_by": self.name,
            "status_details": details or {},
        }

    def update_entity_status(self,
        entity_id: str,
        status: str,
        details: Mapping[str, object] | None = None,
        reason: str | None = None,
    ) -> bool:
        event = create_event(
            entity_id=entity_id,
            event_type="status_update",
            details=self._status_update_details(
                "unknown", status, reason, details
            ),
        )

        self.add_event(event)
        return True

    def _generate_zk_proof(self, name: str, chain: Sequence[Block], latest_block: Block) -> bytes | None:
        """Generate ZK proof for the latest block transition with retries."""
        if not settings.ENABLE_ZK_PROOFS:
            return None

        old_state_root = SubChain._get_old_state_root(self, chain)
        new_state_root = latest_block.merkle_root or latest_block.hash

        max_attempts = 3
        for attempt in range(max_attempts):
            result = SubChain._try_generate_proof(
                self,
                name, old_state_root, new_state_root, latest_block, attempt, max_attempts
            )

            if result is not None:
                return result

            SubChain._sleep_with_backoff(self, attempt, max_attempts)

        logger.error(
            "Failed to generate ZK proof for block %d after %d attempts",
            latest_block.index, max_attempts
        )
        return None

    def _get_old_state_root(self, chain: Sequence[Block]) -> str:
        """Get the state root from the previous block."""
        previous_block = chain[-2] if len(chain) > 1 else None
        if previous_block is not None:
            return previous_block.merkle_root
        return "genesis"

    def _try_generate_proof(
        self,
        name: str,
        old_state_root: str,
        new_state_root: str,
        latest_block: Block,
        attempt: int,
        max_attempts: int
    ) -> bytes | None:
        """Attempt to generate a ZK proof once."""
        try:
            prover = ZKProver(mode=settings.ZK_MODE)
            events = (
                latest_block.to_event_list()
                if hasattr(latest_block, "to_event_list")
                else []
            )
            result = prover.generate_proof(
                old_state_root=old_state_root,
                new_state_root=new_state_root,
                block_index=latest_block.index,
                events=events,
                sub_chain_name=name,
            )

            if result.success:
                logger.info(
                    "Generated ZK proof for block %d in %.2fms (Attempt %d/%d)",
                    latest_block.index, result.generation_time_ms, attempt + 1, max_attempts
                )
                return result.proof

            logger.warning(
                "ZK proof generation failed for block %d on attempt %d/%d: %s",
                latest_block.index, attempt + 1, max_attempts, result.error,
            )
            return None

        except Exception as e:
            logger.error(
                "ZK proof generation error for block %d on attempt %d/%d: %s",
                latest_block.index, attempt + 1, max_attempts, e,
            )
            return None

    def _sleep_with_backoff(self, attempt: int, max_attempts: int) -> None:
        """Sleep with exponential backoff between retry attempts."""
        if attempt < max_attempts - 1:
            time.sleep(1.0 * (attempt + 1))

    def _generate_default_proof_metadata(
        self,
        chain: Sequence[Block],
        domain_type: str,
        latest_block_index: int,
        completed_ops: int
    ) -> dict[str, object]:
        """Generate default proof metadata for Main Chain submission."""
        recent_events: list[dict[str, object]] = []
        for block in chain[-5:]:
            events = block.to_event_list()
            recent_events.extend(events)

        event_counts: dict[str, int] = {}
        entity_count = set()

        for event in recent_events:
            event_type = event.get("event", "unknown")
            if not isinstance(event_type, str):
                raise TypeError("Proof event type must be a string")
            event_counts[event_type] = event_counts.get(event_type, 0) + 1

            if event.get("entity_id") is not None:
                entity_count.add(event["entity_id"])

        metadata = {
            "domain_type": domain_type,
            "latest_block_index": latest_block_index,
            "total_blocks": len(chain),
            "recent_events": len(recent_events),
            "unique_entities": len(entity_count),
            "completed_operations": completed_ops,
            "event_types": list(event_counts.keys()),
            "proof_timestamp": time.time(),
        }

        return sanitize_metadata_for_main_chain(metadata)

    def _submit_proof_for_sub_chain(
        self,
        main_chain: MainChain,
        metadata_filter: Callable[[SubChain], Mapping[str, object]] | None,
        zk_proof: bytes | None = None,
        *,
        allow_replacement: bool = False,
    ) -> bool:
        """Submit a cryptographic proof to the Main Chain."""
        storage_getter = getattr(main_chain, "durable_proof_storage", None)
        storage: object = storage_getter() if callable(storage_getter) else getattr(main_chain, "proof_storage", None)
        if not isinstance(storage, LedgerStorage):
            logger.error("Cannot submit proof without durable MainChain storage")
            return False
        if not self.chain or len(self.chain) <= 1:
            logger.debug("SubChain has only genesis block. Aborting proof.")
            return False

        latest_block = self.get_latest_block()
        logger.debug(
            "SubChain %s submitting proof. "
            "Chain length: %d. Block index: %d",
            self.name, len(self.chain), latest_block.index,
        )

        if not latest_block.hash or latest_block.hash == "0" * 64:
            logger.warning(
                "SubChain %s: Cannot submit proof - latest block %d not finalized (hash=%s)",
                self.name, latest_block.index, latest_block.hash
            )
            return False

        if latest_block.index < 0:
            logger.warning(
                "SubChain %s: Cannot submit proof - latest block has invalid index %d",
                self.name, latest_block.index
            )
            return False

        metadata: object = (
            metadata_filter(self)
            if metadata_filter
            else SubChain._generate_default_proof_metadata(
                self,
                self.chain,
                self.domain_type,
                latest_block.index,
                self.completed_operations,
            )
        )
        if not isinstance(metadata, dict):
            return False
        state_root = latest_block.merkle_root or latest_block.hash
        metadata = {
            **metadata,
            "previous_merkle_root": SubChain._get_old_state_root(self, self.chain),
            "latest_merkle_root": state_root,
            "latest_block_index": latest_block.index,
        }

        if zk_proof is None:
            zk_proof = SubChain._generate_zk_proof(
                self,
                self.name, self.chain, latest_block
            )
        if zk_proof is None and settings.ZK_PROOF_REQUIRED_FOR_MAINCHAIN:
            return False

        options = {"allow_replacement": True} if allow_replacement else {}
        if not main_chain.add_proof(
            sub_chain_name=self.name, proof_hash=latest_block.hash,
            metadata=metadata, zk_proof=zk_proof, **options,
        ):
            return False

        try:
            persist_anchor = getattr(main_chain, "persist_proof_anchor", None)
            if not callable(persist_anchor):
                return False
            durable = persist_anchor(
                storage, self.name, state_root, latest_block.hash
            )
        except Exception:
            logger.exception("Could not verify durable proof for %s", self.name)
            return False
        if not durable:
            return False
        SubChain._update_local_state_after_proof(self, main_chain, latest_block, zk_proof)
        return True

    def _queue_remote_acknowledgement(
        self, main_chain_name: str, block: Block, zk_proof_included: bool,
    ) -> None:
        """Queue the local proof-submitted acknowledgement for a remote anchor."""
        event_id = proof_acknowledgement_id(self.name, block.index, block.hash)
        self._pending_proof_acknowledgements.setdefault(event_id, {
            "entity_id": self.name,
            "event": "proof_submitted",
            "event_id": event_id,
            "details": {
                "main_chain_name": main_chain_name,
                "proof_hash": block.hash,
                "block_index": block.index,
                "submitted_at": block.timestamp,
                "zk_proof_included": zk_proof_included,
            },
        })
        SubChain._reconcile_proof_acknowledgements(self)

    def _remote_anchor_envelope(
        self,
        metadata_filter: Callable[[SubChain], Mapping[str, object]] | None,
        zk_proof: bytes | None,
    ) -> dict[str, object] | None:
        if not self.chain or len(self.chain) <= 1:
            logger.debug("SubChain has only genesis block. Aborting remote anchor.")
            return None

        latest_block = self.get_latest_block()
        if not latest_block.hash or latest_block.hash == "0" * 64:
            logger.warning(
                "SubChain %s: Cannot anchor remotely - latest block %d not finalized (hash=%s)",
                self.name, latest_block.index, latest_block.hash,
            )
            return None
        if latest_block.index < 0:
            logger.warning(
                "SubChain %s: Cannot anchor remotely - latest block has invalid index %d",
                self.name, latest_block.index,
            )
            return None

        device_id = latest_block.creator_id
        if not isinstance(device_id, str) or not device_id:
            logger.warning(
                "SubChain %s: Cannot anchor remotely - latest block has no creator identity",
                self.name,
            )
            return None

        metadata: object = (
            metadata_filter(self)
            if metadata_filter
            else SubChain._generate_default_proof_metadata(
                self,
                self.chain,
                self.domain_type,
                latest_block.index,
                self.completed_operations,
            )
        )
        if not isinstance(metadata, dict):
            return None
        state_root = latest_block.merkle_root or latest_block.hash
        metadata = {
            **metadata,
            "previous_merkle_root": SubChain._get_old_state_root(self, self.chain),
            "latest_merkle_root": state_root,
            "latest_block_index": latest_block.index,
        }

        if zk_proof is None:
            zk_proof = SubChain._generate_zk_proof(self, self.name, self.chain, latest_block)
        if zk_proof is None and settings.ZK_PROOF_REQUIRED_FOR_MAINCHAIN:
            return None

        return build_anchor_envelope(
            device_id=device_id,
            sub_chain=self.name,
            domain_type=self.domain_type,
            block=latest_block,
            metadata=metadata,
            signing_keypair=self.node_identity.block_signing_keypair,
            zk_proof=zk_proof,
        )

    def _submit_proof_to_remote_main(
        self,
        client: RemoteMainChainClient,
        metadata_filter: Callable[[SubChain], Mapping[str, object]] | None = None,
        zk_proof: bytes | None = None,
    ) -> bool:
        """Anchor the latest block proof on a remote Main Chain over HTTP."""
        latest_block = self.get_latest_block()
        existing_receipt = load_anchor_receipt(self.name)
        if (
            existing_receipt is not None
            and existing_receipt["block_index"] == latest_block.index
            and existing_receipt["proof_hash"] == latest_block.hash
        ):
            SubChain._queue_remote_acknowledgement(
                self, existing_receipt["main_chain_name"], latest_block, zk_proof is not None,
            )
            return True

        envelope = SubChain._remote_anchor_envelope(self, metadata_filter, zk_proof)
        if envelope is None:
            return False
        try:
            receipt = client.submit_anchor(envelope)
        except RemoteAnchorError as exc:
            logger.warning(
                "Remote anchor for %s block %d failed: %s",
                self.name, latest_block.index, exc,
            )
            return False

        try:
            save_anchor_receipt(self.name, receipt)
        except OSError:
            logger.exception("Could not persist remote anchor receipt for %s", self.name)
            return False

        self.last_proof_submission = time.time()
        self.last_proof_block_index = latest_block.index
        SubChain._queue_remote_acknowledgement(
            self, receipt["main_chain_name"], latest_block, envelope.get("zk_proof_hex") is not None,
        )
        return True

    def _update_local_state_after_proof(
        self,
        main_chain: MainChain,
        latest_block: Block,
        zk_proof: bytes | None,
        now: float | None = None,
    ) -> None:
        """Update local state after successful proof submission."""
        receipt = _main_chain_proof_receipt(main_chain, self.name)
        matches = receipt.get("proof_hash") == latest_block.hash
        if latest_block.index > self.last_proof_block_index:
            timestamp = receipt.get("timestamp") if matches else None
            fallback = time.time() if now is None else now
            self.last_proof_submission = timestamp if isinstance(timestamp, (int, float)) else fallback
            self.last_proof_block_index = latest_block.index
        SubChain._queue_proof_acknowledgement(self, 
            main_chain, latest_block,
            bool(receipt.get("zk_proof_included", zk_proof is not None)) if matches else zk_proof is not None,
        )
        SubChain._reconcile_proof_acknowledgements(self, now=now)

    def _queue_proof_acknowledgement(
        self, main_chain: MainChain, block: Block, zk_proof_included: bool,
    ) -> None:
        event_id = proof_acknowledgement_id(self.name, block.index, block.hash)
        self._pending_proof_acknowledgements.setdefault(event_id, {
            "entity_id": self.name,
            "event": "proof_submitted",
            "event_id": event_id,
            "details": {
                "main_chain_name": main_chain.name,
                "proof_hash": block.hash,
                "block_index": block.index,
                "submitted_at": block.timestamp,
                "zk_proof_included": zk_proof_included,
            },
        })

    def _reconcile_proof_acknowledgements(
        self, *, force: bool = True, now: float | None = None
    ) -> None:
        pending = self._pending_proof_acknowledgements
        if not pending or (not force and time.monotonic() < self._next_proof_acknowledgement_attempt):
            return
        event_time = time.time() if now is None else now
        retry: bool = False
        for original_id, proof_event in list(pending.items()):
            try:
                status = self.ordering_service.get_event_status(original_id, require_durable_rejection=True)
                if status is not None and status["status"] == "ordered":
                    del pending[original_id]
                    continue
                event_id: object = original_id
                if status is not None and status["status"] == "rejected":
                    details = proof_event["details"]
                    event_id = proof_acknowledgement_id(
                        self.name, details["block_index"], details["proof_hash"], replacement=True,
                    )
                self.add_event(
                    {**proof_event, "event_id": event_id, "timestamp": event_time}, internal=True
                )
            except Exception:
                logger.exception("Could not acknowledge durable MainChain proof %s on %s", original_id, self.name)
                retry = True
                continue
            del pending[original_id]
        self._next_proof_acknowledgement_attempt = time.monotonic() + 5.0 if retry else 0.0

    def _restore_proof_acknowledgements(self, main_chain: MainChain) -> None:
        get_proofs: Callable[[str], Iterable[Mapping[str, object]]] | None = getattr(
            main_chain, "get_proofs_by_sub_chain", None,
        )
        if not callable(get_proofs) or not hasattr(self, "_pending_proof_acknowledgements"):
            return
        completed: set[tuple[object, object]] = set()
        for block in self.chain:
            for event in block.to_event_list():
                details = event.get("details")
                if (
                    isinstance(details, dict)
                    and event.get("entity_id") == self.name
                    and is_proof_acknowledgement(event)
                ):
                    completed.add((details["block_index"], details["proof_hash"]))
        for proof in get_proofs(self.name):
            metadata = cast(Mapping[str, object], proof["metadata"])
            proof_details = cast(Mapping[str, object], proof["details"])
            index = metadata.get("latest_block_index")
            proof_hash = proof_details.get("proof_hash")
            if (
                type(index) is int and 0 <= index < len(self.chain)
                and self.chain[index].hash == proof_hash and (index, proof_hash) not in completed
            ):
                SubChain._queue_proof_acknowledgement(
                    self, main_chain, self.chain[index], proof.get("zk_proof") is not None
                )

    def _connect_sub_chain_to_main(self, main_chain: MainChain) -> bool:
        """Connect a Sub-Chain to the Main Chain."""
        previous_connection = self.main_chain_connection
        try:
            name = self.name
            main_name = main_chain.name
            registered = _main_chain_registered(main_chain, name)
            registration: object = _main_chain_registration(main_chain, name)

            if registered:
                if not registration_matches(registration, name, self.domain_type):
                    return False
            else:
                connected_at = time.time()
                proposed_metadata: dict[str, object] = {
                    "domain_type": self.domain_type,
                    "sub_chain_name": name,
                    "connected_at": connected_at,
                    "capabilities": ["domain_operations", "proof_submission"],
                    "public_key": self.node_identity.signing_public_key,
                }
                if not main_chain.register_sub_chain(name, proposed_metadata):
                    # A concurrent or previously durable registration may have
                    # appeared since the first membership check. Reuse it only
                    # when its signed domain identity agrees with this child.
                    if not _main_chain_registered(main_chain, name):
                        return False
                    registration = _main_chain_registration(main_chain, name)
                    if not registration_matches(registration, name, self.domain_type):
                        return False
                else:
                    registration = _main_chain_registration(main_chain, name)

            if not SubChain._restore_proof_schedule(self, main_chain):
                return False
            SubChain._restore_proof_acknowledgements(self, main_chain)

            registration_time: object = (
                registration.get("connected_at") if isinstance(registration, dict) else None
            )
            if (
                not isinstance(registration_time, (int, float))
                or isinstance(registration_time, bool)
                or not SubChain._is_finite_number(self, registration_time)
            ):
                registration_time = 0.0

            self.main_chain_connection = main_chain
            if not SubChain._has_connection_event(self, main_name):
                connection_event = {
                    "entity_id": name,
                    "event": "main_chain_connection",
                    "event_id": bound_internal_event_id(f"main-connection:{name}:{main_name}"),
                    "timestamp": registration_time,
                    "details": {
                        "main_chain_name": main_name,
                        "connected_at": registration_time,
                        "status": "connected",
                    },
                }
                try:
                    self.add_event(connection_event, internal=True)
                except Exception:
                    # An append can fail after its journal frame became durable.
                    # Treat that exact durable event as accepted; its stable ID
                    # makes a later retry content-safe.
                    if not SubChain._has_connection_event(self, main_name):
                        self.main_chain_connection = previous_connection
                        return False
            return True
        except (AttributeError, TypeError, ValueError, RuntimeError, OSError, OverflowError):
            self.main_chain_connection = previous_connection
            return False

        return False

    def _restore_proof_schedule(self, main_chain: MainChain) -> bool:
        """Restore a conservative due/not-due schedule from the durable proof index."""
        latest = _main_chain_proof_receipt(main_chain, self.name) or None
        timestamp = latest.get("timestamp") if isinstance(latest, dict) else None
        block_index = latest.get("latest_block_index") if isinstance(latest, dict) else None
        proof_hash = latest.get("proof_hash") if isinstance(latest, dict) else None
        finite_timestamp = SubChain._is_finite_number(self, timestamp)
        get_latest_block = getattr(self, "get_latest_block", None)
        latest_block = get_latest_block() if callable(get_latest_block) else None
        tip_index = latest_block.index if latest_block is not None else None
        blocks = getattr(self, "chain", ())
        if (
            not isinstance(timestamp, (int, float))
            or isinstance(timestamp, bool)
            or not finite_timestamp
            or timestamp <= 0
            or timestamp > time.time()
            or not isinstance(block_index, int)
            or isinstance(block_index, bool)
            or block_index < 0
            or not isinstance(tip_index, int)
            or isinstance(tip_index, bool)
            or block_index > tip_index
            or block_index >= len(blocks)
            or not isinstance(proof_hash, str)
            or proof_hash != blocks[block_index].hash
        ):
            # Missing or malformed proof metadata must make the child immediately
            # eligible for a fresh anchor instead of resetting the interval clock.
            self.last_proof_submission = 0.0
            self.last_proof_block_index = -1
            return True
        self.last_proof_submission = float(timestamp)
        self.last_proof_block_index = block_index
        return True

    def _is_finite_number(self, value: object) -> bool:
        """Check finite numeric metadata without accepting booleans or overflow."""
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return False
        try:
            return math.isfinite(value)
        except (OverflowError, TypeError, ValueError):
            return False

    def _has_connection_event(self, main_name: str) -> bool:
        """Find a matching connection event across committed and queued tiers."""
        from hierachain.core.utils import get_block_events

        def matches(event: object) -> bool:
            if not isinstance(event, dict):
                return False
            if (
                event.get("event") != "main_chain_connection"
                or event.get("entity_id") != self.name
            ):
                return False
            details = event.get("details")
            if not isinstance(details, dict):
                return True
            return details.get("main_chain_name", main_name) == main_name

        for block in self.chain:
            if any(matches(event) for event in get_block_events(block)):
                return True
        if any(matches(event) for event in self.pending_events):
            return True

        ordering_service: OrderingService | None = getattr(self, "ordering_service", None)
        for pending in getattr(ordering_service, "pending_events", {}).values():
            if matches(getattr(pending, "event_data", None)):
                return True

        journal = getattr(ordering_service, "journal", None)
        read_since = getattr(journal, "read_since", None)
        if callable(read_since):
            rows, _ = read_since()
        else:
            replay = getattr(journal, "replay", None)
            rows = list(replay()) if callable(replay) else []
        return any(
            row.get("channel_id") == self.name and matches(row)
            for row in rows
            if isinstance(row, dict)
        )

    def __str__(self) -> str:
        return (
            f"SubChain(name={self.name}, domain={self.domain_type}, "
            f"blocks={len(self.chain)}, "
            f"operations={self.completed_operations})"
        )

    def __repr__(self) -> str:
        return (
            f"SubChain(name={self.name}, domain_type={self.domain_type}, "
            f"blocks={len(self.chain)}, "
            f"operations={self.completed_operations}, "
            f"main_chain_connected={self.main_chain_connection is not None})"
        )
