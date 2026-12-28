"""
SQL Adapter Base for HieraChain Ledger.

This module provides the abstract base class for all SQL database adapters.
Subclasses must implement:
- _get_connection(): context manager yielding a DB-API connection
- _init_schema(): create tables and indexes

Template method pattern:
- Public methods (store_chain, load_chain, etc.) are in the base class
- Each calls a corresponding _execute_* method with DB-specific SQL
- Default _execute_* implementations use SQLite-compatible dialect
- Override specific _execute_* methods for other DB dialects (MySQL, PostgreSQL, etc.)
"""

import time
from collections.abc import Generator, Mapping, Sequence
from contextlib import closing
from typing import TypeVar, cast

from hierachain.adapters.database.base.core import _SQLBaseCore
from hierachain.adapters.database.sql_types import (
    SQLConnection,
    SQLCursor,
    SQLRow,
    StoredBlock,
)
from hierachain.config.serialization import dumps_json, loads_json

_Result = TypeVar("_Result")
_Row_co = TypeVar("_Row_co", covariant=True)
_Row = TypeVar("_Row")


class SQLBlockStorage(_SQLBaseCore):
    _block_range_placeholder = "?"

    def _execute_fetch_blocks_with_events(
        self, cursor: SQLCursor, chain_name: str,
    ) -> list[StoredBlock]:
        """Default SQLite implementation."""
        p = self._block_range_placeholder
        cursor.execute(
            f'SELECT b.*, e.id AS event_row_id, e.entity_id AS event_entity_id, '
            f'e.event_type AS event_type, e.timestamp AS event_timestamp, e.data AS event_data '
            f'FROM blocks b LEFT JOIN events e ON e.chain_name=b.chain_name AND e.block_hash=b.hash '
            f'WHERE b.chain_name={p} '
            f'ORDER BY b."index", e.id',
            (chain_name,),
        )
        blocks: list[StoredBlock] = []
        block: StoredBlock | None = None
        events: list[dict[str, object]] = []
        previous_index: int | None = None
        for row in cursor:
            index = cast(int, row["index"])
            if block is None or index != previous_index:
                if block is not None:
                    blocks.append(block)
                events = []
                block = self._create_block_data(row, events)
                previous_index = index
            if row["event_row_id"] is not None:
                events.append(self._create_event_from_row({
                    "chain_name": row["chain_name"],
                    "entity_id": row["event_entity_id"],
                    "event_type": row["event_type"],
                    "timestamp": row["event_timestamp"],
                    "data": row["event_data"],
                }))
        if block is not None:
            blocks.append(block)
        return blocks
    @staticmethod
    def _execute_fetch_block_rows(cursor: SQLCursor, chain_name: str) -> Sequence[SQLRow]:
        """Default SQLite implementation."""
        cursor.execute(
            """SELECT * FROM blocks WHERE chain_name = ? ORDER BY "index" """,
            (chain_name,),
        )
        return cursor.fetchall()
    def _execute_fetch_block_events(self, cursor: SQLCursor, block_hash: str) -> list[dict[str, object]]:
        """Default SQLite implementation."""
        cursor.execute(
            """
            SELECT chain_name, entity_id, event_type, timestamp, data
            FROM events WHERE block_hash = ? ORDER BY id
            """,
            (block_hash,),
        )
        return [self._create_event_from_row(row) for row in cursor.fetchall()]
    def save_block(self, block_data: Mapping[str, object]) -> bool:
        """Append a block and its events into the database."""
        def _op() -> bool:
            with self._get_connection() as conn:
                return self._execute_save_block(conn, block_data)
        result = self._execute_with_error_handling(
            "save_block", _op,
            block_index=block_data.get("index"),
            chain_name=block_data.get("chain_name"),
        )
        return result if result is not None else False
    def _block_append_decision(
        self, cursor: SQLCursor, chain_name: str, block_data: Mapping[str, object], metadata: Mapping[str, object],
    ) -> bool | None:
        p = self._block_range_placeholder
        index = block_data["index"]
        if type(index) is not int or index < 0:
            return False
        cursor.execute(
            f'SELECT "index", hash FROM blocks WHERE chain_name = {p} ORDER BY "index" DESC LIMIT 1',
            (chain_name,),
        )
        tip = cursor.fetchone()
        if tip is None:
            return None
        tip_index = cast(int, tip["index"])
        if index > tip_index:
            if index == tip_index + 1 and block_data["previous_hash"] == tip["hash"]:
                return None
            return False
        existing = self._execute_get_block_by_index(cursor, index, chain_name)
        return existing is not None and (
            existing["hash"] == block_data["hash"]
            and existing["previous_hash"] == block_data["previous_hash"]
            and existing["timestamp"] == block_data["timestamp"]
            and existing["nonce"] == block_data.get("nonce", 0)
            and existing["merkle_root"] == metadata.get("merkle_root", "")
            and existing["creator_id"] == metadata.get("creator_id")
            and existing["signature"] == metadata.get("signature")
            and dumps_json(existing["events"], sort_keys=True)
            == dumps_json(block_data.get("events", []), sort_keys=True)
        )
    @staticmethod
    def _block_metadata(block_data: Mapping[str, object]) -> dict[str, object]:
        metadata: object = block_data.get("metadata_json") or block_data.get("metadata") or {}
        if isinstance(metadata, (str, bytes)):
            metadata = loads_json(metadata)
        if not isinstance(metadata, dict):
            raise ValueError("Block metadata must be an object")
        if block_data.get("merkle_root") and "merkle_root" not in metadata:
            return {**metadata, "merkle_root": block_data["merkle_root"]}
        return cast(dict[str, object], metadata)
    def _execute_save_block(self, conn: SQLConnection, block_data: Mapping[str, object]) -> bool:
        """Default SQLite implementation — append block then insert events."""
        cursor = conn.cursor()
        chain_name = str(block_data.get("chain_name", ""))
        idx = block_data["index"]

        # Ensure parent chain record exists to satisfy Foreign Key constraints
        if chain_name:
            cursor.execute(
                "INSERT OR IGNORE INTO chains (name, chain_type, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (chain_name, "sub", time.time(), time.time()),
            )

        events = cast(Sequence[Mapping[str, object]], block_data.get("events", []))
        metadata = self._block_metadata(block_data)
        decision = self._block_append_decision(cursor, chain_name, block_data, metadata)
        if decision is not None:
            conn.commit()
            return decision

        cursor.execute(
            """
            INSERT INTO blocks
            (chain_name, "index", hash, previous_hash, timestamp, nonce, events_count, metadata_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                chain_name,
                idx,
                block_data["hash"],
                block_data["previous_hash"],
                block_data["timestamp"],
                block_data.get("nonce", 0),
                len(events),
                dumps_json(metadata) if metadata else None,
            ),
        )

        block_hash = block_data["hash"]
        for event in events:
            cursor.execute(
                """
                INSERT INTO events
                (chain_name, block_hash, event_id, entity_id, event_type, timestamp, data, sender_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chain_name,
                    block_hash,
                    event.get("event_id"),
                    event.get("entity_id"),
                    event.get("event", "unknown"),
                    event.get("timestamp", 0.0),
                    dumps_json(event),
                    event.get("submitted_by") or event.get("sender_id"),
                ),
            )

        conn.commit()
        return True
    def get_block_by_index(
        self, index: int, chain_name: str | None = None,
    ) -> StoredBlock | None:
        """Retrieve a block by its integer index."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            return self._execute_get_block_by_index(cursor, index, chain_name)
    def get_blocks_from_index(
        self, start_index: int, chain_name: str | None = None,
    ) -> list[StoredBlock]:
        """Load headers and ordered events in one coherent SQL statement."""
        return list(self.iter_blocks_from_index(start_index, chain_name))
    def _open_block_range_cursor(self, conn: SQLConnection) -> SQLCursor:
        return conn.cursor()
    def iter_blocks_from_index(
        self, start_index: int, chain_name: str | None = None,
    ) -> Generator[StoredBlock, None, None]:
        p = self._block_range_placeholder
        where: str = f'b."index">={p}'
        params: tuple[int | str, ...] = (start_index,)
        if chain_name is not None:
            where += f' AND b.chain_name={p}'
            params += (chain_name,)
        with self._get_connection() as conn, closing(self._open_block_range_cursor(conn)) as cursor:
            cursor.execute(
                f'SELECT b.*, e.id AS event_row_id, e.entity_id AS event_entity_id, '
                f'e.event_type AS event_type, e.timestamp AS event_timestamp, e.data AS event_data '
                f'FROM blocks b LEFT JOIN events e ON e.chain_name=b.chain_name AND e.block_hash=b.hash '
                f'WHERE {where} '
                f'ORDER BY b.chain_name, b."index", e.id',
                params,
            )
            block: StoredBlock | None = None
            events: list[dict[str, object]] = []
            previous_key: tuple[str, int] | None = None
            for row in cursor:
                key = (cast(str, row["chain_name"]), cast(int, row["index"]))
                if block is None or key != previous_key:
                    if block is not None:
                        yield block
                    events = []
                    block = self._create_block_data(row, events)
                    previous_key = key
                if row["event_row_id"] is not None:
                    events.append(self._create_event_from_row({
                        "chain_name": row["chain_name"], "entity_id": row["event_entity_id"],
                        "event_type": row["event_type"], "timestamp": row["event_timestamp"],
                        "data": row["event_data"],
                    }))
            if block is not None:
                yield block
    def _execute_get_block_by_index(
        self, cursor: SQLCursor, index: int, chain_name: str | None,
    ) -> StoredBlock | None:
        """Default SQLite implementation."""
        if chain_name:
            cursor.execute(
                "SELECT * FROM blocks WHERE \"index\" = ? AND chain_name = ?",
                (index, chain_name),
            )
        else:
            cursor.execute("SELECT * FROM blocks WHERE \"index\" = ?", (index,))
        row = cursor.fetchone()
        if not row:
            return None
        events = self._execute_fetch_block_events(cursor, cast(str, row["hash"]))
        return self._create_block_data(row, events)
    def get_latest_block(
        self, chain_name: str | None = None,
    ) -> StoredBlock | None:
        """Retrieve the block with the highest index."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            return self._execute_get_latest_block(cursor, chain_name)
    def _execute_get_latest_block(
        self, cursor: SQLCursor, chain_name: str | None,
    ) -> StoredBlock | None:
        """Default SQLite implementation."""
        if chain_name:
            cursor.execute(
                "SELECT * FROM blocks WHERE chain_name = ? ORDER BY \"index\" DESC LIMIT 1",
                (chain_name,),
            )
        else:
            cursor.execute(
                "SELECT * FROM blocks ORDER BY \"index\" DESC LIMIT 1"
            )
        row = cursor.fetchone()
        if not row:
            return None
        events = self._execute_fetch_block_events(cursor, cast(str, row["hash"]))
        return self._create_block_data(row, events)
