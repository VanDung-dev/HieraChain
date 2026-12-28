"""Arrow batch codec helpers for the event journal."""

import json
import logging
import math
from collections.abc import Generator, Iterable, Mapping
from typing import BinaryIO, TypedDict, cast

import pyarrow as pa

from hierachain.config.serialization import dumps_json, loads_json
from hierachain.journal.journal_constants import _JOURNAL_DATA_MARKER
from hierachain.journal.journal_io import _read_next_batch

logger = logging.getLogger(__name__)


class JournalRecord(TypedDict, total=False):
    """One unpacked journal row with the fixed internal event shape."""

    entity_id: str
    event: str
    timestamp: float
    details: dict[str, object]
    data: object
    event_id: str
    channel_id: str
    submitted_by: str | None
    sender: str | None
    signature: str | None


def _sanitize_json_value(value: object) -> object:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"$binary": bytes(value).hex()}
    if isinstance(value, Mapping):
        sanitized = {str(key): _sanitize_json_value(item) for key, item in value.items()}
        if set(sanitized) == {"$binary"}:
            return {"$binary": {_JOURNAL_DATA_MARKER: sanitized["$binary"]}}
        return sanitized
    if isinstance(value, (list, tuple)):
        return [_sanitize_json_value(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return [
            _sanitize_json_value(item)
            for item in sorted(value, key=repr)
        ]
    return str(value)


def _decode_binary_marker(value: object) -> object:
    if isinstance(value, dict) and set(value) == {"$binary"}:
        content = value["$binary"]
        if isinstance(content, dict) and set(content) == {_JOURNAL_DATA_MARKER}:
            return {"$binary": _decode_binary_marker(content[_JOURNAL_DATA_MARKER])}
        if isinstance(content, str):
            try:
                return bytes.fromhex(content)
            except ValueError:
                return value
    if isinstance(value, dict):
        return {key: _decode_binary_marker(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_decode_binary_marker(item) for item in value]
    return value


def _process_details_field(ev: dict[str, object]) -> None:
    """Convert details dict to list of tuples for Arrow map type."""
    details = ev.get("details")
    if isinstance(details, dict):
        ev["details"] = [(k, str(v)) for k, v in details.items()]
    elif details is None:
        ev["details"] = []


def _pack_extra_fields(ev: dict[str, object], raw_data: Mapping[str, object]) -> None:
    """Pack fields outside the Arrow schema alongside the original data value."""
    schema_fields = ["entity_id", "event", "timestamp", "data", "details"]
    extra_fields = {key: value for key, value in raw_data.items() if key not in schema_fields}
    original_details = raw_data.get("details")
    if not extra_fields and not isinstance(original_details, dict):
        if "data" in raw_data and isinstance(raw_data.get("data"), (bytes, bytearray, memoryview)):
            data_bytes = bytes(cast(bytes | bytearray | memoryview, raw_data["data"]))
            ev["data"] = dumps_json({"$binary": data_bytes.hex()}).encode("utf-8")
        return

    data_value: object = raw_data.get("data") if "data" in raw_data else ev.get("data")
    if isinstance(data_value, (bytes, bytearray, memoryview)):
        data_value = {"$binary": bytes(data_value).hex()}
    else:
        data_value = _sanitize_json_value(data_value)

    envelope: dict[str, object] = {_JOURNAL_DATA_MARKER: {
        "data": data_value,
        "extra": _sanitize_json_value(extra_fields),
        "fields": [str(field) for field in raw_data],
    }}
    if isinstance(original_details, dict):
        envelope[_JOURNAL_DATA_MARKER]["details"] = _sanitize_json_value(original_details)
    try:
        ev["data"] = dumps_json(envelope).encode("utf-8")
    except (TypeError, ValueError, UnicodeDecodeError):
        envelope[_JOURNAL_DATA_MARKER]["data"] = str(data_value)
        envelope[_JOURNAL_DATA_MARKER]["extra"] = {
            str(key): str(value) for key, value in extra_fields.items()
        }
        ev["data"] = dumps_json(envelope).encode("utf-8")


def _serialize_data_field(ev: dict[str, object]) -> None:
    """Ensure 'data' is bytes, serializing if necessary."""
    data = ev.get("data")
    if data is None:
        ev["data"] = b"null"
        return
    if isinstance(data, bytes):
        return
    if isinstance(data, (bytearray, memoryview)):
        ev["data"] = bytes(data)
        return

    try:
        sanitized = _sanitize_json_value(data)
        ev["data"] = dumps_json(sanitized).encode("utf-8")
    except (TypeError, ValueError, UnicodeDecodeError) as e:
        logger.warning("Could not JSON serialize 'data' field: %s. Using str().", e)
        ev["data"] = dumps_json(str(data)).encode("utf-8")


def _serialize_arrow_batch(batch: pa.RecordBatch) -> bytes:
    """Serialize one record batch as a self-contained Arrow IPC stream."""
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, batch.schema) as writer:
        writer.write_batch(batch)
    return sink.getvalue().to_pybytes()


def _apply_extra_fields(row: dict[str, object], extra_data: Mapping[str, object]) -> None:
    """Merge extra data into row only for non-existent keys."""
    for k, v in extra_data.items():
        if k not in row:
            row[k] = v


def _unpack_extra_field_content(row: dict[str, object], data_content: object) -> None:
    """Restore data and extra fields from the journal's binary JSON column."""
    if data_content is None:
        row["data"] = None
        return
    try:
        decoded = loads_json(cast(str | bytes | bytearray, data_content))
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError, ValueError):
        if isinstance(data_content, (bytes, bytearray, memoryview)):
            row["data"] = bytes(data_content)
        elif isinstance(data_content, str):
            row["data"] = data_content
        else:
            row["data"] = None
        return

    if isinstance(decoded, dict):
        envelope = decoded.get(_JOURNAL_DATA_MARKER)
        fields = envelope.get("fields") if isinstance(envelope, dict) else None
        if (
            isinstance(envelope, dict)
            and {"data", "extra"} <= set(envelope) <= {"data", "extra", "details", "fields"}
            and isinstance(envelope["extra"], dict)
            and ("details" not in envelope or isinstance(envelope["details"], dict))
            and ("fields" not in envelope or (
                isinstance(fields, list)
                and all(isinstance(name, str) for name in fields)
            ))
        ):
            row["data"] = _decode_binary_marker(envelope["data"])
            if "details" in envelope:
                row["details"] = _decode_binary_marker(envelope["details"])
            _apply_extra_fields(
                row,
                cast(dict[str, object], _decode_binary_marker(envelope["extra"])),
            )
            if isinstance(fields, list):
                for name in set(row) - set(fields):
                    row.pop(name)
            return

        if set(decoded) == {"$binary"}:
            row["data"] = _decode_binary_marker(decoded)
            return

        # Old journal frames stored only the packed extra-field object in this column.
        _apply_extra_fields(row, decoded)
        row["data"] = _decode_binary_marker(decoded)
        return
    row["data"] = _decode_binary_marker(decoded)


def _unpack_row_data(row: dict[str, object]) -> JournalRecord:
    """Unpack details and extra data from a record row."""
    # Unpack 'details' map back to dict
    if details := row.get("details"):
        entries = cast(Mapping[str, object] | Iterable[tuple[str, object]], details)
        try:
            row["details"] = dict(entries)
        except (TypeError, ValueError):
            row["details"] = {}

    # Unpack 'data' if it contains extra fields
    _unpack_extra_field_content(row, row.get("data"))

    return cast(JournalRecord, row)


def _iterate_journal_batches(
    f: BinaryIO, schema: pa.Schema
) -> Generator[dict[str, object], None, None]:
    """Helper generator to iterate over batches in a journal file."""
    while True:
        batch_data = _read_next_batch(f)
        if batch_data is None:
            break

        try:
            try:
                batch: pa.RecordBatch = pa.ipc.read_record_batch(batch_data, schema)
            except (OSError, pa.ArrowException, ValueError):
                reader = pa.ipc.open_stream(batch_data)
                batch = reader.read_next_batch()
            for row in batch.to_pylist():
                yield cast(dict[str, object], _unpack_row_data(row))
        except (OSError, UnicodeDecodeError, pa.ArrowException, StopIteration, TypeError, ValueError) as arrow_err:
            raise ValueError(f"Corrupt Arrow batch in journal: {arrow_err}") from arrow_err
