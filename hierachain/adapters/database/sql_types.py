from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Protocol, TypedDict, cast


class SQLRow(Protocol):
    def __getitem__(self, column: str, /) -> object: ...


class SQLCursor(Protocol):
    def execute(self, query: str, parameters: Sequence[object] | Mapping[str, object] = (), /) -> object: ...

    def executemany(self, query: str, parameters: Iterable[Sequence[object]], /) -> object: ...

    def fetchone(self) -> SQLRow | None: ...

    def fetchall(self) -> Sequence[SQLRow]: ...

    def __iter__(self) -> Iterator[SQLRow]: ...

    @property
    def rowcount(self) -> int: ...

    def close(self) -> None: ...


class SQLConnection(Protocol):
    def cursor(self) -> SQLCursor: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...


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


def read_count(cursor: SQLCursor, column: str) -> int:
    row = cursor.fetchone()
    if row is None:
        raise TypeError("SQL COUNT query returned no row")
    return cast(int, row[column])
