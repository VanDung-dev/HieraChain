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
from typing import TypeVar, cast

from hierachain.adapters.database.base.core import _SQLBaseCore
from hierachain.adapters.database.sql_types import (
    SQLConnection,
    SQLCursor,
    SQLRow,
    StoredBlock,
    StoredChain,
    stored_block_from_row,
)
from hierachain.config.serialization import loads_json
from hierachain.core.blockchain import Blockchain

_Result = TypeVar("_Result")
_Row_co = TypeVar("_Row_co", covariant=True)
_Row = TypeVar("_Row")


class SQLChainStorage(_SQLBaseCore):
    @staticmethod
    def _determine_chain_type(chain: Blockchain) -> str:
        """Determine if chain is main, domain or plain sub chain."""
        chain_kind = getattr(chain, "chain_kind", None)
        return chain_kind if chain_kind in {"main", "sub", "domain"} else "sub"
    @staticmethod
    def _create_block_data(block_row: SQLRow, events: list[dict[str, object]]) -> StoredBlock:
        """Create block data dictionary from database row and events."""
        return stored_block_from_row(block_row, events)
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
                error_detail=self._db_error_detail(e),
            )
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
    def cleanup_old_data(self, days_to_keep: int = 30) -> bool:
        """Refuse age-based pruning of ledger history."""
        self.logger.warning(
            "SQL ledger history cannot be pruned by age",
            days_to_keep=days_to_keep,
        )
        return False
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
