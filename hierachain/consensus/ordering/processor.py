"""
Ordering processor for the HieraChain ordering service.
"""

import asyncio
import logging
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import Future
from queue import Empty
from typing import TYPE_CHECKING, cast

from hierachain.consensus.ordering.admission import wait_for_admissions
from hierachain.consensus.ordering.block_manager import OrderingBlockManager
from hierachain.consensus.ordering.recovery import OrderingRecovery
from hierachain.consensus.ordering.storage import clear_processed_events, record_processed_event
from hierachain.consensus.ordering.types import (
    REJECTED_EVENT,
    EventStatus,
    OrderingLifecycleHost,
    OrderingStatus,
    PendingEvent,
)
from hierachain.core.cryptographic import verify_batch_signatures

if TYPE_CHECKING:
    from hierachain.consensus.ordering.block_builder import BlockBuilder
    from hierachain.consensus.ordering.metrics import OrderingMetrics
    from hierachain.consensus.ordering.storage import OrderingStorageHandler

logger = logging.getLogger(__name__)


def _should_process_batch(
    batch: list[PendingEvent],
    is_full: bool,
    is_timeout: bool,
    is_forced: bool,
    block_timeout: bool,
) -> bool:
    """Decide whether the current batch cycle should trigger processing."""
    if is_forced:
        return True
    if batch:
        return is_full or is_timeout
    return block_timeout


def _extract_verification_items(
    batch: list[PendingEvent]
) -> tuple[list[dict[str, str]], list[PendingEvent]]:
    """Extract public keys, messages, and signatures for batch verification."""
    verification_items: list[dict[str, str]] = []
    events_to_verify: list[PendingEvent] = []

    for event in batch:
        data = event.event_data
        if "signature_content" in data:
            continue  # Canonical envelopes are verified by the certifier, including replay.
        sender = data.get("sender")
        signature = data.get("signature")
        if not isinstance(sender, str) or not isinstance(signature, str):
            continue
        details = data.get("details", {})
        msg = (
            details.get("payload")
            if isinstance(details, dict)
            else None
        )
        if isinstance(msg, str):
            verification_items.append({
                "public_key": sender.removeprefix("0x"),
                "message": msg,
                "signature": signature.removeprefix("0x"),
            })
            events_to_verify.append(event)

    return verification_items, events_to_verify


def _remove_pending(pending_events: dict[str, PendingEvent], event_id: str) -> None:
    """Remove an event from pending_events if present."""
    pending_events.pop(event_id, None)


def _handle_certified_event(
    pending_event: PendingEvent,
    block_builder: "BlockBuilder",
    storage_handler: "OrderingStorageHandler",
    pending_events: dict[str, PendingEvent],
    metrics: "OrderingMetrics",
) -> list[dict[str, object]] | None:
    """Mark event as certified and add to block builder.

    Returns raw_block_data if a block was formed, else None.
    """
    pending_event.status = EventStatus.CERTIFIED
    metrics.record_certified()
    raw_block_data = block_builder.add_event(pending_event)
    record_processed_event(storage_handler, pending_event)
    _remove_pending(pending_events, pending_event.event_id)

    return raw_block_data


class OrderingProcessor:
    """Collects, certifies and processes events using service-owned dependencies."""

    def __init__(self, service: OrderingLifecycleHost) -> None:
        self.service: OrderingLifecycleHost = service
        
        # Internal components
        self.block_manager: OrderingBlockManager = OrderingBlockManager(service)
        self.recovery: OrderingRecovery = OrderingRecovery(service, self)
        
        # Batch management
        self.current_batch: list[PendingEvent] = []
        self.last_batch_time: float = time.time()
        self._force_requests: set[Future[None]] = set()
        self._consecutive_failures: int = 0
        self._tombstoned_event_ids: set[str] = set()

        self.batch_size: int = cast(
            int, service.config.get("batch_size") or service.config.get("block_size") or 100,
        )
        self.batch_timeout: float = cast(float, service.config.get("batch_timeout", 0.1))

    async def run_async(self) -> None:
        """Main async processing loop"""
        await self._initialize_service()

        try:
            while not self.service.should_stop.is_set():
                if self.service.status == OrderingStatus.LOCKDOWN:
                    await asyncio.sleep(0.05)
                    continue
                await self._collect_next_event(self.current_batch)
                if self.service.status == OrderingStatus.LOCKDOWN:
                    continue
                self.last_batch_time = await self._handle_batch_logic(
                    self.current_batch,
                    self.last_batch_time,
                    self.batch_size,
                )
        except Exception as e:
            logger.error("Error in processor loop; stopping in MAINTENANCE: %s", e)
            self._mark_processing_failed()
            raise
        finally:
            for request in self._force_requests:
                request.cancel()
            self._force_requests.clear()

    async def _initialize_service(self) -> None:
        """Perform service initialization and state recovery"""
        with self.service._commit_lock:
            if self.service.should_stop.is_set() or self.service.status in (
                OrderingStatus.SHUTDOWN,
                OrderingStatus.ERROR,
            ):
                return
            if self.service.status != OrderingStatus.LOCKDOWN:
                self.service.status = OrderingStatus.MAINTENANCE
            self.service._recovering = True
        try:
            unconfirmed = self.service._unconfirmed_block
            if unconfirmed is not None:
                await self.block_manager.recover_unconfirmed_block(unconfirmed)
            while not wait_for_admissions(self.service, timeout=0.5):
                if self.service.should_stop.is_set():
                    return
            self._discard_volatile_events()
            await self.recovery.recover_state_async()
            with self.service._commit_lock:
                if self.service.status == OrderingStatus.MAINTENANCE:
                    self.service.status = OrderingStatus.ACTIVE
                    logger.info("Ordering Service is now ACTIVE")
        finally:
            with self.service._commit_lock:
                self.service._recovering = False

    def _discard_volatile_events(self) -> None:
        pool = self.service.event_pool
        with pool.not_full:
            for _ in range(pool._qsize()):
                pool._get()
                pool.unfinished_tasks -= 1
            if pool.unfinished_tasks == 0:
                pool.all_tasks_done.notify_all()
            self.service.pending_events.clear()
            pool.not_full.notify_all()
        self.service.block_builder.force_create_block()
        clear_processed_events(self.service.storage_handler)

    def _drain_event_pool(self, batch: list[PendingEvent]) -> None:
        """Drain ready events from the queue synchronously up to batch_size."""
        batch_size = self.batch_size
        while len(batch) < batch_size:
            try:
                pending_event = self.service.event_pool.get_nowait()
                batch.append(pending_event)
                self.service.event_pool.task_done()
            except Empty:
                break

    async def _wait_and_drain_event(self, batch: list[PendingEvent]) -> None:
        """Wait for the next event in thread and drain any others that arrive."""
        try:
            pending_event = await asyncio.to_thread(self.service.event_pool.get, timeout=min(self.batch_timeout, 0.1))
            batch.append(pending_event)
            self.service.event_pool.task_done()
            self._drain_event_pool(batch)
        except Empty:
            pass
        except RuntimeError as e:
            if "shutdown" in str(e).lower() or "event loop is closed" in str(e).lower():
                pass
            else:
                raise e

    async def _collect_next_event(self, batch: list[PendingEvent]) -> None:
        """Try to collect events from the pool. Sleeps if batch has items, blocks if empty."""
        if self.service.should_stop.is_set():
            return

        self._drain_event_pool(batch)

        if self._force_requests:
            return

        if len(batch) < self.batch_size:
            if not batch:
                await self._wait_and_drain_event(batch)
            else:
                await asyncio.sleep(0.001)

    async def _handle_batch_logic(
        self,
        batch: list[PendingEvent],
        last_batch_time: float,
        batch_size: int,
    ) -> float:
        """
        Decide if a batch should be processed or if timeout blocks should be checked.
        """
        is_full = len(batch) >= batch_size
        is_timeout = (time.time() - last_batch_time) > self.batch_timeout
        if self._force_requests:
            self._force_requests = {request for request in self._force_requests if not request.cancelled()}
        force_requests = tuple(self._force_requests)
        is_forced = bool(force_requests)

        should_act = _should_process_batch(
            batch, is_full,
            is_timeout,
            is_forced,
            self.block_manager.is_block_timeout(),
        )

        if not should_act:
            return last_batch_time

        if batch:
            await self.process_batch(list(batch))
            batch.clear()

        flush_builder = is_forced and self.service.event_pool.empty()
        await self.block_manager.check_timeout_block_creation(force=flush_builder)

        if flush_builder:
            self._force_requests.difference_update(force_requests)
            for request in force_requests:
                if request.set_running_or_notify_cancel():
                    request.set_result(None)

        return time.time()

    async def process_replayed_event(self, pending_event: PendingEvent) -> None:
        """Process a journal event while retaining non-freshness certification."""
        if pending_event.admitted_at is not None:
            await self.process_single_event(pending_event, quarantine_on_crash=False)
            return
        await self.process_single_event(
            pending_event, allow_stale_timestamp=True, quarantine_on_crash=False
        )
        if (
            pending_event.status is EventStatus.REJECTED
            and pending_event.event_id not in self._tombstoned_event_ids
        ):
            raise ValueError(f"Replay rejected event {pending_event.event_id}")

    def request_forced_batch(self, completion: Future[None]) -> None:
        self._force_requests.add(completion)

    async def process_batch(self, batch: list[PendingEvent]) -> None:
        """Process a batch of events with parallel signature verification"""
        verification_items, events_to_verify = _extract_verification_items(batch)

        if verification_items:
            await self._verify_batch_signatures_async(
                verification_items, events_to_verify
            )

        await self._handle_processed_batch(batch)

    async def _verify_batch_signatures_async(
        self,
        verification_items: Sequence[Mapping[str, object]],
        events_to_verify: list[PendingEvent],
    ) -> None:
        """Execute parallel batch signature verification using the process pool."""
        try:
            if len(verification_items) < 4:
                results: list[bool] = verify_batch_signatures(verification_items)
            else:
                results = await asyncio.to_thread(
                    verify_batch_signatures, verification_items
                )
            if len(results) != len(events_to_verify):
                raise ValueError(
                    f"Batch verification returned {len(results)} results for {len(events_to_verify)} events"
                )
        except Exception as e:
            logger.warning("Batch verification unavailable, verifying events individually: %s", e)
            return

        for event, is_valid in zip(events_to_verify, results, strict=True):
            if is_valid:
                event.signature_verified = True
            else:
                self._reject_event(event, persist=True)
                logger.warning("Event %s rejected (invalid signature)", event.event_id)

    def _reject_event(self, event: PendingEvent, *, persist: bool) -> None:
        if persist:
            self.service.rejections.record(event)
        event.status = EventStatus.REJECTED
        self.service.metrics.record_rejected()
        _remove_pending(self.service.pending_events, event.event_id)

    async def _handle_processed_batch(self, batch: list[PendingEvent]) -> None:
        """
        Process each event in the batch after verification is complete.
        Certification and block creation stay in event order so a batch that
        spans multiple blocks cannot commit those blocks out of sequence.
        """
        for event in batch:
            if event.status == EventStatus.REJECTED:
                _remove_pending(self.service.pending_events, event.event_id)
                continue
            await self.process_single_event(event)

    async def process_single_event(
        self,
        pending_event: PendingEvent,
        *,
        allow_stale_timestamp: bool = False,
        quarantine_on_crash: bool = True,
    ) -> None:
        """Process a single event through certification and ordering"""
        try:
            pending_event.status = EventStatus.PROCESSING
            try:
                certification_result = self.service.certifier.validate(
                    pending_event,
                    allow_stale_timestamp=allow_stale_timestamp,
                )
            except Exception as e:
                if (
                    quarantine_on_crash
                    and not allow_stale_timestamp
                    and self._tombstone_or_trip_breaker(pending_event, e)
                ):
                    return
                raise
            pending_event.certification_result = certification_result

            if certification_result["valid"]:
                try:
                    raw_block_data = _handle_certified_event(
                        pending_event,
                        self.service.block_builder,
                        self.service.storage_handler,
                        self.service.pending_events,
                        self.service.metrics,
                    )
                except Exception as e:
                    if self._tombstone_or_trip_breaker(pending_event, e):
                        return
                    raise
                if raw_block_data:
                    await self.block_manager.create_block_async(raw_block_data)
            else:
                self._reject_event(pending_event, persist=not allow_stale_timestamp)
            self._consecutive_failures = 0

        except Exception as e:
            logger.error("Error processing event %s: %s", pending_event.event_id, e)
            self._mark_processing_failed()
            raise

    def _tombstone_or_trip_breaker(self, pending_event: PendingEvent, error: Exception) -> bool:
        """Durably tombstone one poison event, unless failures look global.

        Returns True when the event was tombstoned in the ordering journal
        and processing may continue; False trips the circuit breaker so the
        caller re-raises into MAINTENANCE (a globally broken certifier or
        builder must not silently quarantine the whole journal).
        """
        if self._consecutive_failures + 1 >= 5:
            logger.error(
                "Ordering circuit breaker tripped after %d consecutive processing failures; "
                "last event %s failed with %s",
                self._consecutive_failures + 1, pending_event.event_id, error,
            )
            self._mark_processing_failed()
            return False
        tombstone = {
            "event": REJECTED_EVENT,
            "entity_id": pending_event.event_id,
            "channel_id": pending_event.channel_id,
            "timestamp": time.time(),
            "details": {"reason": type(error).__name__},
        }
        try:
            written = self.service.journal.log_event(tombstone)
        except Exception:
            logger.exception(
                "Could not write poison tombstone for event %s", pending_event.event_id
            )
            return False
        if not written:
            return False
        logger.error(
            "Tombstoned poison event %s after %s: %s",
            pending_event.event_id, type(error).__name__, error,
        )
        try:
            self.service.rejections.record(pending_event)
        except Exception:
            logger.warning(
                "Poison tombstone for %s is durable in the ordering journal; "
                "the separate rejection record could not be written",
                pending_event.event_id,
            )
        pending_event.status = EventStatus.REJECTED
        self.service.metrics.record_rejected()
        _remove_pending(self.service.pending_events, pending_event.event_id)
        self._tombstoned_event_ids.add(pending_event.event_id)
        self._consecutive_failures += 1
        return True

    def _mark_processing_failed(self) -> None:
        with self.service._commit_lock:
            if not self.service.should_stop.is_set() and self.service.status == OrderingStatus.ACTIVE:
                self.service.status = OrderingStatus.MAINTENANCE
