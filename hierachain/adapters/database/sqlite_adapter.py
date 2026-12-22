"""
SQLite Database Adapter for HieraChain Ledger.

Provides SQLite persistence for blockchain data by extending SQLBase.
Uses sqlite3 module for connection management and SQL execution.
"""

import os
import sqlite3
import threading
import uuid
from _thread import RLock
from collections.abc import Iterator
from contextlib import closing, contextmanager, nullcontext

from hierachain.adapters.database.base.sql_adapter import SQLBase
from hierachain.adapters.database.sqlite_schema import init_database_schema
from hierachain.config.secure_logging import get_storage_logger

logger = get_storage_logger()


class SQLiteAdapter(SQLBase):
    """
    SQLite implementation of SQLBase adapter.
    Stores and retrieves blockchain data with event-based model.
    """

    def __init__(self, database_path: str = "hierachain.db") -> None:
        self.database_path: str = database_path
        if ".." in self.database_path:
            raise ValueError(
                f"Security: Invalid database path '{self.database_path}'."
                f"Path traversal detected."
            )
        self._memory_uri: str | None = None
        self._keeper_connection: sqlite3.Connection | None = None
        self._connection_guard: RLock | nullcontext[None] = (
            threading.RLock() if database_path == ":memory:" else nullcontext()
        )
        if database_path == ":memory:":
            self._memory_uri = f"file:hierachain-{uuid.uuid4().hex}?mode=memory&cache=shared"
            self._keeper_connection = sqlite3.connect(self._memory_uri, uri=True, check_same_thread=False)
        try:
            self._init_schema()
            if self._memory_uri is None:
                for suffix in ("", "-wal", "-shm"):
                    candidate = self.database_path + suffix
                    try:
                        if os.path.exists(candidate):
                            os.chmod(candidate, 0o600)
                    except OSError:
                        pass
        except Exception:
            self.close()
            raise

    @contextmanager
    def _get_connection(self) -> Iterator[sqlite3.Connection]:
        """Get a SQLite connection with dict-like row access and optimized settings."""
        with self._connection_guard:
            if self._memory_uri is None:
                conn: sqlite3.Connection = sqlite3.connect(self.database_path)
            else:
                conn = sqlite3.connect(self._memory_uri, uri=True)
            conn.row_factory = sqlite3.Row
            try:
                # FULL sync is required before acknowledging durable blocks and proofs.
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA synchronous=FULL;")
                conn.execute("PRAGMA busy_timeout=5000;")
                conn.execute("PRAGMA cache_size=-64000;")  # 64MB cache size
                yield conn
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        """Create database tables and indexes."""
        with self._get_connection() as conn:
            init_database_schema(conn.cursor())
            conn.commit()

    def snapshot_memory(self) -> bytes | None:
        with self._connection_guard:
            keeper = self._keeper_connection
            return keeper.serialize() if keeper is not None else None

    def restore_memory(self, snapshot: bytes) -> None:
        with self._connection_guard:
            if self._keeper_connection is None:
                raise RuntimeError("In-memory SQLite storage is closed")
            with closing(sqlite3.connect(":memory:")) as source:
                source.deserialize(snapshot)
                source.backup(self._keeper_connection)

    def close(self) -> None:
        """Close the keeper connection that anchors a shared in-memory database."""
        with self._connection_guard:
            if self._keeper_connection is not None:
                self._keeper_connection.close()
                self._keeper_connection = None

    def __str__(self) -> str:
        return f"SQLiteAdapter(database_path={self.database_path})"
    
    def __repr__(self) -> str:
        return f"SQLiteAdapter(database_path={self.database_path})"
