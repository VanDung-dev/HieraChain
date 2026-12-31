"""
Unit tests for SQLite adapter.
"""

import os
import shutil
import sqlite3
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter
from hierachain.consensus.ordering.storage import _block_from_dict
from hierachain.core import Blockchain
from hierachain.core.block import Block


@pytest.fixture
def test_db_path(tmp_path: Path) -> Iterator[str]:
    path = tmp_path / "test_hierachain.db"
    yield str(path)
    base = str(path)
    for suffix in ("", "-shm", "-wal"):
        try:
            os.remove(base + suffix)
        except FileNotFoundError:
            pass
        except PermissionError:
            pass


@pytest.fixture
def adapter(test_db_path: str) -> SQLiteAdapter:
    return SQLiteAdapter(test_db_path)


def test_initialization(adapter: SQLiteAdapter) -> None:
    """Test that adapter initializes correctly."""
    assert adapter.database_path is not None
    assert adapter.database_path.endswith(".db")
    with adapter._get_connection() as connection:
        assert connection.execute("PRAGMA synchronous").fetchone()[0] == 2


def test_store_and_load_chain(adapter: SQLiteAdapter) -> None:
    """Test storing and loading a chain.
    
    Note: store_chain stores chain metadata but not blocks in current implementation.
    """
    chain = Blockchain("TestChain")
    
    # Store chain
    result = adapter.store_chain(chain)
    assert result is True
    
    # Load chain
    loaded_data = adapter.load_chain("TestChain")
    assert loaded_data is not None
    assert loaded_data["name"] == "TestChain"
    # Chain type should be 'sub' by default (not MainChain)
    assert loaded_data["chain_type"] == "sub"






def test_get_events_by_filter_uses_existing_event_columns(adapter: SQLiteAdapter) -> None:
    chain_name = "event-filter-chain"
    block = Block(
        index=1,
        timestamp=1234567890.0,
        previous_hash="genesis",
        events=[{
            "entity_id": "entity-filter",
            "event": "updated",
            "timestamp": 1234567890.0,
            "data": {"status": "ready"},
        }],
    )
    assert adapter.save_block({
        "chain_name": chain_name,
        "index": block.index,
        "hash": block.hash,
        "previous_hash": block.previous_hash,
        "timestamp": block.timestamp,
        "nonce": block.nonce,
        "events": block.to_event_list(),
    })

    by_entity = adapter.get_entity_events("entity-filter", chain_name)
    by_type = adapter.get_events_by_type("updated", chain_name)

    assert len(by_entity) == len(by_type) == 1
    assert by_entity[0]["entity_id"] == "entity-filter"
    assert by_type[0]["event"] == "updated"


def test_get_events_by_filter_surfaces_query_errors(adapter: SQLiteAdapter) -> None:
    with adapter._get_connection() as connection:
        connection.execute("DROP TABLE events")
        connection.commit()

    with pytest.raises(RuntimeError, match="get_entity_events failed"):
        adapter.get_entity_events("entity-filter", "missing-table-chain")


def test_proof_storage(adapter: SQLiteAdapter) -> None:
    """Test storing and retrieving proofs."""
    main_chain = "Main"
    sub_chain = "Sub"
    
    # Create and store both chains
    main = Blockchain(main_chain)
    sub = Blockchain(sub_chain)
    
    adapter.store_chain(main)
    adapter.store_chain(sub)
    
    # Store proof
    proof_data = {
        "proof_hash": "abc123",
        "block_index": 1,
        "metadata": {"summary": "test proof"}
    }
    
    result = adapter.store_proof(
        main_chain,
        sub_chain,
        proof_data["proof_hash"],
        proof_data["block_index"],
        proof_data["metadata"]
    )
    assert result is True
    history = adapter.get_proof_history(sub_chain)
    assert any("abc123" in str(row) for row in history)


def test_cleanup_preserves_signed_ledger_history(adapter: SQLiteAdapter) -> None:
    chain = Blockchain("retain-ledger")
    genesis = chain.chain[0]
    assert adapter.save_block({
        **genesis.to_dict(),
        "chain_name": chain.name,
        "metadata": {"creator_id": genesis.creator_id, "signature": genesis.signature},
    })
    assert adapter.cleanup_old_data(0) is False
    stored = adapter.get_blocks_from_index(0, chain.name)
    assert len(stored) == 1
    restored = _block_from_dict(stored[0], chain.trusted_public_keys)
    assert restored.hash == genesis.hash
    assert restored.to_event_list() == genesis.to_event_list()


def test_memory_database_is_shared_between_operation_connections() -> None:
    adapter = SQLiteAdapter(":memory:")
    try:
        with adapter._get_connection() as first_connection:
            first_connection.execute(
                "INSERT INTO chains (name, chain_type, created_at, updated_at) "
                "VALUES (?, ?, ?, ?)",
                ("memory-chain", "sub", 1.0, 1.0),
            )
            first_connection.commit()

        with adapter._get_connection() as second_connection:
            row = second_connection.execute(
                "SELECT name FROM chains WHERE name = ?", ("memory-chain",)
            ).fetchone()

        assert row is not None
        assert row["name"] == "memory-chain"
    finally:
        adapter.close()
    assert adapter._keeper_connection is None


def test_save_fetch_block_preserves_events_and_merkle_root(adapter: SQLiteAdapter) -> None:
    events = [
        {
            "event_id": "ev-round-trip",
            "entity_id": "entity-round-trip",
            "event": "update",
            "timestamp": 1234567890.0,
            "data": {"version": 2},
            "details": {"state": "ready"},
            "details_cid": "cid:details-1",
            "details_nonce": "nonce-1",
            "signature": "sig-1",
            "sender_id": "user-1",
        }
    ]
    block = Block(index=1, timestamp=1234567890.0, previous_hash="prev", events=events)
    chain = Blockchain("round-trip-chain")
    chain._sign_block(block)
    block_data = {
        "chain_name": "round-trip-chain",
        "index": block.index,
        "hash": block.hash,
        "previous_hash": block.previous_hash,
        "timestamp": block.timestamp,
        "nonce": block.nonce,
        "events": block.to_event_list(),
        "metadata": {
            "merkle_root": block.merkle_root,
            "creator_id": block.creator_id,
            "signature": block.signature,
        },
    }

    assert adapter.save_block(block_data)
    fetched = adapter.get_block_by_index(block.index, "round-trip-chain")

    assert fetched is not None
    assert fetched["events"] == events
    restored = _block_from_dict(fetched, chain.trusted_public_keys)
    assert restored.to_event_list() == events
    assert restored.calculate_merkle_root() == block.merkle_root


def test_save_block_rejects_a_conflicting_block_and_accepts_an_identical_retry(adapter: SQLiteAdapter) -> None:
    chain = Blockchain("sqlite-append-only")
    first = {**chain.chain[0].to_dict(), "chain_name": chain.name}
    assert adapter.save_block(first)
    assert adapter.save_block(first)
    assert not adapter.save_block({**first, "hash": "conflicting-hash"})
    assert not adapter.save_block({**first, "index": 2, "hash": "gap", "previous_hash": first["hash"]})
    conflicting = {**first, "index": 1, "hash": "wrong-parent", "previous_hash": "wrong"}
    assert not adapter.save_block(conflicting)
    loaded = adapter.get_blocks_from_index(0, chain.name)
    assert [block["hash"] for block in loaded] == [first["hash"]]
    assert loaded[0]["events"] == first["events"]


def test_legacy_event_row_keeps_normalized_fallback_shape(adapter: SQLiteAdapter) -> None:
    event = adapter._create_event_from_row(
        {
            "chain_name": "legacy-chain",
            "entity_id": "entity-legacy",
            "event_type": "create",
            "timestamp": 1.0,
            "data": '{"legacy":true}',
        }
    )

    assert event == {
        "chain_name": "legacy-chain",
        "entity_id": "entity-legacy",
        "event": "create",
        "timestamp": 1.0,
        "data": {"legacy": True},
    }


def test_json_event_survives_database_restart_without_changing_values(tmp_path: Path) -> None:
    path = str(tmp_path / "json-round-trip.db")
    event = {
        "event_id": "json-round-trip", "entity_id": "asset-1", "event": "updated", "timestamp": 1.0,
        "data": {"name": "Thiết bị 🌱", "large": 2**80 + 1, "values": [True, None, 1e-5]},
        "details": {"nested": {"negative": -(2**80 + 1)}},
    }
    block = Block(index=1, timestamp=1.0, previous_hash="prev", events=[event])
    chain = Blockchain("json-round-trip-chain")
    chain._sign_block(block)
    adapter = SQLiteAdapter(path)
    try:
        assert adapter.save_block({
            "chain_name": chain.name, "index": block.index, "hash": block.hash,
            "previous_hash": block.previous_hash, "timestamp": block.timestamp, "nonce": block.nonce,
            "events": block.to_event_list(), "metadata": {
                "merkle_root": block.merkle_root, "creator_id": block.creator_id, "signature": block.signature,
            },
        })
    finally:
        adapter.close()
    reopened = SQLiteAdapter(path)
    try:
        fetched = reopened.get_block_by_index(1, chain.name)
        assert fetched is not None
        assert fetched["events"] == [event]
        data = fetched["events"][0]["data"]
        assert isinstance(data, dict) and isinstance(data["large"], int)
        restored = _block_from_dict(fetched, chain.trusted_public_keys)
        assert restored.calculate_merkle_root() == block.merkle_root
        assert restored.hash == block.hash
    finally:
        reopened.close()


def test_sqlite_file_is_owner_only_and_busy_timeout_set(tmp_path: Path) -> None:
    path = tmp_path / "owner_only.sqlite"
    adapter = SQLiteAdapter(str(path))
    try:
        assert path.stat().st_mode & 0o077 == 0
        with adapter._get_connection() as conn:
            row = conn.execute("PRAGMA busy_timeout").fetchone()
            assert row is not None and row[0] == 5000
    finally:
        adapter.close()


_INSERT_CHAIN = "INSERT INTO chains (name, chain_type, created_at, updated_at) VALUES (?, 'sub', 1.0, 1.0)"


def _chain_names(adapter: SQLiteAdapter) -> set[str]:
    with adapter._get_connection() as conn:
        return {row["name"] for row in conn.execute("SELECT name FROM chains").fetchall()}


def test_sequential_operations_reuse_one_connection(
    test_db_path: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = SQLiteAdapter(test_db_path)
    opened: list[int] = []
    open_connection = adapter._open_connection

    def counted() -> sqlite3.Connection:
        opened.append(1)
        return open_connection()

    monkeypatch.setattr(adapter, "_open_connection", counted)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            for _ in range(20):
                assert adapter.list_block_chain_names() == []
                assert pool.submit(adapter.list_block_chain_names).result() == []
        assert opened == []
    finally:
        adapter.close()


def test_nested_operations_get_isolated_connections(adapter: SQLiteAdapter) -> None:
    with adapter._get_connection() as outer:
        outer.execute(_INSERT_CHAIN, ("pending",))
        with adapter._get_connection() as inner:
            assert inner is not outer
            assert inner.execute("SELECT COUNT(*) FROM chains").fetchone()[0] == 0
        outer.commit()
    assert _chain_names(adapter) == {"pending"}
    adapter.close()


def test_uncommitted_and_failed_writes_do_not_leak_into_the_next_operation(adapter: SQLiteAdapter) -> None:
    with adapter._get_connection() as conn:
        conn.execute(_INSERT_CHAIN, ("uncommitted",))
    assert _chain_names(adapter) == set()

    with pytest.raises(RuntimeError, match="interrupted"), adapter._get_connection() as conn:
        conn.execute(_INSERT_CHAIN, ("failed",))
        raise RuntimeError("interrupted")
    assert _chain_names(adapter) == set()
    adapter.close()


def test_removed_database_is_detected_instead_of_written_to(tmp_path: Path) -> None:
    directory = tmp_path / "data"
    directory.mkdir()
    adapter = SQLiteAdapter(str(directory / "ledger.db"))
    shutil.rmtree(directory)
    with pytest.raises(sqlite3.OperationalError), adapter._get_connection():
        pass
    adapter.close()


def test_replaced_database_file_is_reopened(tmp_path: Path) -> None:
    path = tmp_path / "ledger.db"
    replacement_path = tmp_path / "replacement.db"
    adapter = SQLiteAdapter(str(path))
    replacement = SQLiteAdapter(str(replacement_path))
    with replacement._get_connection() as conn:
        conn.execute(_INSERT_CHAIN, ("replacement",))
        conn.commit()
    replacement.close()
    for suffix in ("-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)
    os.replace(replacement_path, path)

    assert _chain_names(adapter) == {"replacement"}
    adapter.close()


def test_close_releases_the_database_and_later_use_keeps_nothing_open(test_db_path: str) -> None:
    adapter = SQLiteAdapter(test_db_path)
    assert os.path.exists(f"{test_db_path}-wal")
    adapter.close()
    assert not os.path.exists(f"{test_db_path}-wal")

    assert _chain_names(adapter) == set()
    assert not os.path.exists(f"{test_db_path}-wal")


def test_concurrent_writers_commit_every_row(adapter: SQLiteAdapter) -> None:
    def write(index: int) -> None:
        with adapter._get_connection() as conn:
            conn.execute(_INSERT_CHAIN, (f"chain-{index}",))
            conn.commit()

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write, range(200)))
    assert _chain_names(adapter) == {f"chain-{index}" for index in range(200)}
    adapter.close()


def test_reading_a_block_does_not_scan_every_event(adapter: SQLiteAdapter, test_db_path: str) -> None:
    with adapter._get_connection() as connection:
        connection.execute("DROP INDEX idx_events_block_hash")
        connection.commit()
    adapter.close()

    reopened = SQLiteAdapter(test_db_path)
    try:
        with reopened._get_connection() as connection:
            plan = connection.execute(
                "EXPLAIN QUERY PLAN SELECT data FROM events WHERE block_hash = ? ORDER BY id", ("hash",),
            ).fetchall()
    finally:
        reopened.close()

    assert "idx_events_block_hash" in str([tuple(row) for row in plan])
