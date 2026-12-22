from collections.abc import Iterable, Iterator, Mapping, Sequence
from decimal import Decimal
from typing import Protocol, TypedDict, cast

from hierachain.config.serialization import (
    loads_json,
    require_json_float,
    require_json_int,
    require_json_string,
    require_optional_json_string,
)


class SQLRow(Protocol):
    def __getitem__(self, column: str, /) -> object:
        ...


class SQLCursor(Protocol):
    def execute(self, query: str, parameters: Sequence[object] | Mapping[str, object] = (), /) -> object:
        ...

    def executemany(self, query: str, parameters: Iterable[Sequence[object]], /) -> object:
        ...

    def fetchone(self) -> SQLRow | None:
        ...

    def fetchall(self) -> Sequence[SQLRow]:
        ...

    def __iter__(self) -> Iterator[SQLRow]:
        ...

    @property
    def rowcount(self) -> int:
        ...

    def close(self) -> None:
        ...


class SQLConnection(Protocol):
    def cursor(self) -> SQLCursor:
        ...

    def commit(self) -> None:
        ...

    def rollback(self) -> None:
        ...


class StoredBlock(TypedDict):
    index: int
    events: list[dict[str, object]]
    timestamp: float
    previous_hash: str
    nonce: int
    hash: str
    merkle_root: str | None
    creator_id: str | None
    signature: str | None


class StoredChain(TypedDict):
    name: str
    chain_type: str
    domain_type: str | None
    chain: list[StoredBlock]
    pending_events: list[dict[str, object]]


def stored_block_from_row(
    block_row: SQLRow, events: list[dict[str, object]]
) -> StoredBlock:
    """Decode one DB block row at the storage boundary (fails loud on bad types)."""
    metadata: dict[str, object] = {}
    raw: object = None
    try:
        raw = block_row["metadata_json"]
    except (KeyError, IndexError, TypeError):
        raw = None
    if raw:
        decoded: object = loads_json(raw) if isinstance(raw, (str, bytes, bytearray)) else raw
        if not isinstance(decoded, dict):
            raise TypeError("Block metadata_json must decode to an object")
        metadata = cast(dict[str, object], decoded)
    timestamp_value: object = block_row["timestamp"]
    if isinstance(timestamp_value, Decimal):
        timestamp_value = float(timestamp_value)
    return {
        "index": require_json_int(block_row["index"]),
        "events": events,
        "timestamp": require_json_float(timestamp_value),
        "previous_hash": require_json_string(block_row["previous_hash"]),
        "nonce": require_json_int(block_row["nonce"]),
        "hash": require_json_string(block_row["hash"]),
        "merkle_root": require_optional_json_string(metadata.get("merkle_root")),
        "creator_id": require_optional_json_string(metadata.get("creator_id")),
        "signature": require_optional_json_string(metadata.get("signature")),
    }


def read_count(cursor: SQLCursor, column: str) -> int:
    row = cursor.fetchone()
    if row is None:
        raise TypeError("SQL COUNT query returned no row")
    return require_json_int(row[column])
