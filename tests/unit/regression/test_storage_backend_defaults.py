"""Tests for the default storage backend and PostgreSQL fallback."""

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from hierachain.adapters.database.postgres_adapter import PostgresAdapter
from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter
from hierachain.config.settings import ProductionSettings, Settings, settings
from hierachain.config.storage import DEFAULT_POSTGRES_URL
from hierachain.consensus.ordering.storage import OrderingStorageHandler
from hierachain.hierarchical.hierarchy_manager.base import HierarchyManager


def test_blank_primary_database_url_uses_hrc_alias() -> None:
    database_url = "postgresql://example.invalid:5432/hierachain"
    env = {
        **os.environ,
        "HRC_ENV": "prod",
        "HRC_AUTH_ENABLED": "true",
        "HRC_STORAGE_BACKEND": "postgres",
        "DATABASE_URL": "  ",
        "HRC_DATABASE_URL": database_url,
    }
    code = (
        "from hierachain.config.settings import settings; "
        f"assert settings.DATABASE_URL == {database_url!r}; "
        "assert settings.STORAGE_BACKEND == 'postgres'"
    )

    result = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=False
    )

    assert result.returncode == 0, result.stderr


def test_development_storage_defaults_to_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HRC_STORAGE_BACKEND", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("HRC_DATABASE_URL", raising=False)

    assert Settings().STORAGE_BACKEND == "postgres"
    assert Settings().DEFAULT_STORAGE_BACKEND == "postgres"
    assert ProductionSettings().DEFAULT_STORAGE_BACKEND == "postgres"


def test_postgres_failure_does_not_fall_back_to_sqlite(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "postgres")
    monkeypatch.setenv("DATABASE_URL", DEFAULT_POSTGRES_URL)
    monkeypatch.setattr(settings, "DATABASE_URL", DEFAULT_POSTGRES_URL)
    monkeypatch.setattr(PostgresAdapter, "_init_pool", lambda self: None)

    with pytest.raises(RuntimeError, match="Configured PostgreSQL storage is unavailable"):
        HierarchyManager._create_storage()


def test_invalid_storage_backend_does_not_disable_persistence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "postgres_typo")

    with pytest.raises(ValueError, match="Unsupported HRC_STORAGE_BACKEND value"):
        HierarchyManager._create_storage()


def test_explicit_memory_backend_remains_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "memory")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("HRC_DATABASE_URL", raising=False)
    monkeypatch.setattr(settings, "DATABASE_URL", DEFAULT_POSTGRES_URL)

    with patch("hierachain.adapters.database.postgres_adapter.PostgresAdapter") as postgres:
        manager = HierarchyManager()
        try:
            assert manager.storage is None
            assert manager.create_sub_chain("orders", "generic")
            chain = manager.get_sub_chain("orders")
            assert chain is not None
            storage = chain.ordering_service.storage_handler.storage
            assert isinstance(storage, SQLiteAdapter)
            assert storage.database_path == ":memory:"
            chain.add_event({"entity_id": "order-1", "event": "created"})
            assert chain.flush_pending_and_finalize(timeout=3.0) is not None
            orderer = chain.ordering_service
            latest_block = orderer.get_latest_block()
            assert latest_block is not None
            block_hash = latest_block.hash
            orderer.shutdown()
            orderer.start()
            assert orderer.wait_for_active(timeout=3.0)
            restored_block = orderer.get_latest_block()
            assert restored_block is not None
            assert restored_block.hash == block_hash
            assert not list(tmp_path.rglob("*.db"))
            postgres.assert_not_called()
        finally:
            manager.close()


def test_redis_ledger_backend_selects_durable_adapter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "redis")
    with patch("hierachain.adapters.database.redis_ledger.RedisLedgerAdapter") as adapter:
        assert HierarchyManager._create_storage() is adapter.return_value
        adapter.assert_called_once_with()


def test_sqlite_without_database_url_is_used_by_hierarchy_and_orderer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "sqlite")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("HRC_DATABASE_URL", raising=False)
    monkeypatch.setattr(settings, "DATABASE_URL", DEFAULT_POSTGRES_URL)
    hierarchy = HierarchyManager()
    try:
        assert isinstance(hierarchy.storage, SQLiteAdapter)
        assert hierarchy.create_sub_chain("orders", "generic")
        restored_chain = hierarchy.get_sub_chain("orders")
        assert restored_chain is not None
        orderer = restored_chain.ordering_service
        assert isinstance(orderer.storage_handler.storage, SQLiteAdapter)
        assert (tmp_path / "hierachain.db").is_file()
        assert (tmp_path / "data" / "orders" / "hierachain.db").is_file()
    finally:
        hierarchy.close()


def test_hierarchy_and_standalone_orderer_reject_mismatched_storage_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_url = "postgresql://example.invalid:5432/hierachain"
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "sqlite")
    monkeypatch.setenv("DATABASE_URL", database_url)
    with pytest.raises(ValueError, match="incompatible with ledger storage backend"):
        HierarchyManager._create_storage()
    with pytest.raises(ValueError, match="incompatible with ledger storage backend"):
        OrderingStorageHandler({"storage_backend": "sqlite", "db_url": database_url, "trusted_public_keys": {}})


def test_explicit_runtime_database_location_is_preserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "sqlite")
    monkeypatch.setenv("DATABASE_URL", "postgresql://example.invalid:5432/hierachain")
    database_path = tmp_path / "local.db"
    monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite:///{database_path}")

    storage = HierarchyManager._create_storage()
    try:
        assert isinstance(storage, SQLiteAdapter)
        assert database_path.is_file()
    finally:
        storage.close()


def test_explicit_runtime_database_url_precedes_the_environment_default_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("HRC_STORAGE_BACKEND", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("HRC_DATABASE_URL", raising=False)
    database_path = tmp_path / "explicit.db"
    monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite:///{database_path}")

    assert settings.STORAGE_BACKEND == "sqlite"
    assert settings.get_ledger_storage() == ("sqlite", str(database_path))
