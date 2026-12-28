"""
PostgreSQL Database Adapter for HieraChain Ledger.

Provides PostgreSQL persistence for blockchain data by extending SQLBase.
Supports psycopg v3 ConnectionPool / psycopg2 / SQLAlchemy connection pooling with dictionary row access.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from importlib import import_module
from typing import Protocol, TypeAlias, TypedDict, cast
from urllib.parse import urlsplit, urlunsplit

from hierachain.adapters.database.base.sql_adapter import SQLBase
from hierachain.adapters.database.contract import ChainStatistics
from hierachain.adapters.database.postgres_schema import init_database_schema
from hierachain.adapters.database.sql_types import SQLConnection, SQLCursor, SQLRow, StoredBlock, read_count
from hierachain.config.secure_logging import get_storage_logger
from hierachain.config.serialization import JSONValue, dumps_json, loads_json
from hierachain.core.blockchain import Blockchain

logger = get_storage_logger()

_JSONBValue: TypeAlias = JSONValue | bytes | bytearray


class _PostgresEventRow(TypedDict):
    chain_name: str
    entity_id: str | None
    event_type: str
    timestamp: float
    data: _JSONBValue


class _NamedCursorConnection(SQLConnection, Protocol):
    def cursor(self, name: str = "") -> SQLCursor:
        ...


class _ContextPool(Protocol):
    def connection(self) -> AbstractContextManager[SQLConnection]:
        ...


class _LegacyPool(Protocol):
    def getconn(self) -> SQLConnection:
        ...

    def putconn(self, conn: SQLConnection, /) -> None:
        ...


class _LegacyPoolFactory(Protocol):
    def __call__(self, *, minconn: int, maxconn: int, dsn: str, cursor_factory: object) -> _LegacyPool:
        ...


def _decode_jsonb(value: _JSONBValue, default: _JSONBValue = None) -> _JSONBValue:
    if value is None:
        return default
    if isinstance(value, (str, bytes, bytearray)):
        try:
            return loads_json(value)
        except json.JSONDecodeError:
            return value
    return value


def _query_count(cursor: SQLCursor, query: str, chain_name: str) -> int:
    cursor.execute(query, (chain_name,))
    return read_count(cursor, "count")


class PostgresAdapter(SQLBase):
    """
    PostgreSQL implementation of SQLBase adapter.
    Stores and retrieves blockchain data using high-performance connection pooling
    and native PostgreSQL dialects.
    """
    _block_range_placeholder = "%s"
    _ledger_placeholder = "%s"
    _ledger_registry_lock_suffix = " FOR SHARE"
    _ledger_begin = ""

    def _open_block_range_cursor(self, conn: SQLConnection) -> SQLCursor:
        return cast(_NamedCursorConnection, conn).cursor(name="hrc_block_range")

    def __init__(
        self,
        database_url: str = "postgresql://localhost:5432/hierachain",
        pool_min: int = 1,
        pool_max: int = 10,
    ) -> None:
        self.database_url: str = database_url
        self.pool_min: int = pool_min
        self.pool_max: int = pool_max
        self._pool: _ContextPool | _LegacyPool | None = None
        self._init_pool()
        self._init_schema()

    @staticmethod
    def _execute_get_proof_history(
        cursor: SQLCursor, sub_chain_name: str,
    ) -> list[dict[str, object]]:
        cursor.execute(
            """
            SELECT main_chain_name, sub_chain_name, proof_hash, block_index, metadata, submitted_at
            FROM proofs WHERE sub_chain_name = %s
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
                "metadata": _decode_jsonb(row["metadata"], {}),
                "submitted_at": row['submitted_at'],
            })
        return proofs

    def _init_pool(self) -> None:
        """Initialize connection pool depending on available drivers."""
        try:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool

            pool = ConnectionPool(
                conninfo=self.database_url,
                min_size=self.pool_min,
                max_size=self.pool_max,
                kwargs={"row_factory": dict_row, "connect_timeout": 3},
                open=True,
            )
            self._pool = cast(_ContextPool, pool)
            logger.info("Initialized psycopg3 connection pool for PostgreSQL")
        except ImportError:
            try:
                RealDictCursor = import_module("psycopg2.extras").RealDictCursor
                ThreadedConnectionPool: _LegacyPoolFactory = import_module("psycopg2.pool").ThreadedConnectionPool

                self._pool = ThreadedConnectionPool(
                    minconn=self.pool_min,
                    maxconn=self.pool_max,
                    dsn=self.database_url,
                    cursor_factory=RealDictCursor,
                )
                logger.info("Initialized psycopg2 connection pool for PostgreSQL")
            except ImportError:
                logger.warning(
                    "Neither psycopg (v3) nor psycopg2 installed. Connection will require driver installation."
                )

    @contextmanager
    def _get_connection(self) -> Iterator[SQLConnection]:
        """Get a PostgreSQL connection with dict-like row access from the pool."""
        if self._pool is not None:
            # Handle psycopg v3 ConnectionPool
            if hasattr(self._pool, "connection"):
                with cast(_ContextPool, self._pool).connection() as conn:
                    yield conn
            # Handle psycopg2 ThreadedConnectionPool
            elif hasattr(self._pool, "getconn"):
                legacy_pool = cast(_LegacyPool, self._pool)
                conn = legacy_pool.getconn()
                try:
                    yield conn
                except Exception:
                    conn.rollback()
                    raise
                finally:
                    legacy_pool.putconn(conn)
        else:
            raise RuntimeError(
                "No PostgreSQL driver or pool available. Please install 'psycopg[binary]'."
            )

    def _init_schema(self) -> None:
        """Create PostgreSQL tables and composite indexes."""
        try:
            with self._get_connection() as conn:
                init_database_schema(conn.cursor())
                conn.commit()
        # Optional PostgreSQL drivers expose different backend exception types.
        except Exception as e:  # noqa: BLE001
            logger.warning("PostgreSQL schema initialization deferred or failed: %s", e)

    def _execute_store_chain(self, conn: SQLConnection, chain: Blockchain) -> bool:
        """PostgreSQL dialect store chain with UPSERT."""
        cursor = conn.cursor()
        chain_type = self._determine_chain_type(chain)
        domain_type = getattr(chain, 'domain_type', None)
        cursor.execute(
            """
            INSERT INTO chains (name, chain_type, domain_type, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (name) DO UPDATE
            SET chain_type = EXCLUDED.chain_type,
                domain_type = EXCLUDED.domain_type,
                updated_at = EXCLUDED.updated_at
            """,
            (chain.name, chain_type, domain_type, time.time(), time.time()),
        )
        conn.commit()
        return True

    @staticmethod
    def _execute_fetch_chain_info(cursor: SQLCursor, chain_name: str) -> SQLRow | None:
        cursor.execute("SELECT * FROM chains WHERE name = %s", (chain_name,))
        return cursor.fetchone()

    @staticmethod
    def _execute_fetch_block_rows(cursor: SQLCursor, chain_name: str) -> Sequence[SQLRow]:
        cursor.execute(
            "SELECT * FROM blocks WHERE chain_name = %s ORDER BY \"index\" ASC",
            (chain_name,)
        )
        return cursor.fetchall()

    def _execute_fetch_block_events(self, cursor: SQLCursor, block_hash: str) -> list[dict[str, object]]:
        cursor.execute(
            "SELECT * FROM events WHERE block_hash = %s ORDER BY id ASC",
            (block_hash,)
        )
        return [self._create_event_from_row(row) for row in cursor.fetchall()]

    def _execute_query_events_filter(
        self,
        cursor: SQLCursor,
        filter_column: str,
        filter_value: str,
        chain_name: str | None,
    ) -> list[dict[str, object]]:
        if filter_column not in self._FILTER_COLUMNS:
            return []
        query: str = (
            "SELECT chain_name, entity_id, event_type, timestamp, data "
            f"FROM events WHERE {self._FILTER_COLUMNS[filter_column]} = %s"
        )
        params: list[str] = [filter_value]
        if chain_name:
            query += " AND chain_name = %s"
            params.append(chain_name)
        query += " ORDER BY timestamp"

        cursor.execute(query, tuple(params))
        return [self._create_event_from_row(row) for row in cursor.fetchall()]

    @staticmethod
    def _execute_store_proof(
        conn: SQLConnection,
        main_chain_name: str,
        sub_chain_name: str,
        proof_hash: str,
        block_index: int,
        metadata: Mapping[str, object] | None,
        submitted_at: float | None = None,
        created_at: float | None = None,
    ) -> bool:
        cursor = conn.cursor()
        meta_json = dumps_json(metadata) if metadata else None
        submitted_at = time.time() if submitted_at is None else submitted_at
        created_at = time.time() if created_at is None else created_at
        cursor.execute(
            """
            INSERT INTO proofs
            (main_chain_name, sub_chain_name, proof_hash, block_index, metadata, submitted_at, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                main_chain_name,
                sub_chain_name,
                proof_hash,
                block_index,
                meta_json,
                submitted_at,
                created_at,
            ),
        )
        conn.commit()
        return True

    @staticmethod
    def _execute_chain_statistics(
        cursor: SQLCursor, chain_name: str,
    ) -> ChainStatistics:
        return {
            "chain_name": chain_name,
            "total_blocks": _query_count(
                cursor, "SELECT COUNT(*) as count FROM blocks WHERE chain_name = %s", chain_name,
            ),
            "total_events": _query_count(
                cursor, "SELECT COUNT(*) as count FROM events WHERE chain_name = %s", chain_name,
            ),
            "unique_entities": _query_count(
                cursor, "SELECT COUNT(DISTINCT entity_id) as count FROM events WHERE chain_name = %s", chain_name,
            ),
            "submitted_proofs": _query_count(
                cursor, "SELECT COUNT(*) as count FROM proofs WHERE sub_chain_name = %s", chain_name,
            ),
        }

    def _execute_save_block(self, conn: SQLConnection, block_data: Mapping[str, object]) -> bool:
        cursor = conn.cursor()
        chain_name = cast(str | None, block_data.get("chain_name"))
        if not chain_name:
            raise ValueError("chain_name is required when saving a PostgreSQL block")

        # Keep block inserts self-contained, matching SQLiteAdapter and the FK.
        events = cast(Sequence[Mapping[str, object]], block_data.get("events", []))
        cursor.execute(
            """
            INSERT INTO chains (name, chain_type, created_at, updated_at)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (name) DO NOTHING
            """,
            (chain_name, "sub", time.time(), time.time()),
        )
        cursor.execute("SELECT name FROM chains WHERE name = %s FOR UPDATE", (chain_name,))
        metadata = self._block_metadata(block_data)
        decision = self._block_append_decision(cursor, chain_name, block_data, metadata)
        if decision is not None:
            conn.commit()
            return decision
        meta_json = dumps_json(metadata) if metadata else None
        cursor.execute(
            """
            INSERT INTO blocks
            (chain_name, "index", hash, previous_hash, timestamp, nonce, events_count, metadata_json, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                chain_name,
                block_data["index"],
                block_data["hash"],
                block_data["previous_hash"],
                block_data["timestamp"],
                block_data.get("nonce", 0),
                block_data.get("events_count", len(events)),
                meta_json,
                time.time(),
            ),
        )

        event_rows = []
        for event in events:
            event_rows.append(
                (
                    chain_name,
                    block_data["hash"],
                    event.get("event_id") or event.get("id"),
                    event.get("entity_id"),
                    event.get("event") or event.get("event_type", "unknown"),
                    event.get("timestamp", time.time()),
                    dumps_json(event),
                    event.get("submitted_by") or event.get("sender_id"),
                    time.time(),
                )
            )

        if event_rows:
            cursor.executemany(
                """
                INSERT INTO events
                (chain_name, block_hash, event_id, entity_id, event_type, timestamp, data, sender_id, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                event_rows,
            )
        conn.commit()
        return True

    def _execute_get_block_by_index(
        self, cursor: SQLCursor, index: int, chain_name: str | None,
    ) -> StoredBlock | None:
        cursor.execute(
            "SELECT * FROM blocks WHERE \"index\" = %s AND chain_name = %s",
            (index, chain_name),
        )
        row = cursor.fetchone()
        if not row:
            return None
        events = self._execute_fetch_block_events(cursor, cast(str, row["hash"]))
        return self._create_block_data(row, events)

    def _execute_get_latest_block(
        self, cursor: SQLCursor, chain_name: str | None,
    ) -> StoredBlock | None:
        if chain_name:
            cursor.execute(
                "SELECT * FROM blocks WHERE chain_name = %s ORDER BY \"index\" DESC LIMIT 1",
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

    @staticmethod
    def _execute_get_event_by_id(
        cursor: SQLCursor, event_id: str, *, chain_name: str | None = None,
    ) -> dict[str, object] | None:
        row = cast(_PostgresEventRow | None, SQLBase._fetch_event_row(cursor, event_id, chain_name, "%s"))
        if not row:
            return None
        return {
            "chain_name": row["chain_name"],
            "entity_id": row["entity_id"],
            "event": row["event_type"],
            "timestamp": row["timestamp"],
            "data": _decode_jsonb(row["data"], {}),
        }

    @staticmethod
    def _execute_update_state(conn: SQLConnection, key: str, value: object, last_block_hash: str | None) -> bool:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO chain_state (key, value, last_block_hash, updated_at)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (key) DO UPDATE
            SET value = EXCLUDED.value,
                last_block_hash = EXCLUDED.last_block_hash,
                updated_at = EXCLUDED.updated_at
            """,
            (
                key,
                dumps_json(value) if not isinstance(value, (str, bytes)) else value,
                last_block_hash,
                time.time(),
            ),
        )
        conn.commit()
        return True

    @staticmethod
    def _execute_save_consensus_state(
        conn: SQLConnection, key: str, encoded: str,
    ) -> None:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO chain_state (key, value, last_block_hash, updated_at)
            VALUES (%s, %s::jsonb, '', %s)
            ON CONFLICT (key) DO UPDATE SET
                value = EXCLUDED.value,
                updated_at = EXCLUDED.updated_at
            """,
            (key, encoded, time.time()),
        )

    @staticmethod
    def _execute_load_consensus_state(cursor: SQLCursor, key: str) -> None:
        query = "SELECT value FROM chain_state WHERE key = %s"
        cursor.execute(query, (key,))

    @staticmethod
    def _execute_load_hierarchy_registry(cursor: SQLCursor) -> None:
        cursor.execute("SELECT value FROM chain_state WHERE key = %s", ("hierarchy_registry",))

    @staticmethod
    def _execute_save_hierarchy_registry(
        conn: SQLConnection, encoded: str, expected_revision: str | None,
    ) -> bool:
        cursor = conn.cursor()
        if expected_revision is None:
            cursor.execute(
                """
                INSERT INTO chain_state (key, value, last_block_hash, updated_at)
                VALUES ('hierarchy_registry', %s::jsonb, '', %s)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                WHERE chain_state.value->>'_revision' IS NULL
                """,
                (encoded, time.time()),
            )
        else:
            cursor.execute(
                "UPDATE chain_state SET value=%s::jsonb, updated_at=%s "
                "WHERE key='hierarchy_registry' AND value->>'_revision' = %s",
                (encoded, time.time(), expected_revision),
            )
        saved = cursor.rowcount == 1
        return saved

    @staticmethod
    def _execute_delete_chain(conn: SQLConnection, chain_name: str) -> bool:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM chains WHERE name = %s", (chain_name,))
        conn.commit()
        return True

    def close(self) -> None:
        """Close connection pool on shutdown."""
        if self._pool is not None:
            close: object = getattr(self._pool, "close", None)
            if callable(close):
                close()
            self._pool = None

    def __str__(self) -> str:
        return f"PostgresAdapter(database_url={_mask_database_url(self.database_url)})"

    def __repr__(self) -> str:
        return f"PostgresAdapter(database_url={_mask_database_url(self.database_url)})"


def _mask_database_url(database_url: str) -> str:
    try:
        parts = urlsplit(database_url)
    except ValueError:
        return "<invalid database url>"
    if not parts.password:
        return database_url
    userinfo, separator, host = parts.netloc.partition("@")
    if not separator:
        return database_url
    username = userinfo.split(":", 1)[0]
    netloc = f"{username}:***@{host}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
