"""
Ordering service for the HieraChain.
Coordinates between specialized components to provide ordering functionality.
"""

from __future__ import annotations

import copy
import logging
import threading
import time
from _thread import LockType, RLock
from collections import deque
from collections.abc import Callable, Mapping
from concurrent.futures import CancelledError, Future
from queue import Empty, Queue
from typing import TYPE_CHECKING, SupportsFloat, SupportsIndex, TypedDict, cast

from hierachain.config.settings import get_settings
from hierachain.consensus.ordering import admission, idempotency
from hierachain.consensus.ordering.block_builder import BlockBuilder
from hierachain.consensus.ordering.certifier import EventCertifier
from hierachain.consensus.ordering.journal_lookup import JournalEventLookup
from hierachain.consensus.ordering.lifecycle import OrderingLifecycleMixin
from hierachain.consensus.ordering.metrics import OrderingMetrics, OrderingStatistics
from hierachain.consensus.ordering.processor import OrderingProcessor
from hierachain.consensus.ordering.storage import OrderingRejections, OrderingStorageHandler, has_processed_event, \
    latest_block_of, processed_event
from hierachain.consensus.ordering.types import (
    JOURNAL_ADMITTED_AT,
    is_reserved_event_type,
    EventAdmission,
    EventStatus,
    EventStatusSnapshot,
    OrderingNode,
    OrderingStatus,
    OrderingUnavailableError,
    PendingEvent,
)
from hierachain.consensus.ordering.types import OrderingLifecycleHost
from hierachain.consensus.ordering.utils import dump_forensic_data, generate_event_id, make_serializable
from hierachain.core.block import Block
from hierachain.core.event_contract import validate_event_id, validate_storable_event
from hierachain.journal.journal import EventJournal

if TYPE_CHECKING:
    from hierachain.core.identity_loader import NodeIdentity

logger = logging.getLogger(__name__)


class _NodesStatus(TypedDict):
    total: int
    healthy: int
    leader: str | None


class _QueueStatus(TypedDict):
    pending_events: int
    event_pool_size: int
    commit_queue_size: int


class OrderingServiceStatus(TypedDict):
    status: str
    nodes: _NodesStatus
    queues: _QueueStatus
    blocks_created: int
    configuration: dict[str, object]
    statistics: OrderingStatistics


class OrderingMaintenance:
    """Handles emergency and maintenance operations for the ordering service"""

    def __init__(self, service: OrderingLifecycleHost) -> None:
        self.service: OrderingLifecycleHost = service
        self._status_lock: RLock = service._commit_lock

    def lockdown(self, reason: str = "Unspecified maintenance") -> bool:
        """Wait for an in-flight commit, then freeze ordering until resumed."""
        with self._status_lock:
            if self.service.should_stop.is_set():
                return False
            if self.service.status == OrderingStatus.LOCKDOWN:
                return True

            logger.critical("SYSTEM LOCKDOWN INITIATED: %s", reason)
            self.service.status = OrderingStatus.LOCKDOWN

            # Capture current state for forensic analysis
            dump_forensic_data(self.service.pending_events, self.service.event_pool)
            return True

    def resume(self) -> bool:
        """Attempt to resume operations from lockdown/maintenance"""
        with self._status_lock:
            if self.service.should_stop.is_set():
                return False
            if self.service._recovering:
                if self.service.status == OrderingStatus.LOCKDOWN:
                    self.service.status = OrderingStatus.MAINTENANCE
                    return True
                return False
            if self.service.status == OrderingStatus.ACTIVE:
                return True

            logger.info("Resuming ordering operations...")
            self.service.status = OrderingStatus.ACTIVE
            return True

    def flush_pool(self) -> int:
        """Clear all pending events from the pool (emergency use only)"""
        count: int = 0
        while not self.service.event_pool.empty():
            try:
                self.service.event_pool.get_nowait()
                self.service.event_pool.task_done()
                count += 1
            except Empty:
                break
        
        self.service.pending_events.clear()
        logger.warning("Event pool flushed. %d events discarded.", count)
        return count


class OrderingService(OrderingLifecycleMixin):
    """
    Facade for the Ordering Service package.
    Coordinates between specialized components to provide ordering functionality.
    """
    node_identity: NodeIdentity
    trusted_public_keys: dict[str, bytes]

    def __init__(
        self,
        config: Mapping[str, object],
        nodes: list[OrderingNode] | None = None,
        node_identity: NodeIdentity | None = None,
        genesis_block: Block | None = None,
        block_finalizer: Callable[[Block, Block | None], Block] | None = None,
        retain_bootstrap: bool = False,
    ) -> None:
        self.config: dict[str, object] = config if isinstance(config, dict) else dict(config)
        enqueue_timeout = cast(str | SupportsFloat | SupportsIndex, config.get("enqueue_timeout", 1.0))
        self.enqueue_timeout: float = float(enqueue_timeout)
        if not 0 < self.enqueue_timeout <= 60:
            raise ValueError("enqueue_timeout must be between 0 and 60 seconds")
        self.block_finalizer: Callable[[Block, Block | None], Block] | None = block_finalizer
        self.nodes: list[OrderingNode] = nodes or []
        from hierachain.core.identity_loader import require_block_identity

        self.node_identity, self.trusted_public_keys = require_block_identity(
            node_identity, cast(dict[str, bytes] | None, config.get("trusted_public_keys")),
        )
        self.config["trusted_public_keys"] = self.trusted_public_keys
        self._commit_lock: RLock = threading.RLock()
        self._lifecycle_lock: LockType = threading.Lock()
        self._status: OrderingStatus = OrderingStatus.MAINTENANCE
        _activation = config.get("activation_timeout")
        self._activation_timeout: float | None = (
            float(_activation)
            if isinstance(_activation, (int, float)) and not isinstance(_activation, bool) and _activation > 0
            else None
        )
        self._recovering: bool = False
        self.should_stop: threading.Event = threading.Event()
        self.event_pool: Queue[PendingEvent] = Queue(
            maxsize=get_settings().EVENT_POOL_MAX_SIZE
        )
        self.pending_events: dict[str, PendingEvent] = {}
        self.commit_queue: Queue[Block] = Queue()
        self.processing_thread: threading.Thread | None = None
        self._unconfirmed_block: Block | None = None

        # Component Initialization
        self.metrics: OrderingMetrics = OrderingMetrics()
        self.storage_handler: OrderingStorageHandler = OrderingStorageHandler(self.config)
        try:
            self._open_journals()
            try:
                persisted_blocks: list[Block] = self._read_verified_history()
                if not persisted_blocks and genesis_block is not None:
                    self.storage_handler.save_block(genesis_block, self.storage_handler.chain_name)
                    persisted_blocks = [genesis_block]
            except Exception:
                self._close_journals()
                raise
        except Exception:
            self.storage_handler.close()
            raise
        self.storage_handler.restore_verified_history(persisted_blocks)
        self.storage_handler.index_verified_events(persisted_blocks)
        self.blocks_created: int = len(persisted_blocks)
        self._bootstrap_blocks: list[Block] | None = persisted_blocks if retain_bootstrap else None
        self._recovery_blocks: list[Block] | None = persisted_blocks
        logger.info(
            "Initialized ordering service state: blocks_created=%s",
            self.blocks_created
        )

        batch_timeout: object = config.get("batch_timeout", 2.0)
        if not isinstance(batch_timeout, (int, float)) or not (0.1 <= batch_timeout <= 60.0):
            logger.warning(
                "Invalid batch_timeout %s, using default 2.0. Must be between 0.1 and 60.0",
                batch_timeout
            )
            batch_timeout = 2.0
        self.config["batch_timeout"] = batch_timeout

        self.certifier: EventCertifier = EventCertifier(settings_obj=get_settings())
        self.block_builder: BlockBuilder = BlockBuilder(self.config)

        # Complex Logic Handlers
        self.processor: OrderingProcessor = OrderingProcessor(self)
        self.maintenance: OrderingMaintenance = OrderingMaintenance(self)

        # The processor replays the journal in recover_state_async().
        self._start_processing_thread()

    def _read_verified_history(self) -> list[Block]:
        persisted_blocks = self.storage_handler.get_blocks_from_db(0)
        latest_block = self.storage_handler.get_latest_block_from_db()
        expected_hash = persisted_blocks[-1].hash if persisted_blocks else None
        if (latest_block.hash if latest_block else None) != expected_hash:
            raise ValueError("Persisted chain is incomplete or changed during ordering startup")
        return persisted_blocks

    def _open_journals(self) -> None:
        storage_dir = cast(str, self.config.get("storage_dir", "journal"))
        node_id = self.nodes[0].node_id if self.nodes else "unknown"
        self.journal: EventJournal = EventJournal(
            storage_dir=storage_dir, active_log_name=f"node_{node_id}_journal.arrow"
        )
        try:
            self.rejections: OrderingRejections = OrderingRejections(EventJournal(
                storage_dir=storage_dir, active_log_name=f"node_{node_id}_rejections.arrow",
            ))
        except Exception:
            self.journal.close()
            raise
        self._journal_lookup: JournalEventLookup = JournalEventLookup(
            self.journal, idempotency.event_content_fingerprint, idempotency.verified_legacy_secure_alias,
        )

    def compact_journal(self) -> int:
        """Delete rotated journal archives fully covered by committed blocks."""
        ordered_ids = getattr(self.storage_handler, "_ordered_event_ids", None)
        if ordered_ids is None:
            return 0
        return self.journal.compact_journal(set(ordered_ids))

    def _close_journals(self) -> None:
        try:
            self.rejections.close()
        finally:
            self.journal.close()

    def _reopen_resources(self) -> None:
        self.storage_handler.reopen()
        try:
            self._open_journals()
            try:
                persisted_blocks = self._read_verified_history()
                confirmed_tip = latest_block_of(self.storage_handler)
                confirmed_count = self.blocks_created
                if confirmed_tip is not None and (
                    len(persisted_blocks) < confirmed_count
                    or persisted_blocks[confirmed_count - 1].hash != confirmed_tip.hash
                ):
                    raise ValueError("Persisted chain changed since ordering shutdown")
                extra = persisted_blocks[confirmed_count:]
                if extra and (
                    len(extra) != 1
                    or self._unconfirmed_block is None
                    or extra[0].hash != self._unconfirmed_block.hash
                ):
                    raise ValueError("Unexpected block after the last confirmed ordering block")
                self.storage_handler.restore_verified_history(persisted_blocks, confirmed_count)
                self.storage_handler.index_verified_events(persisted_blocks)
                self._recovery_blocks = persisted_blocks
            except Exception:
                self._close_journals()
                raise
        except Exception:
            self.storage_handler.close()
            raise

    def receive_event(
        self, event_data: Mapping[str, object], channel_id: str, submitter_org: str,
        *, internal: bool = False,
    ) -> str:
        """Submit a new event for ordering"""
        return self.receive_event_result(
            event_data, channel_id, submitter_org, internal=internal
        ).event_id

    def receive_event_result(
        self, event_data: Mapping[str, object], channel_id: str, submitter_org: str,
        *, internal: bool = False,
    ) -> EventAdmission:
        if self.status == OrderingStatus.MAINTENANCE:
            self.wait_for_active()

        if self.status != OrderingStatus.ACTIVE:
            status_str = self.status.value
            raise OrderingUnavailableError(f"Ordering service is in {status_str} mode")

        # Validate event_data is a dictionary
        if not isinstance(event_data, dict):
            raise ValueError(  # noqa: TRY004 - preserve the existing API error contract
                f"event_data must be a dictionary, got {type(event_data).__name__}"
            )

        self.metrics.record_received()
        # Snapshot before deriving an ID or publishing to the queue. Nested
        # caller mutations must not change the journal/block payload later.
        enriched_data = make_serializable(copy.deepcopy(event_data))
        if JOURNAL_ADMITTED_AT in enriched_data:
            raise ValueError(f"Reserved field in ordering event: {JOURNAL_ADMITTED_AT}")
        raw_event_id = enriched_data.get("event_id")
        validate_event_id(raw_event_id)
        supplied_event_id: str | None = raw_event_id if isinstance(raw_event_id, str) else None
        if supplied_event_id and supplied_event_id == idempotency.secure_request_alias(enriched_data):
            supplied_event_id = self._journal_lookup.resolve_secure_id(supplied_event_id, channel_id)
            enriched_data["event_id"] = supplied_event_id
        event_id = supplied_event_id or generate_event_id(enriched_data, channel_id)
        checked_tip = latest_block_of(self.storage_handler)
        if supplied_event_id is None:
            if self.storage_handler.may_have_ordered_event(event_id) and idempotency.is_stored_duplicate(
                self, event_id, channel_id, enriched_data
            ):
                return EventAdmission(event_id, False)
        elif self._reuse_stable_event(event_id, channel_id, submitter_org, enriched_data, checked_tip):
            return EventAdmission(event_id, False)
        enriched_data["event_id"] = event_id
        if is_reserved_event_type(enriched_data.get("event"), internal=internal):
            raise ValueError("Event type is reserved for ordering records")
        validate_storable_event(enriched_data)

        admitted_at = time.time()
        pending_event = PendingEvent(
            event_id=event_id,
            event_data=enriched_data,
            channel_id=channel_id,
            submitter_org=submitter_org,
            received_at=admitted_at,
            status=EventStatus.PENDING,
            admitted_at=admitted_at,
        )

        logged_data = {**enriched_data, "channel_id": channel_id, JOURNAL_ADMITTED_AT: admitted_at}
        enqueued = self._enqueue_event(pending_event, logged_data, checked_tip=checked_tip)
        return EventAdmission(event_id, enqueued)

    def _reuse_stable_event(
        self,
        event_id: str,
        channel_id: str,
        submitter_org: str,
        event_data: dict[str, object],
        checked_tip: Block | None,
    ) -> bool:
        existing_kind, journal_row = self._find_stable_event(event_id, channel_id, event_data)
        if existing_kind != "journal":
            return existing_kind is not None
        if journal_row is None:
            raise ValueError(f"Missing journal record for event ID {event_id}")
        # A prior journal append may have succeeded before the caller
        # lost its acknowledgement. Requeue that exact durable record.
        pending_event = PendingEvent(
            event_id=event_id,
            event_data=idempotency.event_body_from_journal(journal_row),
            channel_id=channel_id,
            submitter_org=submitter_org,
            received_at=time.time(),
            status=EventStatus.PENDING,
            admitted_at=idempotency.admitted_at_from_journal(journal_row),
        )
        self._enqueue_event(pending_event, checked_tip=checked_tip)
        return True

    def _find_stable_event(
        self,
        event_id: str,
        channel_id: str,
        candidate_data: dict[str, object],
    ) -> tuple[str | None, dict[str, object] | None]:
        """Find an existing stable ID and validate its content across all tiers."""
        return idempotency.find_stable_event(
            self, event_id, channel_id, candidate_data
        )

    def _enqueue_event(
        self, event: PendingEvent, journal_data: dict[str, object] | None = None, *, checked_tip: Block | None
    ) -> bool:
        """Reserve queue capacity before the durable write, then publish atomically."""
        return admission.enqueue_event(self, event, journal_data, checked_tip=checked_tip)

    def is_event_in_flight(self, event_id: str) -> bool:
        return event_id in self.pending_events or has_processed_event(self.storage_handler, event_id)

    def reconcile_journal_event(self, event_data: Mapping[str, object]) -> str:
        """Requeue a durable journal event without appending a second copy."""
        if not isinstance(event_data, dict):
            raise ValueError("event_data must be a dictionary")

        snapshot = make_serializable(copy.deepcopy(event_data))
        event_id = snapshot.get("event_id")
        channel_id = snapshot.get("channel_id")
        if (
            not isinstance(event_id, str)
            or not event_id.strip()
            or not isinstance(channel_id, str)
            or not channel_id.strip()
        ):
            raise ValueError("journal event must contain event_id and channel_id")

        checked_tip = latest_block_of(self.storage_handler)
        existing_kind, journal_row = self._find_stable_event(
            event_id, channel_id, snapshot
        )
        if existing_kind in {"pending", "batch", "processed", "stored"}:
            return event_id
        if existing_kind == "rejected":
            raise ValueError(f"Event ID {event_id} was already rejected")
        if existing_kind != "journal" or journal_row is None:
            raise ValueError(f"Event ID {event_id} is not present in the journal")

        if self.status != OrderingStatus.ACTIVE:
            raise RuntimeError(
                f"Ordering service is in {self.status.value} mode"
            )

        pending_event = PendingEvent(
            event_id=event_id,
            event_data=idempotency.event_body_from_journal(journal_row),
            channel_id=channel_id,
            submitter_org="recovery",
            received_at=time.time(),
            status=EventStatus.PENDING,
            admitted_at=idempotency.admitted_at_from_journal(journal_row),
        )
        self._enqueue_event(pending_event, checked_tip=checked_tip)

        return event_id

    def is_journal_event_ordered(self, event_data: dict[str, object]) -> bool:
        event_id = event_data.get("event_id")
        channel_id = event_data.get("channel_id")
        if not isinstance(event_id, str) or not isinstance(channel_id, str):
            return False
        return idempotency.is_stored_duplicate(self, event_id, channel_id, event_data)

    def get_latest_block(self) -> Block | None:
        """Retrieve the latest block for the current chain"""
        return self.storage_handler.get_latest_block_from_db()

    def take_bootstrap_blocks(self) -> list[Block] | None:
        """Transfer the verified startup snapshot once; later syncs read storage."""
        with self._commit_lock:
            blocks, self._bootstrap_blocks = self._bootstrap_blocks, None
            return blocks

    def get_blocks(self, start_index: int = 0) -> list[Block]:
        """Retrieve blocks starting from index"""
        return self.storage_handler.get_blocks(start_index)

    def get_next_block(self, timeout: float | None = None) -> Block | None:
        """Get next committed block from queue"""
        try:
            block = (
                self.commit_queue.get(timeout=timeout)
                if timeout else self.commit_queue.get_nowait()
            )
        except Empty:
            return None
        self.commit_queue.task_done()
        return block

    @property
    def block_history(self) -> deque[Block]:
        return deque(self.storage_handler.history_blocks(), maxlen=self.storage_handler.block_history.maxlen)

    @block_history.setter
    def block_history(self, value: deque[Block]) -> None:
        self.storage_handler.replace_block_history(value)

    def signal_stop(self) -> None:
        self.should_stop.set()

    def persisted_blocks(self, start_index: int = 0) -> list[Block]:
        return self.storage_handler.get_blocks_from_db(start_index)

    def get_statistics(self) -> OrderingStatistics:
        """Get current service metrics"""
        return self.metrics.get_stats()

    def force_block_creation(self, timeout: float = 3.0) -> bool:
        """
        Wait for the ordering processor to commit pending events and report completion.

        Args:
            timeout: Maximum time to wait for completion.
        """
        loop = self.loop if hasattr(self, "loop") else None
        if loop is None or not loop.is_running():
            logger.warning(
                "Ordering service loop NOT running. Cannot force block creation."
            )
            return False

        completion: Future[None] = Future()
        try:
            loop.call_soon_threadsafe(self.processor.request_forced_batch, completion)
            completion.result(timeout=timeout)
        except TimeoutError:
            completion.cancel()
            logger.warning("Timed out waiting for forced block creation")
            return False
        except (CancelledError, RuntimeError) as e:
            logger.warning("Forced block creation interrupted: %s", e)
            return False

        logger.debug(
            "Forced block creation completed. QM=%s BC=%s",
            self.commit_queue.qsize(),
            self.blocks_created,
        )
        return True

    def lockdown(self, reason: str = "Manual lockdown") -> bool:
        """Enter lockdown mode"""
        return self.maintenance.lockdown(reason)

    def resume(self) -> bool:
        """Resume from lockdown/maintenance"""
        return self.maintenance.resume()

    def flush_pool(self) -> int:
        """Emergency clear of event pool"""
        return self.maintenance.flush_pool()

    def get_service_status(self) -> OrderingServiceStatus:
        """Get comprehensive service status information"""
        healthy_nodes = sum(1 for n in self.nodes if n.is_healthy())
        leader_node = next((n.node_id for n in self.nodes if n.is_leader), None)

        return {
            "status": str(self.status.value),
            "nodes": {
                "total": len(self.nodes),
                "healthy": healthy_nodes,
                "leader": leader_node
            },
            "queues": {
                "pending_events": len(self.pending_events),
                "event_pool_size": self.event_pool.qsize(),
                "commit_queue_size": self.commit_queue.qsize()
            },
            "blocks_created": self.blocks_created,
            "configuration": {
                "block_size": self.config.get("block_size", 500),
                "batch_timeout": self.config.get("batch_timeout", 2.0),
                "worker_threads": self.config.get("worker_threads", 4)
            },
            "statistics": self.metrics.get_stats()
        }

    def get_event_status(self, event_id: str, *, require_durable_rejection: bool = False) -> EventStatusSnapshot | None:
        """Get the status of a specific event"""
        # Check pending events first
        pending = self.pending_events.get(event_id)
        if pending is not None and (not require_durable_rejection or pending.status != EventStatus.REJECTED):
            return {
                "event_id": event_id,
                "status": pending.status.value,
                "received_at": pending.received_at,
                "channel_id": pending.channel_id,
                "submitter_org": pending.submitter_org,
                "certification_result": pending.certification_result
            }

        # Check processed events in storage handler
        processed = processed_event(self.storage_handler, event_id)
        if processed is not None:
            return {
                "event_id": event_id,
                "status": processed.status.value,
                "received_at": processed.received_at,
                "channel_id": processed.channel_id,
                "submitter_org": processed.submitter_org,
                "certification_result": processed.certification_result
            }

        certification = self.certifier.get_certification(event_id)
        if self.rejections.contains(event_id):
            return {"event_id": event_id, "status": "rejected", "certification_result": certification}

        if self.storage_handler.may_have_ordered_event(event_id):
            stored = idempotency.get_ordered_event(self, event_id)
            chain_name = self.storage_handler.chain_name
            if stored is not None and (chain_name is None or stored.get("chain_name") == chain_name):
                return {"event_id": event_id, "status": "ordered", "certification_result": None}

        # Check certified events in certifier
        if certification and (certification.get("valid") or not require_durable_rejection):
            return {
                "event_id": event_id,
                "status": "certified" if certification.get("valid") else "rejected",
                "certification_result": certification
            }

        return None

    def add_validation_rule(self, rule: Callable[[dict[str, object]], bool]) -> None:
        """Add a custom validation rule for events"""
        self.certifier.add_validation_rule(rule)
