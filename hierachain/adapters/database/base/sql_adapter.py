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
from abc import ABC, abstractmethod
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, closing
from typing import Protocol, TypeVar, cast

from hierachain.adapters.database.channel_ledger_sql import ChannelLedgerSQLStorage
from hierachain.adapters.database.contract import ChainStatistics
from hierachain.adapters.database.sql_types import (
    SQLConnection,
    SQLCursor,
    SQLRow,
    StoredBlock,
    StoredChain,
    read_count,
)
from hierachain.config.settings import settings
from hierachain.core.blockchain import Blockchain
from hierachain.security.secure_logging import get_storage_logger
from hierachain.serialization import dumps_json, loads_json

_Result = TypeVar("_Result")
_Row_co = TypeVar("_Row_co", covariant=True)
_Row = TypeVar("_Row")


class SQLReadCursor(Protocol[_Row_co]):
    def execute(self, query: str, params: tuple[str, ...], /) -> object: ...

    def fetchone(self) -> _Row_co | None: ...


class SQLBase(ChannelLedgerSQLStorage, ABC):
    """
    Abstract base class for SQL database adapters.

    Default implementations use SQLite-compatible SQL dialect (?, :name placeholders).
    Subclasses override specific _execute_* methods for DB-specific SQL.
    """

    logger = get_storage_logger()

    @abstractmethod
    def _get_connection(self) -> AbstractContextManager[SQLConnection]:
        """Context manager yielding a database connection."""
        ...

    @abstractmethod
    def _init_schema(self) -> None:
        """Create database tables and indexes."""
        ...

    def _execute_with_error_handling(
        self, operation: str, func: Callable[[], _Result], **context: object,
    ) -> _Result | None:
        """Execute a database operation with standardized error handling."""
        try:
            return func()
        except Exception as e:
            self.logger.error("Database operation failed", operation=operation, **context)
            if settings.LOG_SQL_DETAIL:
                self.logger.debug(
                    "Database operation error detail", error_type=type(e).__name__
                )
            return None

    @staticmethod
    def _determine_chain_type(chain: Blockchain) -> str:
        """Determine if chain is main, domain or plain sub chain."""
        chain_kind = getattr(chain, "chain_kind", None)
        return chain_kind if chain_kind in {"main", "sub", "domain"} else "sub"

    @staticmethod
    def _create_block_data(block_row: SQLRow, events: list[dict[str, object]]) -> StoredBlock:
        """Create block data dictionary from database row and events."""
        metadata: object = {}
        try:
            raw = block_row['metadata_json']
            if raw:
                metadata = loads_json(raw) if isinstance(raw, (str, bytes)) else raw
        except (KeyError, IndexError, TypeError):
            pass
        merkle_root = metadata.get("merkle_root", "") if isinstance(metadata, dict) else ""
        return {
            "index": cast(int, block_row['index']),
            "events": events,
            "timestamp": cast(float, block_row['timestamp']),
            "previous_hash": cast(str, block_row['previous_hash']),
            "nonce": cast(int, block_row['nonce']),
            "hash": cast(str, block_row['hash']),
            "merkle_root": cast(str | None, merkle_root),
            "creator_id": cast(str | None, metadata.get("creator_id")) if isinstance(metadata, dict) else None,
            "signature": cast(str | None, metadata.get("signature")) if isinstance(metadata, dict) else None,
        }

    @staticmethod
    def _create_event_from_row(row: SQLRow) -> dict[str, object]:
        """Create event dictionary from a database row."""
        raw_data = row["data"]
        data: object
        if raw_data is None or raw_data == "" or raw_data == b"":
            data = {}
        elif isinstance(raw_data, (str, bytes, bytearray)):
            data = loads_json(raw_data)
        else:
            data = raw_data
        if (
            isinstance(data, dict)
            and data.get("entity_id") == row["entity_id"]
            and data.get("event", data.get("event_type")) == row["event_type"]
            and data.get("timestamp") == row["timestamp"]
        ):
            return cast(dict[str, object], data)
        return {
            "chain_name": row["chain_name"],
            "entity_id": row["entity_id"],
            "event": row["event_type"],
            "timestamp": row["timestamp"],
            "data": data,
        }

    def store_chain(self, chain: Blockchain) -> bool:
        """Store a blockchain in the database."""
        def _op() -> bool:
            with self._get_connection() as conn:
                return self._execute_store_chain(conn, chain)
        result = self._execute_with_error_handling(
            "store_chain", _op, chain_name=chain.name
        )
        return result if result is not None else False

    def _execute_store_chain(self, conn: SQLConnection, chain: Blockchain) -> bool:
        """Default SQLite implementation. Override for DB-specific SQL dialect."""
        cursor = conn.cursor()
        chain_type = self._determine_chain_type(chain)
        domain_type = getattr(chain, 'domain_type', None)
        cursor.execute(
            """
            INSERT INTO chains
            (name, chain_type, domain_type, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                chain_type = excluded.chain_type,
                domain_type = excluded.domain_type,
                updated_at = excluded.updated_at
            """,
            (chain.name, chain_type, domain_type, time.time(), time.time()),
        )
        conn.commit()
        return True

    def load_chain(self, chain_name: str) -> StoredChain | None:
        """Load a blockchain from the database."""
        try:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                chain_row = self._execute_fetch_chain_info(cursor, chain_name)
                if not chain_row:
                    return None
                blocks = self._execute_fetch_blocks_with_events(cursor, chain_name)
                return {
                    "name": cast(str, chain_row['name']),
                    "chain_type": cast(str, chain_row['chain_type']),
                    "domain_type": cast(str | None, chain_row['domain_type']),
                    "chain": blocks,
                    "pending_events": [],
                }
        except Exception as e:
            self.logger.error(
                "Database operation failed",
                operation="load_chain",
                chain_name=chain_name,
            )
            if settings.LOG_SQL_DETAIL:
                self.logger.debug("Load chain error detail", error_type=type(e).__name__)
            return None

    def list_chains(self) -> list[dict[str, object]]:
        """List sub-chains, propagating database failures to the caller."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT name, chain_type, domain_type FROM chains "
                "WHERE chain_type IN ('sub', 'domain') ORDER BY name"
            )
            return [
                {
                    "name": row["name"],
                    "chain_type": row["chain_type"],
                    "domain_type": row["domain_type"],
                }
                for row in cursor.fetchall()
            ]

    def list_block_chain_names(self) -> list[str]:
        """List chains with stored blocks, propagating database failures."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT DISTINCT chain_name FROM blocks ORDER BY chain_name")
            return [cast(str, row["chain_name"]) for row in cursor.fetchall()]

    @staticmethod
    def _execute_fetch_chain_info(cursor: SQLCursor, chain_name: str) -> SQLRow | None:
        """Default SQLite implementation."""
        cursor.execute("SELECT * FROM chains WHERE name = ?", (chain_name,))
        return cursor.fetchone()

    def _execute_fetch_blocks_with_events(
        self, cursor: SQLCursor, chain_name: str,
    ) -> list[StoredBlock]:
        """Default SQLite implementation."""
        block_rows = self._execute_fetch_block_rows(cursor, chain_name)
        blocks = []
        for block_row in block_rows:
            events = self._execute_fetch_block_events(cursor, cast(str, block_row['hash']))
            block_data = self._create_block_data(block_row, events)
            blocks.append(block_data)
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

    # --- Template: events filter ---

    _FILTER_COLUMNS = {
        "chain_name": "chain_name",
        "event_type": "event_type",
        "entity_id": "entity_id",
        "timestamp": "timestamp",
    }

    _QUERIES_WITH_CHAIN: dict[str, str] = {
        "chain_name": (
            "SELECT chain_name, entity_id, event_type, timestamp, data "
            "FROM events WHERE chain_name = :cn AND chain_name = :fv ORDER BY timestamp"
        ),
        "event_type": (
            "SELECT chain_name, entity_id, event_type, timestamp, data "
            "FROM events WHERE chain_name = :cn AND event_type = :fv ORDER BY timestamp"
        ),
        "entity_id": (
            "SELECT chain_name, entity_id, event_type, timestamp, data "
            "FROM events WHERE chain_name = :cn AND entity_id = :fv ORDER BY timestamp"
        ),
        "timestamp": (
            "SELECT chain_name, entity_id, event_type, timestamp, data "
            "FROM events WHERE chain_name = :cn AND timestamp = :fv ORDER BY timestamp"
        ),
    }

    _QUERIES_WITHOUT_CHAIN: dict[str, str] = {
        "chain_name": (
            "SELECT chain_name, entity_id, event_type, timestamp, data "
            "FROM events WHERE chain_name = :fv ORDER BY timestamp"
        ),
        "event_type": (
            "SELECT chain_name, entity_id, event_type, timestamp, data "
            "FROM events WHERE event_type = :fv ORDER BY timestamp"
        ),
        "entity_id": (
            "SELECT chain_name, entity_id, event_type, timestamp, data "
            "FROM events WHERE entity_id = :fv ORDER BY timestamp"
        ),
        "timestamp": (
            "SELECT chain_name, entity_id, event_type, timestamp, data "
            "FROM events WHERE timestamp = :fv ORDER BY timestamp"
        ),
    }

    def _get_events_by_filter(
        self, filter_field: str, filter_value: str,
        chain_name: str | None, operation_name: str,
    ) -> list[dict[str, object]]:
        """Get events by filtering on a specific field."""
        try:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                if filter_field not in self._FILTER_COLUMNS:
                    self.logger.warning("Invalid filter field", filter_field=filter_field)
                    return []
                return self._execute_query_events_filter(
                    cursor, self._FILTER_COLUMNS[filter_field],
                    filter_value, chain_name,
                )
        except Exception as e:
            self.logger.error(
                "Database operation failed",
                operation=operation_name,
                **{filter_field: filter_value},
            )
            if settings.LOG_SQL_DETAIL:
                self.logger.debug(
                    "Get events by filter error detail", error_type=type(e).__name__
                )
            raise RuntimeError(f"{operation_name} failed") from e

    def _execute_query_events_filter(
        self, cursor: SQLCursor, filter_column: str,
        filter_value: str, chain_name: str | None,
    ) -> list[dict[str, object]]:
        """Default SQLite implementation with parameterized queries."""
        if chain_name:
            query: str | None = self._QUERIES_WITH_CHAIN.get(filter_column)
            if not query:
                return []
            cursor.execute(query, {"cn": chain_name, "fv": filter_value})
        else:
            query = self._QUERIES_WITHOUT_CHAIN.get(filter_column)
            if not query:
                return []
            cursor.execute(query, {"fv": filter_value})
        return [self._create_event_from_row(row) for row in cursor.fetchall()]

    def store_proof(
        self,
        main_chain_name: str,
        sub_chain_name: str,
        proof_hash: str,
        block_index: int,
        metadata: Mapping[str, object],
    ) -> bool:
        """Store a proof submission from Sub-Chain to Main Chain."""
        def _op() -> bool:
            with self._get_connection() as conn:
                return self._execute_store_proof(
                    conn, main_chain_name, sub_chain_name,
                    proof_hash, block_index, metadata,
                )
        result = self._execute_with_error_handling("store_proof", _op)
        return result if result is not None else False

    @staticmethod
    def _execute_store_proof(
            conn: SQLConnection,
        main_chain_name: str, sub_chain_name: str,
        proof_hash: str, block_index: int,
        metadata: Mapping[str, object],
    ) -> bool:
        """Default SQLite implementation."""
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO proofs
            (main_chain_name, sub_chain_name, proof_hash, block_index, metadata, submitted_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                main_chain_name,
                sub_chain_name,
                proof_hash,
                block_index,
                dumps_json(metadata),
                time.time(),
                time.time(),
            ),
        )
        conn.commit()
        return True

    def get_entity_events(
        self, entity_id: str, chain_name: str | None = None,
    ) -> list[dict[str, object]]:
        """Get all events for a specific entity."""
        return self._get_events_by_filter(
            "entity_id", entity_id, chain_name, "get_entity_events",
        )

    def get_events_by_type(
        self, event_type: str, chain_name: str | None = None,
    ) -> list[dict[str, object]]:
        """Get all events of a specific type."""
        return self._get_events_by_filter(
            "event_type", event_type, chain_name, "get_events_by_type",
        )

    def get_chain_statistics(self, chain_name: str) -> ChainStatistics:
        """Get statistics for a specific chain."""
        try:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                return self._execute_chain_statistics(cursor, chain_name)
        except Exception as e:
            self.logger.error(
                "Database operation failed",
                operation="get_chain_statistics",
                chain_name=chain_name,
            )
            if settings.LOG_SQL_DETAIL:
                self.logger.debug(
                    "Get chain statistics error detail", error_type=type(e).__name__
                )
            return {}

    @staticmethod
    def _execute_chain_statistics(cursor: SQLCursor, chain_name: str) -> ChainStatistics:
        """Default SQLite implementation."""
        cursor.execute("SELECT * FROM chains WHERE name = ?", (chain_name,))
        chain_row = cursor.fetchone()
        if not chain_row:
            return {}

        cursor.execute(
            "SELECT COUNT(*) as block_count FROM blocks WHERE chain_name = ?",
            (chain_name,),
        )
        block_count = read_count(cursor, 'block_count')

        cursor.execute(
            "SELECT COUNT(*) as event_count FROM events WHERE chain_name = ?",
            (chain_name,),
        )
        event_count = read_count(cursor, 'event_count')

        cursor.execute(
            """
            SELECT COUNT(DISTINCT entity_id) as entity_count
            FROM events WHERE chain_name = ? AND entity_id IS NOT NULL
            """,
            (chain_name,),
        )
        entity_count = read_count(cursor, 'entity_count')

        cursor.execute(
            """
            SELECT event_type, COUNT(*) as count
            FROM events WHERE chain_name = ?
            GROUP BY event_type ORDER BY count DESC
            """,
            (chain_name,),
        )
        event_types = {
            cast(str, row['event_type']): cast(int, row['count']) for row in cursor.fetchall()
        }

        return {
            "chain_name": chain_name,
            "chain_type": cast(str, chain_row['chain_type']),
            "domain_type": cast(str | None, chain_row['domain_type']),
            "total_blocks": block_count,
            "total_events": event_count,
            "unique_entities": entity_count,
            "event_types": event_types,
            "created_at": cast(float, chain_row['created_at']),
            "updated_at": cast(float, chain_row['updated_at']),
        }

    def get_proof_history(self, sub_chain_name: str) -> list[dict[str, object]]:
        """Get proof submission history for a Sub-Chain."""
        try:
            with self._get_connection() as conn:
                cursor = conn.cursor()
                return self._execute_get_proof_history(cursor, sub_chain_name)
        except Exception as e:
            self.logger.error(
                "Database operation failed",
                operation="get_proof_history",
                sub_chain_name=sub_chain_name,
            )
            if settings.LOG_SQL_DETAIL:
                self.logger.debug(
                    "Get proof history error detail", error_type=type(e).__name__
                )
            return []

    @staticmethod
    def _execute_get_proof_history(
            cursor: SQLCursor, sub_chain_name: str,
    ) -> list[dict[str, object]]:
        """Default SQLite implementation."""
        cursor.execute(
            """
            SELECT main_chain_name, sub_chain_name, proof_hash, block_index, metadata, submitted_at
            FROM proofs WHERE sub_chain_name = ?
            ORDER BY submitted_at DESC
            """,
            (sub_chain_name,),
        )
        proofs = []
        for row in cursor.fetchall():
            proofs.append({
                "main_chain_name": row['main_chain_name'],
                "sub_chain_name": row['sub_chain_name'],
                "proof_hash": row['proof_hash'],
                "block_index": row['block_index'],
                "metadata": loads_json(cast(str, row['metadata'] or '{}')),
                "submitted_at": row['submitted_at'],
            })
        return proofs

    def cleanup_old_data(self, days_to_keep: int = 30) -> bool:
        """Refuse age-based pruning of ledger history."""
        self.logger.warning(
            "SQL ledger history cannot be pruned by age",
            days_to_keep=days_to_keep,
        )
        return False

    def __str__(self) -> str:
        return f"{self.__class__.__name__}()"

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}()"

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
            and dumps_json(existing["events"], sort_keys=True) == dumps_json(block_data.get("events", []), sort_keys=True)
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

    _block_range_placeholder = "?"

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

    def get_event_by_id(self, event_id: str, *, chain_name: str | None = None) -> dict[str, object] | None:
        """Retrieve an event by its unique ID."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            return self._execute_get_event_by_id(cursor, event_id, chain_name=chain_name)

    @staticmethod
    def _fetch_event_row(
        cursor: SQLReadCursor[_Row], event_id: str, chain_name: str | None, placeholder: str,
    ) -> _Row | None:
        where: str = f"event_id = {placeholder}"
        params: tuple[str, ...] = (event_id,)
        if chain_name is not None:
            where += f" AND chain_name = {placeholder}"
            params += (chain_name,)
        cursor.execute(f"SELECT * FROM events WHERE {where} ORDER BY id LIMIT 1", params)
        return cursor.fetchone()

    @staticmethod
    def _execute_get_event_by_id(
        cursor: SQLCursor, event_id: str, *, chain_name: str | None = None,
    ) -> dict[str, object] | None:
        """Default SQLite implementation."""
        row = SQLBase._fetch_event_row(cursor, event_id, chain_name, "?")
        if not row:
            return None
        return {
            "event_id": row["event_id"],
            "chain_name": row["chain_name"],
            "status": "ordered",
            "block_hash": row["block_hash"],
            "timestamp": row["timestamp"],
            "data": loads_json(cast(str, row["data"])) if row["data"] else {},
        }

    def update_state(self, key: str, value: object, last_block_hash: str) -> None:
        """Upsert a key-value pair in the chain_state table."""
        def _op() -> None:
            with self._get_connection() as conn:
                self._execute_update_state(conn, key, value, last_block_hash)
        self._execute_with_error_handling(
            "update_state", _op, key=key
        )

    def save_hierarchy_registry(
        self, state: Mapping[str, object], *, expected_revision: str | None = None,
        channel_ledgers: Mapping[str, object] | None = None,
    ) -> bool:
        """Atomically reject a registry snapshot based on an obsolete revision."""
        try:
            if not isinstance(state.get("_revision"), str) or state["_revision"] == expected_revision:
                raise ValueError("Registry writes require a new revision")
            encoded = dumps_json(state)
            with self._get_connection() as conn:
                if not self._execute_save_hierarchy_registry(conn, encoded, expected_revision):
                    conn.rollback()
                    return False
                self._initialize_channel_ledgers(conn, channel_ledgers or {})
                conn.commit()
                return True
        except Exception as exc:
            self.logger.error("Could not persist hierarchy registry", error_type=type(exc).__name__)
            return False

    @staticmethod
    def _execute_save_hierarchy_registry(
        conn: SQLConnection, encoded: str, expected_revision: str | None,
    ) -> bool:
        cursor = conn.cursor()
        if expected_revision is None:
            cursor.execute(
                """
                INSERT INTO chain_state (key, value, last_block_hash, updated_at)
                VALUES ('hierarchy_registry', ?, '', ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                WHERE json_extract(chain_state.value, '$._revision') IS NULL
                """,
                (encoded, time.time()),
            )
        else:
            cursor.execute(
                "UPDATE chain_state SET value=?, updated_at=? "
                "WHERE key='hierarchy_registry' AND json_extract(value, '$._revision') = ?",
                (encoded, time.time(), expected_revision),
            )
        saved = cursor.rowcount == 1
        return saved

    def load_hierarchy_registry(self) -> dict[str, object] | None:
        """Return the saved registry, or raise if storage cannot be read."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            self._execute_load_hierarchy_registry(cursor)
            row = cursor.fetchone()
        if row is None:
            return None
        value = row["value"]
        state = loads_json(value) if isinstance(value, (str, bytes, bytearray)) else value
        if not isinstance(state, dict):
            raise ValueError("Invalid hierarchy registry snapshot")
        return state

    @staticmethod
    def _execute_load_hierarchy_registry(cursor: SQLCursor) -> None:
        cursor.execute("SELECT value FROM chain_state WHERE key = ?", ("hierarchy_registry",))

    @staticmethod
    def _execute_update_state(
        conn: SQLConnection, key: str, value: object, last_block_hash: str,
    ) -> bool | None:
        """Default SQLite implementation."""
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO chain_state (key, value, last_block_hash, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value=excluded.value,
                last_block_hash=excluded.last_block_hash,
                updated_at=excluded.updated_at
            """,
            (
                key,
                dumps_json(value) if not isinstance(value, (str, bytes)) else value,
                last_block_hash,
                time.time(),
            ),
        )
        conn.commit()

    def delete_chain(self, chain_name: str) -> bool:
        """Delete all data for a given chain (used for testing/cleanup)."""
        def _op() -> bool:
            with self._get_connection() as conn:
                return self._execute_delete_chain(conn, chain_name)
        result = self._execute_with_error_handling(
            "delete_chain", _op, chain_name=chain_name
        )
        return result if result is not None else False

    @staticmethod
    def _execute_delete_chain(conn: SQLConnection, chain_name: str) -> bool:
        """Default SQLite implementation, including proof references."""
        cursor = conn.cursor()
        cursor.execute(
            "DELETE FROM proofs WHERE main_chain_name = ? OR sub_chain_name = ?",
            (chain_name, chain_name),
        )
        cursor.execute("DELETE FROM events WHERE chain_name = ?", (chain_name,))
        cursor.execute("DELETE FROM blocks WHERE chain_name = ?", (chain_name,))
        cursor.execute("DELETE FROM chains WHERE name = ?", (chain_name,))
        conn.commit()
        return True

    # --- close ---

    def close(self) -> None:
        """Release any held resources. Default no-op for per-request connections."""
