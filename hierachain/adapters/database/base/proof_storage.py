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
from typing import TypeVar, cast

from hierachain.adapters.database.base.core import _SQLBaseCore
from hierachain.adapters.database.sql_types import (
    SQLConnection,
    SQLCursor,
)
from hierachain.config.serialization import dumps_json, loads_json

_Result = TypeVar("_Result")
_Row_co = TypeVar("_Row_co", covariant=True)
_Row = TypeVar("_Row")


class SQLProofStorage(_SQLBaseCore):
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
                error_detail=self._db_error_detail(e),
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
