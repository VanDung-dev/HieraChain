"""Stable ordering event identity across pending, batch, storage and journal tiers."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from math import isfinite
from typing import TYPE_CHECKING, Protocol

from hierachain.consensus.ordering.types import JOURNAL_ADMITTED_AT, PendingEvent
from hierachain.consensus.ordering.utils import _verify_canonical_event, generate_event_id, make_serializable
from hierachain.core.event_contract import EventConflictError, canonical_event_content, secure_event_id
from hierachain.core.proof_contract import is_proof_acknowledgement

if TYPE_CHECKING:
    from hierachain.consensus.ordering.block_builder import BlockBuilder
    from hierachain.consensus.ordering.journal_lookup import JournalCursor, JournalEventLookup, JournalRecord
    from hierachain.consensus.ordering.rejections import OrderingRejections


class _EventReader(Protocol):
    def get_event_by_id(self, event_id: str, *, chain_name: str | None = None) -> dict[str, object] | None: ...


class _EventStorage(Protocol):
    @property
    def processed_events(self) -> Mapping[str, PendingEvent]: ...

    @property
    def storage(self) -> _EventReader: ...


class _ReplayJournal(Protocol):
    def replay(self) -> Iterable[dict[str, object]]: ...


class IdempotencyHost(Protocol):
    @property
    def pending_events(self) -> Mapping[str, PendingEvent]: ...

    @property
    def storage_handler(self) -> _EventStorage: ...

    @property
    def journal(self) -> _ReplayJournal: ...


def secure_request_alias(event: Mapping[str, object]) -> str | None:
    signed = event.get("signature_content")
    nonce = event.get("nonce")
    sender = event.get("sender")
    if not isinstance(signed, dict) or not isinstance(nonce, str) or not isinstance(sender, str):
        return None
    if signed.get("nonce") != nonce or not isinstance(event.get("signature"), str):
        return None
    return secure_event_id(sender, nonce)


def verified_legacy_secure_alias(event: Mapping[str, object]) -> str | None:
    alias = secure_request_alias(event)
    if alias is None or alias == event.get("event_id") or not _verify_canonical_event(event_body_from_journal(event)):
        return None
    return alias


def event_content_fingerprint(event_data: Mapping[str, object]) -> bytes:
    if not isinstance(event_data, dict):
        raise ValueError("event content must be a dictionary")
    ignored_fields: tuple[str, ...] = (JOURNAL_ADMITTED_AT,)
    signed = event_data.get("signature_content")
    if is_proof_acknowledgement(event_data) or (
        isinstance(signed, dict) and secure_request_alias(event_data) is not None and signed.get("timestamp") is None
    ):
        ignored_fields += ("timestamp",)
    return canonical_event_content(make_serializable(event_data), ignored_fields=ignored_fields)


def assert_same_event(
    event_id: str,
    channel_id: str,
    existing_channel_id: object,
    existing_data: object,
    candidate_data: dict[str, object],
) -> None:
    if existing_channel_id != channel_id or not isinstance(existing_data, dict):
        raise EventConflictError(f"Event ID {event_id} is already bound to different content")
    if event_content_fingerprint(existing_data) != event_content_fingerprint(
        candidate_data
    ):
        raise EventConflictError(f"Event ID {event_id} is already bound to different content")


def event_body_from_journal(row: Mapping[str, object]) -> dict[str, object]:
    return {key: value for key, value in row.items() if key not in {"channel_id", JOURNAL_ADMITTED_AT}}


def admitted_at_from_journal(row: Mapping[str, object]) -> float | None:
    if JOURNAL_ADMITTED_AT not in row:
        return None
    value = row[JOURNAL_ADMITTED_AT]
    if type(value) is not float or not isfinite(value) or value <= 0:
        raise ValueError("Invalid event admission timestamp in ordering journal")
    return value


def is_live_duplicate(service: IdempotencyHost, event: PendingEvent) -> bool:
    existing = service.pending_events.get(event.event_id)
    if existing is not None:
        assert_same_event(
            event.event_id, event.channel_id, existing.channel_id,
            existing.event_data, event.event_data,
        )
        return True

    builder: BlockBuilder | None = getattr(service, "block_builder", None)
    if builder is not None and event.event_id in builder.current_batch_ids:
        batched = next(
            (
                item for item in builder.current_batch
                if item.event_id == event.event_id
            ),
            None,
        )
        if batched is None:
            raise ValueError(
                f"Cannot verify existing event content for ID {event.event_id}"
            )
        assert_same_event(
            event.event_id, event.channel_id, batched.channel_id,
            batched.event_data, event.event_data,
        )
        return True

    processed = service.storage_handler.processed_events.get(event.event_id)
    if processed is not None:
        assert_same_event(
            event.event_id, event.channel_id, processed.channel_id,
            processed.event_data, event.event_data,
        )
        return True
    rejections: OrderingRejections | None = getattr(service, "rejections", None)
    if rejections is not None and rejections.contains(event.event_id, event.channel_id):
        kind, _ = find_stable_event(service, event.event_id, event.channel_id, event.event_data)
        if kind != "rejected":
            raise ValueError(f"Rejected event {event.event_id} is missing from the ordering journal")
        return True
    return False


def find_stable_event(
    service: IdempotencyHost,
    event_id: str,
    channel_id: str,
    candidate_data: dict[str, object],
) -> tuple[str | None, dict[str, object] | None]:
    found_kind: str | None = None

    pending = service.pending_events.get(event_id)
    if pending is not None:
        assert_same_event(
            event_id, channel_id, pending.channel_id,
            pending.event_data, candidate_data,
        )
        found_kind = "pending"

    builder: BlockBuilder | None = getattr(service, "block_builder", None)
    if builder is not None and event_id in builder.current_batch_ids:
        batched = next(
            (
                item for item in builder.current_batch
                if item.event_id == event_id
            ),
            None,
        )
        if batched is None:
            raise ValueError(
                f"Cannot verify existing event content for ID {event_id}"
            )
        assert_same_event(
            event_id, channel_id, batched.channel_id,
            batched.event_data, candidate_data,
        )
        found_kind = found_kind or "batch"

    processed = service.storage_handler.processed_events.get(event_id)
    if processed is not None:
        assert_same_event(
            event_id, channel_id, processed.channel_id,
            processed.event_data, candidate_data,
        )
        found_kind = found_kind or "processed"

    if is_stored_duplicate(service, event_id, channel_id, candidate_data):
        found_kind = found_kind or "stored"

    if found_kind is not None:
        return found_kind, None

    read_since: Callable[[], tuple[list[JournalRecord], JournalCursor]] | None = getattr(
        service.journal, "read_since", None,
    )
    lookup: JournalEventLookup | None = getattr(service, "_journal_lookup", None)
    if callable(read_since) and lookup is not None and lookup.journal is service.journal:
        matching_journal_row: dict[str, object] | None = lookup.find(event_id, channel_id, candidate_data)
    elif callable(read_since):
        journal_rows, _ = read_since()
        matching_journal_row = _find_journal_row(journal_rows, event_id, channel_id, candidate_data)
    else:
        matching_journal_row = _find_journal_row(service.journal.replay(), event_id, channel_id, candidate_data)

    rejections: OrderingRejections | None = getattr(service, "rejections", None)
    if rejections is not None and rejections.contains(event_id, channel_id):
        if matching_journal_row is None:
            raise ValueError(f"Rejected event {event_id} is missing from the ordering journal")
        return "rejected", None
    if matching_journal_row is not None:
        return "journal", matching_journal_row
    return None, None


def is_stored_duplicate(
    service: IdempotencyHost, event_id: str, channel_id: str, candidate_data: dict[str, object]
) -> bool:
    stored = get_ordered_event(service, event_id)
    if stored is None:
        return False
    stored_data = stored.get("data")
    if not isinstance(stored_data, dict) or stored_data.get("event_id") != event_id:
        raise ValueError(f"Cannot verify existing event content for ID {event_id}")
    stored_channel: object = stored.get("chain_name")
    if not stored_channel:
        content = {key: value for key, value in candidate_data.items() if key != "event_id"}
        if event_id == generate_event_id(content, channel_id):
            stored_channel = channel_id
    assert_same_event(event_id, channel_id, stored_channel, stored_data, candidate_data)
    return True


def get_ordered_event(service: IdempotencyHost, event_id: str) -> dict[str, object] | None:
    storage = service.storage_handler.storage
    chain_name: str | None = getattr(service.storage_handler, "chain_name", None)
    if chain_name is None:
        return storage.get_event_by_id(event_id)
    return storage.get_event_by_id(event_id, chain_name=chain_name)


def _find_journal_row(
    journal_rows: Iterable[dict[str, object]], event_id: str, channel_id: str, candidate_data: dict[str, object],
) -> dict[str, object] | None:
    matching_journal_row: dict[str, object] | None = None
    for row in journal_rows:
        if row.get("event_id") != event_id:
            continue
        assert_same_event(
            event_id, channel_id, row.get("channel_id"), row,
            candidate_data,
        )
        matching_journal_row = row

    return matching_journal_row
