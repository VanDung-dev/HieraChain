"""Regression tests for shared nonce replay and rate-limit state."""

import sqlite3
from pathlib import Path

from hierachain.adapters.database.auth_state import SQLiteApiStateStore


def test_nonce_replay_is_shared_between_store_instances(tmp_path: Path) -> None:
    path = tmp_path / "api-state.sqlite3"
    first = SQLiteApiStateStore(str(path))
    second = SQLiteApiStateStore(str(path))

    assert first.consume_nonce("nonce-0001", 1000.0, 600.0) is True
    assert second.consume_nonce("nonce-0001", 1001.0, 600.0) is False
    assert second.consume_nonce("nonce-0002", 1001.0, 600.0) is True
    assert first.consume_nonce("nonce-0001", 1601.0, 600.0) is True


def test_legacy_sqlite_nonce_migration_preserves_reservations_and_checks_owner(tmp_path: Path) -> None:
    path = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE replay_nonces (nonce TEXT PRIMARY KEY, expires_at REAL NOT NULL)")
        connection.execute("INSERT INTO replay_nonces VALUES ('legacy', 20)")
    first = SQLiteApiStateStore(str(path))
    second = SQLiteApiStateStore(str(path))

    assert first.reserve_nonce("legacy", 10, 10) is None
    previous = first.reserve_nonce("legacy", 20, 10)
    assert previous is not None
    current = second.reserve_nonce("legacy", 30, 10)
    assert current is not None
    first.release_nonce("legacy", previous)
    assert first.reserve_nonce("legacy", 31, 10) is None
    second.release_nonce("legacy", current)
    assert first.reserve_nonce("legacy", 31, 10) is not None


def test_rate_limit_window_is_shared_between_store_instances(tmp_path: Path) -> None:
    path = tmp_path / "api-state.sqlite3"
    first = SQLiteApiStateStore(str(path))
    second = SQLiteApiStateStore(str(path))

    assert first.allow_request("verify:client", 1000.0, 60.0, 2) is True
    assert second.allow_request("verify:client", 1001.0, 60.0, 2) is True
    assert first.allow_request("verify:client", 1002.0, 60.0, 2) is False
    assert second.allow_request("verify:client", 1061.0, 60.0, 2) is True
    assert first.allow_request("verify:client", 1062.0, 60.0, 2) is True
    assert second.allow_request("verify:client", 1063.0, 60.0, 2) is False
