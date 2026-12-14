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

import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from typing import TypeVar

from hierachain.adapters.database.sql_types import (
    SQLConnection,
    SQLCursor,
    SQLRow,
    StoredBlock,
)
from hierachain.security.secure_logging import get_storage_logger

_Result = TypeVar("_Result")
_Row_co = TypeVar("_Row_co", covariant=True)
_Row = TypeVar("_Row")


class _SQLBaseCore(ABC):
    logger = get_storage_logger()

    @abstractmethod
    def _get_connection(self) -> AbstractContextManager[SQLConnection]:
        """Context manager yielding a database connection."""
        ...
    @abstractmethod
    def _init_schema(self) -> None:
        """Create database tables and indexes."""
        ...
    @staticmethod
    def _create_block_data(block_row: SQLRow, events: list[dict[str, object]]) -> StoredBlock:
        raise NotImplementedError

    @staticmethod
    def _create_event_from_row(row: SQLRow) -> dict[str, object]:
        raise NotImplementedError

    def _execute_fetch_blocks_with_events(
        self, cursor: SQLCursor, chain_name: str,
    ) -> list[StoredBlock]:
        raise NotImplementedError

    def _initialize_channel_ledgers(
        self, conn: SQLConnection, snapshots: Mapping[str, object]
    ) -> None:
        raise NotImplementedError

    @staticmethod
    def _db_error_detail(error: Exception) -> str:
        """Sanitized one-line DB error: type, errno/code, bounded message."""
        code: object = getattr(error, "errno", None)
        if code is None:
            code = getattr(error, "sqlite_errorcode", "-")
        message = re.sub(r"\s+", " ", str(error)).strip()[:300]
        return f"{type(error).__name__} errno={code}: {message}"

    def _execute_with_error_handling(
        self, operation: str, func: Callable[[], _Result], **context: object,
    ) -> _Result | None:
        """Execute a database operation with standardized error handling."""
        try:
            return func()
        except Exception as e:
            self.logger.error(
                "Database operation failed",
                operation=operation,
                error_detail=self._db_error_detail(e),
                **context,
            )
            return None
