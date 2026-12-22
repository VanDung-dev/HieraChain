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
    deadline = time.monotonic() + service.enqueue_timeout
    pool = service.event_pool
    with pool.not_full:
        if _is_duplicate(service, event, checked_tip):
            return False
        while pool.maxsize > 0 and pool._qsize() >= pool.maxsize:
            remaining = deadline - time.monotonic()
            if (
                remaining <= 0
                or service.should_stop.is_set()
                or service.status != OrderingStatus.ACTIVE
            ):
                raise OrderingBackpressureError(
                    event.event_id, journaled=journal_data is None
                )
            pool.not_full.wait(min(remaining, 0.05))
            if _is_duplicate(service, event, checked_tip):
                return False
        if service.should_stop.is_set() or service.status != OrderingStatus.ACTIVE:
            raise OrderingBackpressureError(
                event.event_id, journaled=journal_data is None
            )
        with service._commit_lock:
            if _is_duplicate(service, event, checked_tip):
                return False
            if journal_data is not None and not service.journal.log_event(journal_data):
                raise RuntimeError(
                    f"Failed to persist event {event.event_id} to the journal"
                )
            service.pending_events[event.event_id] = event
            pool._put(event)
            pool.unfinished_tasks += 1
            pool.not_empty.notify()
        return True
