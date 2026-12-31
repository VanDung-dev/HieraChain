"""Reserve ordering capacity, then persist durably before publishing the event."""

from __future__ import annotations

import time
from typing import Any, Protocol

from hierachain.consensus.ordering.idempotency import is_live_duplicate, is_stored_duplicate
from hierachain.consensus.ordering.types import (
    OrderingBackpressureError,
    OrderingStatus,
    PendingEvent,
)
from hierachain.core.block import Block


class AdmissionHost(Protocol):
    enqueue_timeout: float
    event_pool: Any
    should_stop: Any
    status: OrderingStatus
    _commit_lock: Any
    journal: Any
    pending_events: dict[str, PendingEvent]
    admitting_events: dict[str, PendingEvent]
    storage_handler: Any


def _is_duplicate(service: AdmissionHost, event: PendingEvent, checked_tip: Block | None) -> bool:
    if is_live_duplicate(service, event):
        return True
    may_have_ordered = getattr(service.storage_handler, "may_have_ordered_event", None)
    if callable(may_have_ordered) and not may_have_ordered(event.event_id):
        return False
    return is_stored_duplicate(service, event.event_id, event.channel_id, event.event_data)


def enqueue_event(
    service: AdmissionHost,
    event: PendingEvent,
    journal_data: dict[str, object] | None = None,
    *,
    checked_tip: Block | None = None,
) -> bool:
    if not _reserve(service, event, checked_tip, journaled=journal_data is None):
        return False
    pool = service.event_pool
    try:
        if journal_data is not None and not service.journal.log_event(journal_data):
            raise RuntimeError(
                f"Failed to persist event {event.event_id} to the journal"
            )
        with pool.not_full, service._commit_lock:
            service.pending_events[event.event_id] = event
            pool._put(event)
            pool.unfinished_tasks += 1
            pool.not_empty.notify()
        return True
    finally:
        with pool.not_full:
            del service.admitting_events[event.event_id]
            pool.not_full.notify_all()


def _reserve(
    service: AdmissionHost, event: PendingEvent, checked_tip: Block | None, *, journaled: bool,
) -> bool:
    deadline = time.monotonic() + service.enqueue_timeout
    pool = service.event_pool
    admitting = service.admitting_events
    with pool.not_full:
        while True:
            has_capacity: bool = False
            if event.event_id not in admitting:
                if _is_duplicate(service, event, checked_tip):
                    return False
                has_capacity = pool.maxsize <= 0 or pool._qsize() + len(admitting) < pool.maxsize
            remaining = deadline - time.monotonic()
            is_accepting = not service.should_stop.is_set() and service.status == OrderingStatus.ACTIVE
            if not is_accepting or (not has_capacity and remaining <= 0):
                raise OrderingBackpressureError(event.event_id, journaled=journaled)
            if has_capacity:
                admitting[event.event_id] = event
                return True
            pool.not_full.wait(min(remaining, 0.05))


def wait_for_admissions(service: AdmissionHost, timeout: float) -> bool:
    pool = service.event_pool
    with pool.not_full:
        return pool.not_full.wait_for(lambda: not service.admitting_events, timeout=timeout)
