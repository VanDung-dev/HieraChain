from collections.abc import Mapping
from hashlib import sha256
from typing import TypedDict
from uuid import uuid4

from hierachain.config.serialization import dumps_canonical_json

MAX_EVENT_ID_LENGTH = 255


class EventPayload(TypedDict, total=False):
    """Fixed-shape internal event payload used between core modules."""

    entity_id: str
    event: str
    event_type: str
    timestamp: float
    event_id: str
    channel_id: str
    submitter_org: str
    submitted_by: str | None
    sender: str | None
    signature: str | None
    details: dict[str, object]


class EventStorageError(ValueError):
    pass


class EventConflictError(ValueError):
    pass


def new_event_id() -> str:
    return uuid4().hex


def secure_event_id(sender: str, nonce: str) -> str:
    identity = dumps_canonical_json([sender.removeprefix("0x").lower(), nonce])
    return "secure:" + sha256(identity).hexdigest()


def event_timestamp(event: Mapping[str, object]) -> float:
    timestamp = event.get("timestamp", 0)
    if not isinstance(timestamp, (int, float)):
        raise TypeError("Event timestamp must be numeric")
    return timestamp


def canonical_event_content(event: Mapping[str, object], *, ignored_fields: tuple[str, ...] = ()) -> bytes:
    return dumps_canonical_json({
        key: value for key, value in event.items()
        if key not in ("event_id", "channel_id", *ignored_fields)
    })


def validate_event_id(event_id: object) -> None:
    if event_id is None:
        return
    if not isinstance(event_id, str) or not event_id.strip():
        raise EventStorageError("event_id must be a non-empty string when supplied")
    _validate_text(event_id)


def _validate_text(value: str) -> None:
    if "\x00" in value:
        raise EventStorageError("Event text must not contain a null character")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise EventStorageError("Event text must be valid UTF-8") from exc


def bound_internal_event_id(event_id: str) -> str:
    if len(event_id) <= MAX_EVENT_ID_LENGTH:
        return event_id
    return sha256(event_id.encode("utf-8")).hexdigest()


def validate_storable_event(event: Mapping[str, object]) -> None:
    event_id = event.get("event_id")
    validate_event_id(event_id)
    fields = (
        ("event_id", event_id, MAX_EVENT_ID_LENGTH),
        ("entity_id", event.get("entity_id"), 255),
        ("event_type", event.get("event") or event.get("event_type", "unknown"), 100),
        ("submitted_by", event.get("submitted_by") or event.get("sender_id"), 255),
    )
    for name, value, limit in fields:
        if value is not None and (not isinstance(value, str) or len(value) > limit):
            raise EventStorageError(f"{name} must be text of at most {limit} characters")

    values: list[object] = [event]
    while values:
        value = values.pop()
        if isinstance(value, dict):
            values.extend(value.keys())
            values.extend(value.values())
        elif isinstance(value, (list, tuple)):
            values.extend(value)
        elif isinstance(value, str):
            _validate_text(value)
