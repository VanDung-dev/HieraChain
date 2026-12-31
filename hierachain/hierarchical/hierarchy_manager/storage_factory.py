from __future__ import annotations

from typing import TYPE_CHECKING, TypeAlias

from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter
from hierachain.config.settings import settings

if TYPE_CHECKING:
    from hierachain.adapters.database.postgres_adapter import PostgresAdapter
    from hierachain.adapters.database.redis_ledger import RedisLedgerAdapter

    StorageBackend: TypeAlias = SQLiteAdapter | PostgresAdapter | RedisLedgerAdapter


def create_storage_backend() -> StorageBackend | None:
    backend, database_location = settings.get_ledger_storage()

    if backend == "sqlite":
        return SQLiteAdapter(database_path=database_location)

    if backend == "postgres":
        postgres: PostgresAdapter | None = None
        try:
            from hierachain.adapters.database.postgres_adapter import PostgresAdapter

            postgres = PostgresAdapter(database_url=database_location)
            with postgres._get_connection() as connection:
                connection.cursor().execute("SELECT 1 FROM chains LIMIT 0")
            return postgres
        except Exception as exc:
            if postgres is not None:
                postgres.close()
            raise RuntimeError("Configured PostgreSQL storage is unavailable") from exc

    if backend == "redis":
        from hierachain.adapters.database.redis_ledger import RedisLedgerAdapter

        return RedisLedgerAdapter()

    if backend == "memory":
        return None
    raise ValueError(f"Unsupported HRC_STORAGE_BACKEND value: {backend!r}")
