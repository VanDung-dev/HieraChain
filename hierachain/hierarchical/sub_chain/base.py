"""
SubChain class — domain-specific blockchain for HieraChain.
"""

import copy
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from typing import Any

from hierachain.config.settings import settings, validate_ledger_runtime
from hierachain.consensus import OrderingNode, OrderingService, OrderingStatus
from hierachain.consensus.proof_of_authority import ProofOfAuthority
from hierachain.consensus.proof_of_federation import ProofOfFederation
from hierachain.core.block import Block
from hierachain.core.blockchain import Blockchain
from hierachain.core.utils import create_event, validate_event_structure
from hierachain.hierarchical.sub_chain.block import (
    _consumer_loop,
    _finalize_sub_chain_block_for_chain,
    _flush_pending_and_finalize_for_sub_chain,
    _force_block_creation,
    _process_and_finalize_single_block,
)
from hierachain.hierarchical.sub_chain.ordering import (
    _sync_chain_for_sub_chain,
)
from hierachain.hierarchical.sub_chain.proof import (
    _connect_sub_chain_to_main,
    _submit_proof_for_sub_chain,
)
from hierachain.hierarchical.sub_chain.stats import (
    _get_domain_stats_summary,
)
from hierachain.state.world_state import WorldState

logger = logging.getLogger(__name__)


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
        config: dict[str, Any] | None = None,
        node_identity: Any | None = None,
    ):
        """Initialize a Sub-Chain."""
        if not re.match(r"^[a-zA-Z0-9_\-]+$", name):
            raise ValueError(
                f"Invalid SubChain name '{name}'. "
                "Allowed: alphanumeric, underscore, hyphen."
            )

        consensus_type = (config or {}).get("consensus_type", "proof_of_authority")
        validate_ledger_runtime(settings, consensus_type)
        super().__init__(
            name,
            node_identity=node_identity,
            trusted_public_keys=(config or {}).get("trusted_public_keys"),
        )
        self.domain_type = domain_type
        self.custom_config = config

        # Consensus Loading: SubChain defaults to PoA for intra-organization domain events
        if consensus_type == "proof_of_federation":
            new_consensus = ProofOfFederation(
                f"{name}_PoF",
                signing_key_hex=self.node_identity.signing_keypair.private_key,
            )
        else:
            new_consensus = ProofOfAuthority(f"{name}_PoA", block_interval=settings.BLOCK_INTERVAL)
        self.consensus: Any = new_consensus

        self.main_chain_connection: Any | None = None
        self.auto_proof_submission: bool = False
        self.proof_submission_interval: float = 60.0
        self.last_proof_submission: float = time.time()
        self.last_proof_block_index: int = 0
        self.completed_operations: int = 0

        if hasattr(self.consensus, "add_authority"):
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

        self._shutdown_event = threading.Event()
        self._init_ordering_service()
        try:
            self.world_state = WorldState()
            # The local genesis may already match the orderer's bootstrap tip,
            # so sync can legitimately skip rebuilding the projection.
            for block in self.chain:
                self.world_state.apply_block(block)

            # A valid journal backlog must finish instead of restarting replay every ten seconds.
            if not self.ordering_service.wait_for_active(timeout=None):
                raise RuntimeError(f"Ordering recovery did not become active for {name}")

            self.sync_chain()
        except Exception:
            self.ordering_service.shutdown()
            raise

        self._block_processing_lock = threading.RLock()
        self._async_sync_lock = threading.Lock()

        self.running = True
        self.consumer_thread = threading.Thread(
            target=_consumer_loop, args=(self,), daemon=True
        )
        self.consumer_thread.start()

    def is_valid_new_block(
        self, block: Any, public_key: bytes | None = None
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
        interval = self.consensus.config.get("block_interval", 0.0)
        return max(0.0, float(interval) * timing_factor)

    def _finalize_ordered_block(self, block: Block, previous_block: Block | None) -> Block:
        """Complete consensus before the orderer signs and persists the block."""
        if previous_block is None:
            raise ValueError("Sub-chain ordering requires a persisted genesis block")
        interval = self._block_spacing_seconds()
        delay = previous_block.timestamp + interval - time.time()
        if delay > 0 and self._shutdown_event.wait(delay):
            raise RuntimeError("Sub-chain stopped during consensus finalization")
        block.timestamp = time.time()
        block.hash = block.calculate_hash()
        if isinstance(self.consensus, ProofOfAuthority):
            finalized_block = self.consensus.finalize_block(
                block, self.name, private_key=self.node_identity.signing_keypair.private_key,
            )
        else:
            finalized_block = self.consensus.finalize_block(block, self.name)
        # Authority signatures cover the original header, including its creator.
        finalized_block.creator_id = block.creator_id
        finalized_block.hash = finalized_block.calculate_hash()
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
    def block_processing_lock(self):
        return self._block_processing_lock

    def shutdown(self) -> None:
        """Shutdown the sub-chain and cleanup resources."""
        self._shutdown_event.set()
        self.running = False
        if self.consumer_thread:
            self.consumer_thread.join(timeout=2.0)
        if hasattr(self, "ordering_service"):
            self.ordering_service.shutdown()

    def _init_ordering_service(self):
        """Initialize the local Ordering Service for this Sub-Chain."""
        local_node = OrderingNode(
            node_id=f"{self.name}_orderer",
            endpoint="localhost",
            is_leader=True,
            weight=1.0,
            status=OrderingStatus.ACTIVE,
            last_heartbeat=time.time()
        )

        db_url = settings.DATABASE_URL
        base_data_dir = os.path.realpath("data")
        safe_name = re.sub(r"[^a-zA-Z0-9_\-]", "", self.name)
        db_dir = os.path.normpath(os.path.join(base_data_dir, safe_name))

        if not db_dir.startswith(base_data_dir):
            raise ValueError("Invalid SubChain name: path traversal detected")
        os.makedirs(db_dir, exist_ok=True)
        os.makedirs(os.path.join(db_dir, "journal"), exist_ok=True)

        if db_url.startswith("sqlite:///"):
            db_url = f"sqlite:///{db_dir}/hierachain.db"

        default_config = {
            "storage_dir": os.path.join(db_dir, "journal"),
            "block_size": 50,
            "batch_timeout": 1.0,
            "worker_threads": 2,
            "db_url": db_url,
            "storage_backend": settings.STORAGE_BACKEND,
            "chain_name": self.name,
            "trusted_public_keys": self.trusted_public_keys,
            "block_spacing": self._block_spacing_seconds(),
        }

        config = default_config.copy()
        if hasattr(self, "custom_config") and self.custom_config:
            config.update(self.custom_config)

        self.ordering_service = OrderingService(
            nodes=[local_node],
            config=config,
            node_identity=self.node_identity,
            genesis_block=self.chain[0],
            block_finalizer=self._finalize_ordered_block,
            retain_bootstrap=True,
        )

    def add_event(self, event: dict[str, Any]) -> str:
        """Add event to Sub-Chain."""
        if not isinstance(event, dict):
            raise ValueError("Event must be a dictionary")

        # Do not retain or normalize the caller's mutable event object.
        event_snapshot = copy.deepcopy(event)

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
            event_id = self.ordering_service.receive_event(
                event_data=event_snapshot, channel_id=self.name, submitter_org=self.name
            )
            event_snapshot["event_id"] = event_id

            if not any(
                pending.get("event_id") == event_id
                for pending in self.pending_events
                if isinstance(pending, dict)
            ):
                self.pending_events.append(event_snapshot)
                overflow = len(self.pending_events) - self._PENDING_EVENTS_LIMIT
                if overflow > 0:
                    del self.pending_events[:overflow]

        return event_id

    def connect_to_main_chain(self, main_chain: Any) -> bool:
        return _connect_sub_chain_to_main(self, main_chain)

    def start_operation(
        self,
        entity_id: str,
        operation_type: str,
        details: dict[str, Any] | None = None,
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

    def complete_operation(
        self,
        entity_id: str,
        operation_type: str,
        result: dict[str, Any] | None = None,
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

    def start_domain_operation(
        self,
        entity_id: str,
        operation_type: str,
        details: dict[str, Any] | None = None,
        transaction_id: str | None = None,
    ) -> bool:
        return self.start_operation(
            entity_id, operation_type, details, transaction_id=transaction_id
        )

    def complete_domain_operation(
        self,
        entity_id: str,
        operation_type: str,
        result: dict[str, Any] | None = None,
        transaction_id: str | None = None,
    ) -> bool:
        return self.complete_operation(
            entity_id, operation_type, result, transaction_id=transaction_id
        )

    def _status_update_details(
        self,
        old_status: str,
        new_status: str,
        reason: str | None,
        details: dict[str, Any] | None,
    ) -> dict[str, Any]:
        return {
            "old_status": old_status,
            "new_status": new_status,
            "reason": reason,
            "status_changed_at": time.time(),
            "domain_type": self.domain_type,
            "updated_by": self.name,
            "status_details": details or {},
        }

    def update_entity_status(
        self,
        entity_id: str,
        status: str,
        details: dict[str, Any] | None = None,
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

    def submit_proof_to_main(
        self,
        main_chain: Any,
        metadata_filter: Callable | None = None,
        zk_proof: bytes | None = None,
    ) -> bool:
        # The tip check, duplicate check, MainChain append, and durable
        # read-back form one per-SubChain operation. The inherited lock is an
        # RLock because proof submission re-enters normal chain operations.
        with self.lock:
            return _submit_proof_for_sub_chain(
                self, main_chain, metadata_filter, zk_proof
            )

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
        if not self.auto_proof_submission:
            return False
        if self.should_submit_proof() and self.main_chain_connection:
            return self.submit_proof_to_main(self.main_chain_connection)
        return False

    def get_entity_history(self, entity_id: str) -> list[dict[str, Any]]:
        entity_events = self.get_events_by_entity(entity_id)
        entity_events.sort(key=lambda x: x.get("timestamp", 0))
        return entity_events

    def get_domain_statistics(self) -> dict[str, Any]:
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

    def finalize_sub_chain_block(self) -> dict[str, Any] | None:
        with self._async_sync_lock:
            return _finalize_sub_chain_block_for_chain(self)

    def _process_and_finalize_block(self, block: Any) -> bool:
        return _process_and_finalize_single_block(self, block)

    def flush_pending_and_finalize(self, timeout: float = 3.0) -> dict[str, Any] | None:
        return _flush_pending_and_finalize_for_sub_chain(self, timeout)

    def _force_ordering_block_creation(self, timeout: float) -> None:
        _force_block_creation(self.ordering_service, timeout)

    def sync_chain(self):
        _sync_chain_for_sub_chain(self)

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
