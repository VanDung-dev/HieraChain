"""
SubChain class — domain-specific blockchain for HieraChain.
"""

from __future__ import annotations

import copy
import logging
import os
import re
import threading
import time
from _thread import LockType, RLock
from collections.abc import Mapping
from typing import TYPE_CHECKING, TypedDict, cast

if TYPE_CHECKING:
    pass

from hierachain.config.settings import settings, validate_ledger_runtime
from hierachain.consensus import OrderingNode, OrderingService, OrderingStatus
from hierachain.consensus.ordering.storage import _verify_chain_links
from hierachain.consensus.ordering.types import EventAdmission
from hierachain.consensus.proof_of_authority import ProofOfAuthority
from hierachain.core.block import Block
from hierachain.core.event_contract import event_timestamp
from hierachain.core.identity_loader import NodeIdentity
from hierachain.core.utils import create_event, validate_event_structure
from hierachain.hierarchical.sub_chain.anchoring import AnchoredChain
from hierachain.hierarchical.sub_chain.rehydration import drop_applied_blocks, needs_rehydration, trusted_snapshot
from hierachain.hierarchical.sub_chain.snapshot import sign_snapshot, write_snapshot
from hierachain.hierarchical.sub_chain.stats import (
    DomainStatistics,
    _get_domain_stats_summary,
)
from hierachain.hierarchical.world_state import WorldState

logger = logging.getLogger(__name__)


class FinalizedSubChainBlock(TypedDict):
    block_index: int
    block_hash: str
    events_count: int
    finalized_at: float
    domain_type: str


def _finalized_report(block: Block, domain_type: str) -> FinalizedSubChainBlock:
    return {
        "block_index": block.index,
        "block_hash": block.hash,
        "events_count": block.event_count(),
        "finalized_at": time.time(),
        "domain_type": domain_type,
    }


def _consumer_loop(sub_chain: "SubChain") -> None:
    sub_chain._run_consumer_loop()


class SubChain(AnchoredChain):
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
        '_shutdown_event',
        'consensus',
        'consumer_thread',
        'custom_config',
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
        if consensus_type != "proof_of_authority":
            raise ValueError(f"Sub-Chains use proof_of_authority, not {consensus_type!r}")
        validate_ledger_runtime(settings, consensus_type)
        super().__init__(
            name,
            domain_type,
            node_identity=node_identity,
            trusted_public_keys=cast(dict[str, bytes] | None, (config or {}).get("trusted_public_keys")),
        )
        self.custom_config: Mapping[str, object] | None = config

        self.consensus: ProofOfAuthority = ProofOfAuthority(f"{name}_PoA", block_interval=settings.BLOCK_INTERVAL)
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
        return max(0.0, self.consensus.block_spacing() * 0.5)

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
        finalized_block: Block = self.consensus.finalize_block(
            block, self.name, private_key=self.node_identity.signing_keypair.private_key,
        )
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

        result = self.ordering_service.receive_event_result(
            event_data=event_snapshot, channel_id=self.name, submitter_org=self.name,
            internal=internal,
        )
        event_id = result.event_id
        event_snapshot["event_id"] = event_id

        # Ordering clears the in-flight mark before handing over a block, so the commit
        # consumer still removes any event recorded here.
        with self.lock:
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
        """Finalize and return a block for the Main Chain."""
        with self._async_sync_lock:
            last_block = self._apply_ordered_blocks()
        return None if last_block is None else _finalized_report(last_block, self.domain_type)

    def flush_pending_and_finalize(self, timeout: float = 3.0) -> FinalizedSubChainBlock | None:
        """Flush pending events and finalize the block."""
        logger.debug("flush_pending_and_finalize for %s", self.name)
        initial_len = len(self.chain)
        if not self.ordering_service.force_block_creation(timeout=timeout):
            return None

        with self.block_processing_lock:
            last_block: Block | None = self._apply_ordered_blocks()
            if last_block is None:
                if len(self.chain) <= initial_len:
                    return None
                last_block = self.chain[-1]
            self._write_snapshot_now()
            return _finalized_report(last_block, self.domain_type)

    def sync_chain(self) -> None:
        """Synchronize local chain with Ordering Service (Rehydration)."""
        blocks: list[Block] | None = self.ordering_service.take_bootstrap_blocks()
        if blocks is None:
            blocks = self.ordering_service.persisted_blocks()
        if blocks and needs_rehydration(self.name, self.chain, blocks[-1]):
            self._apply_rehydrated_blocks(blocks)
            logger.info(
                "Rehydrated %d blocks from Ordering Service. Latest index: %d", len(blocks), blocks[-1].index,
            )
        drop_applied_blocks(self.ordering_service.commit_queue, self.chain)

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
            self.ordering_service.signal_stop()
        logger.error("Failed to add ordered block %d", block.index)
        return False

    def _apply_ordered_blocks(self) -> Block | None:
        """Apply every queued block and return the last one that was accepted."""
        last_block: Block | None = None

        # Serialize dequeue and application so concurrent flush/consumer calls keep FIFO order.
        with self.block_processing_lock:
            while (block := self.ordering_service.get_next_block()) is not None:
                if not self._process_and_finalize_single_block(block):
                    break
                last_block = block
        return last_block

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

    def _apply_rehydrated_blocks(self, all_blocks: list[Block]) -> None:
        """Refresh local state from blocks verified by the ordering storage handler."""
        if all_blocks and (
            all_blocks[0].previous_hash != "0"
            or any(type(block.index) is not int or block.index != index for index, block in enumerate(all_blocks))
        ):
            raise ValueError(f"Chain {self.name} has an invalid block sequence during rehydration")
        _verify_chain_links(all_blocks)
        snapshot_tip = trusted_snapshot(
            self.name, all_blocks, self.node_identity.block_signing_keypair.public_key,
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
            self._rebuild_event_indexes()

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
