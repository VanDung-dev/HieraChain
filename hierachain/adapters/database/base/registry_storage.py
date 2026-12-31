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
from collections.abc import Mapping
from typing import TypeVar

from hierachain.adapters.database.base.core import _SQLBaseCore
from hierachain.adapters.database.sql_types import (
    SQLConnection,
    SQLCursor,
)
from hierachain.config.serialization import dumps_json, loads_json

_Result = TypeVar("_Result")
_Row_co = TypeVar("_Row_co", covariant=True)
_Row = TypeVar("_Row")


class SQLRegistryStorage(_SQLBaseCore):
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
    def _consensus_state_key(chain_name: str) -> str:
        if not isinstance(chain_name, str) or not chain_name:
            raise ValueError("Consensus state requires a non-empty chain name")
        return f"consensus_state:{chain_name}"

    def save_consensus_state(self, chain_name: str, state: Mapping[str, object]) -> bool:
        if not isinstance(state, Mapping):
            raise ValueError("Consensus state must be a mapping")
        key = self._consensus_state_key(chain_name)
        encoded = dumps_json(dict(state))

        def _op() -> bool:
            with self._get_connection() as conn:
                self._execute_save_consensus_state(conn, key, encoded)
                conn.commit()
                return True

        result = self._execute_with_error_handling(
            "save_consensus_state", _op, chain_name=chain_name
        )
        return result is True

    def load_consensus_state(self, chain_name: str) -> Mapping[str, object] | None:
        key = self._consensus_state_key(chain_name)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            self._execute_load_consensus_state(cursor, key)
            row = cursor.fetchone()
        if row is None:
            return None
        value = row["value"]
        state = loads_json(value) if isinstance(value, (str, bytes, bytearray)) else value
        if not isinstance(state, dict):
            raise ValueError("Invalid consensus state snapshot")
        return state

    @staticmethod
    def _execute_save_consensus_state(
        conn: SQLConnection, key: str, encoded: str,
    ) -> None:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO chain_state (key, value, last_block_hash, updated_at)
            VALUES (?, ?, '', ?)
            ON CONFLICT(key) DO UPDATE SET
                value=excluded.value,
                updated_at=excluded.updated_at
            """,
            (key, encoded, time.time()),
        )

    @staticmethod
    def _execute_load_consensus_state(cursor: SQLCursor, key: str) -> None:
        cursor.execute("SELECT value FROM chain_state WHERE key = ?", (key,))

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
