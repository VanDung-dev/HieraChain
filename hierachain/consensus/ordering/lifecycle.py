"""Ordering status transitions, processor watchdog and shutdown contract."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from _thread import LockType, RLock
from queue import Queue
from typing import TYPE_CHECKING, Protocol, SupportsIndex, SupportsInt, cast

from hierachain.consensus.ordering.processor import OrderingProcessor
from hierachain.consensus.ordering.types import OrderingStatus, PendingEvent

if TYPE_CHECKING:
    from hierachain.consensus.ordering.block_builder import BlockBuilder
    from hierachain.consensus.ordering.certifier import EventCertifier
    from hierachain.consensus.ordering.journal_lookup import JournalEventLookup
    from hierachain.consensus.ordering.metrics import OrderingMetrics
    from hierachain.consensus.ordering.rejections import OrderingRejections
    from hierachain.consensus.ordering.storage import OrderingStorageHandler
    from hierachain.core.block import Block
    from hierachain.journal.journal import EventJournal
    from hierachain.security.identity_loader import NodeIdentity

logger = logging.getLogger(__name__)

_ACTIVATION_TIMEOUT_DEFAULT = -1.0


class OrderingLifecycleHost(Protocol):
    config: dict[str, object]
    should_stop: threading.Event
    processor: OrderingProcessor
    processing_thread: threading.Thread | None
    loop: asyncio.AbstractEventLoop
    event_pool: Queue[PendingEvent]
    commit_queue: Queue[Block]
    storage_handler: OrderingStorageHandler
    journal: EventJournal
    rejections: OrderingRejections
    block_builder: BlockBuilder
    certifier: EventCertifier
    metrics: OrderingMetrics
    pending_events: dict[str, PendingEvent]
    node_identity: NodeIdentity
    blocks_created: int
    enqueue_timeout: float
    _unconfirmed_block: Block | None
    _bootstrap_blocks: list[Block] | None
    _journal_lookup: JournalEventLookup
    _recovery_blocks: list[Block] | None
    _status: OrderingStatus
    _recovering: bool
    _commit_lock: RLock
    _lifecycle_lock: LockType

    @property
    def status(self) -> OrderingStatus: ...

    @status.setter
    def status(self, value: OrderingStatus) -> None: ...

    def _reopen_resources(self) -> None: ...

    def _close_journals(self) -> None: ...

    def compact_journal(self) -> int: ...


class OrderingLifecycleMixin(OrderingLifecycleHost):
    @property
    def status(self) -> OrderingStatus:
        return self._status

    @status.setter
    def status(self, value: OrderingStatus) -> None:
        with self._commit_lock:
            self._status = value

    def _start_processing_thread(self) -> None:
        """Start the processor, which replays the journal before accepting events."""
        thread = threading.Thread(
            target=self._init_processing_thread,
            daemon=True,
            name="OrderingProcessor"
        )
        self.processing_thread = thread
        thread.start()

    def _init_processing_thread(self) -> None:
        """Entry point for the background processing thread with watchdog restart."""
        restart_setting = cast(str | SupportsInt | SupportsIndex, self.config.get("processor_max_restarts", 5))
        max_restarts = int(restart_setting)
        failures: int = 0
        while not self.should_stop.is_set():
            was_active = self.status == OrderingStatus.ACTIVE
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)
            try:
                self.loop.run_until_complete(self.processor.run_async())
                return
            except Exception as exc:
                with self._commit_lock:
                    if self.should_stop.is_set() or self.status == OrderingStatus.SHUTDOWN:
                        return
                    failures += 1
                    if failures > max_restarts:
                        self.status = OrderingStatus.ERROR
                    elif self.status != OrderingStatus.LOCKDOWN:
                        self.status = OrderingStatus.MAINTENANCE
                logger.error(
                    "Ordering processor stopped unexpectedly; restart %d/%d: %s",
                    failures, max_restarts, exc,
                )
                if failures > max_restarts:
                    logger.critical(
                        "Ordering processor exceeded %d restarts; manual intervention required",
                        max_restarts,
                    )
                    return
                self.processor = OrderingProcessor(self)
                delay = 0.1 if was_active else min(2 ** (failures - 1), 30)
                if self.should_stop.wait(delay):
                    return
            finally:
                self.loop.close()

    def wait_for_active(self, timeout: float | None = _ACTIVATION_TIMEOUT_DEFAULT) -> bool:
        """
        Wait for the service to become active.

        Args:
            timeout: Maximum time to wait in seconds, or None to finish recovery.
                When omitted, the configured activation timeout (default 5s) applies.

        Returns:
            True if active, False on timeout, shutdown, or processor failure.
        """
        if timeout is not None and timeout < 0:
            configured = getattr(self, "_activation_timeout", None)
            timeout = configured if configured is not None else 5.0
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if self.should_stop.is_set() or not self.processing_thread or not self.processing_thread.is_alive():
                return False
            if self.status == OrderingStatus.ACTIVE:
                return True
            if deadline is not None and time.monotonic() >= deadline:
                return False
            time.sleep(0.05)

    def start(self) -> None:
        """Start or restart the ordering service"""
        with self._lifecycle_lock:
            if self.processing_thread is not None and self.processing_thread.is_alive():
                return
            if self.status == OrderingStatus.SHUTDOWN:
                self._reopen_resources()
            self.processor = OrderingProcessor(self)
            self.should_stop.clear()
            self.status = OrderingStatus.MAINTENANCE
            self._start_processing_thread()
        logger.info("Ordering service started")

    def shutdown(self) -> None:
        """Graceful service shutdown"""
        with self._lifecycle_lock:
            if self.status == OrderingStatus.SHUTDOWN:
                return
            logger.info("Ordering service shutting down...")
            with self._commit_lock:
                self.status = OrderingStatus.SHUTDOWN
                self.should_stop.set()
            with self.event_pool.not_full:
                self.event_pool.not_full.notify_all()
            if self.processing_thread and self.processing_thread.is_alive():
                # In-flight processing must finish before releasing its storage and writer lease.
                self.processing_thread.join(timeout=10)
                if self.processing_thread.is_alive():
                    logger.critical(
                        "Ordering processing thread did not stop within 10s; proceeding with shutdown"
                    )
            try:
                self.compact_journal()
            except Exception:
                logger.warning("Journal compaction during shutdown failed", exc_info=True)
            try:
                self.storage_handler.close()
            finally:
                self._close_journals()
        logger.info("Ordering service shutdown complete.")
