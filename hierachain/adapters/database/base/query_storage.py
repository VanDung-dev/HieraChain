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

from typing import Protocol, TypeVar, cast

from hierachain.adapters.database.base.core import _SQLBaseCore
from hierachain.adapters.database.contract import ChainStatistics
from hierachain.adapters.database.sql_types import (
    SQLCursor,
    read_count,
)
from hierachain.config.serialization import loads_json

_Result = TypeVar("_Result")
_Row_co = TypeVar("_Row_co", covariant=True)
_Row = TypeVar("_Row")


class SQLReadCursor(Protocol[_Row_co]):
    def execute(self, query: str, params: tuple[str, ...], /) -> object:
        ...

    def fetchone(self) -> _Row_co | None:
        ...



class SQLEventQueryStorage(_SQLBaseCore):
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
                error_detail=self._db_error_detail(e),
                **{filter_field: filter_value},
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
                error_detail=self._db_error_detail(e),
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
        row = SQLEventQueryStorage._fetch_event_row(cursor, event_id, chain_name, "?")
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
