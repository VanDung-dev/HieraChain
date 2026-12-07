"""Bootstrap reuses one verified load and rebuilds every query index."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

import hierachain.hierarchical.sub_chain.base as subchain_module
from hierachain.config.settings import settings
from hierachain.consensus.ordering.storage import OrderingStorageHandler
from hierachain.core.block import Block
from hierachain.hierarchical.sub_chain.base import SubChain


def test_restart_preserves_event_queries_with_one_bootstrap_load(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(settings, "BLOCK_INTERVAL", 0.001)
    monkeypatch.setattr(subchain_module, "_consumer_loop", lambda _chain: None)
    loads: list[int] = []
    load = OrderingStorageHandler.get_blocks_from_db

    def observed_load(store: OrderingStorageHandler, start_index: int) -> list[Block]:
        loads.append(start_index)
        return load(store, start_index)

    monkeypatch.setattr(OrderingStorageHandler, "get_blocks_from_db", observed_load)
    config = {
        "db_url": f"sqlite:///{tmp_path / 'blocks.db'}",
        "block_size": 3,
        "batch_timeout": 0.1,
    }
    first = SubChain("p2_recovery", config=config)
    try:
        for index in range(3):
            first.add_event(
                {
                    "entity_id": f"item-{index}",
                    "event": "created",
                    "details": {"value": index},
                }
            )
        assert first.flush_pending_and_finalize(timeout=3) is not None
        expected = first.query_engine.get_events_by_type("created")
        assert len(expected) == 3
    finally:
        first.shutdown()

    loads.clear()
    restored = SubChain("p2_recovery", config=config)
    try:
        assert loads == [0]
        assert restored.query_engine.get_events_by_type("created") == expected
        assert restored.query_engine.get_events_by_type("missing") == []
        assert restored.query_engine.get_events_by_entity("item-1") == [expected[1]]
        assert restored.is_chain_valid()
        assert restored.ordering_service._bootstrap_blocks is None
        restored.sync_chain()
        assert loads == [0, 0]
        assert restored.query_engine.get_events_by_type("created") == expected
    finally:
        restored.shutdown()


def test_flush_waits_for_the_last_block_to_be_persisted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(settings, "BLOCK_INTERVAL", 0.001)
    monkeypatch.setattr(subchain_module, "_consumer_loop", lambda _chain: None)
    second_commit_started = Event()
    allow_second_commit = Event()
    save_block = OrderingStorageHandler.save_block

    def delayed_save(store: OrderingStorageHandler, block: Block, chain_name: str | None) -> tuple[int, float]:
        if block.index == 2:
            second_commit_started.set()
            assert allow_second_commit.wait(timeout=4)
        return save_block(store, block, chain_name)

    monkeypatch.setattr(OrderingStorageHandler, "save_block", delayed_save)
    config = {
        "db_url": f"sqlite:///{tmp_path / 'blocks.db'}",
        "block_size": 2,
        "batch_timeout": 1.0,
    }
    chain = SubChain("flush_persistence", config=config)
    try:
        for index in range(3):
            chain.add_event({"entity_id": f"item-{index}", "event": "created", "details": {"value": index}})

        with ThreadPoolExecutor(max_workers=1) as executor:
            flush = executor.submit(chain.flush_pending_and_finalize, 3.0)
            try:
                assert second_commit_started.wait(timeout=2)
                with pytest.raises(TimeoutError):
                    flush.result(timeout=0.2)
                assert chain.flush_pending_and_finalize(timeout=0.05) is None
                assert chain.query_engine.get_events_by_type("created") == []
            finally:
                allow_second_commit.set()
            result = flush.result(timeout=3)

        assert result is not None
        assert result["block_index"] == 2
        assert len(chain.query_engine.get_events_by_type("created")) == 3
    finally:
        chain.shutdown()
