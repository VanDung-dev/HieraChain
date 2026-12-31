from __future__ import annotations

import asyncio
import secrets
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import Mock

import pytest
from starlette.types import Message
from starlette.websockets import WebSocket

from hierachain.api.websocket import endpoints
from hierachain.api.websocket.manager import WebSocketManager
from hierachain.config.settings import settings
from hierachain.domains.chains.domain_chain import DomainChain
from hierachain.hierarchical.channel import Channel
from hierachain.hierarchical.hierarchy_manager import HierarchyManager
from hierachain.journal import TransactionJournal

_LOOP_ERROR_LIMIT = 20


@pytest.fixture
def manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[HierarchyManager]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "sqlite")
    monkeypatch.setenv("HRC_PRIVATE_COLLECTION_KEY", secrets.token_hex(32))
    monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite:///{tmp_path / 'data' / 'hierarchy.db'}")
    created = HierarchyManager()
    try:
        yield created
    finally:
        closer = threading.Thread(target=created.close, daemon=True)
        closer.start()
        closer.join(timeout=20)


def _domain_chain(manager: HierarchyManager) -> DomainChain:
    assert manager.create_sub_chain("orders", "generic")
    chain = manager.get_sub_chain("orders")
    assert isinstance(chain, DomainChain)
    assert chain.register_entity("asset-1", {})
    _commit(chain)
    return chain


def _commit(chain: DomainChain) -> None:
    assert chain.flush_pending_and_finalize(timeout=10.0) is not None


def _run_message_loop(
    monkeypatch: pytest.MonkeyPatch, incoming: list[Message], send: Callable[[Message], None],
) -> Mock:
    log = Mock()

    def record_error(*_args: object) -> None:
        if log.error.call_count > _LOOP_ERROR_LIMIT:
            raise AssertionError("message loop kept running without a usable connection")

    log.error.side_effect = record_error
    monkeypatch.setattr(endpoints, "logger", log)
    ws_manager = WebSocketManager()
    monkeypatch.setattr(endpoints, "ws_manager", ws_manager)
    messages = iter([{"type": "websocket.connect"}, *incoming])

    async def receive() -> Message:
        return next(messages)

    async def transmit(message: Message) -> None:
        send(message)

    async def run() -> None:
        websocket = WebSocket({"type": "websocket", "headers": []}, receive, transmit)
        await websocket.accept()
        await ws_manager.connect(connection_id="client", websocket=websocket, chain_name="all")
        try:
            await endpoints._message_loop(websocket, "client")
        finally:
            await ws_manager.disconnect("client")

    asyncio.run(run())
    return log


def test_message_loop_stops_when_the_client_connection_is_lost(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(message: Message) -> None:
        if message["type"] == "websocket.send":
            raise OSError("connection reset")

    _run_message_loop(monkeypatch, [{"type": "websocket.receive", "text": '{"type": "ping"}'}], broken)

    assert "client" not in endpoints._WS_MESSAGE_TIMES


def test_message_loop_survives_a_bad_message_on_a_live_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[Message] = []
    log = _run_message_loop(
        monkeypatch,
        [
            {"type": "websocket.receive", "text": "[]"},
            {"type": "websocket.receive", "text": '{"type": "ping"}'},
            {"type": "websocket.disconnect", "code": 1000},
        ],
        sent.append,
    )

    assert log.error.call_count == 1
    assert '"pong"' in sent[-1]["text"]
    assert "client" not in endpoints._WS_MESSAGE_TIMES


@pytest.mark.parametrize("value", [
    {"$binary": "00ff"},
    {"$binary": "not hexadecimal"},
    {"$binary": {"__hrc_journal_v1__": "00ff"}},
    {"$binary": {"$binary": "00ff"}},
    {"nested": [{"$binary": "00ff"}, {"$binary": 5}]},
])
def test_journal_returns_client_values_that_look_like_its_binary_marker(
    value: dict[str, object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    event: dict[str, object] = {
        "entity_id": "e1", "event": "created", "timestamp": 1.0, "details": value, "data": value
    }
    journal = TransactionJournal(storage_dir="journal", active_log_name="events.arrow")
    try:
        assert journal.log_event({**event, "note": value})
        assert journal.log_event({**event, "$binary": "00ff"})
        assert journal.log_event({**event, "blob": b"\x00\xff"})
        rows = list(journal.replay())
    finally:
        journal.close()

    assert rows == [{**event, "note": value}, {**event, "$binary": "00ff"}, {**event, "blob": b"\x00\xff"}]


def test_chain_restarts_after_an_event_that_looks_like_the_binary_marker(manager: HierarchyManager) -> None:
    chain = _domain_chain(manager)
    chain.add_event({"entity_id": "asset-1", "event": "scanned", "details": {"$binary": "00ff"}})
    _commit(chain)
    manager.close()

    restarted = HierarchyManager()
    try:
        recovered = restarted.get_sub_chain("orders")
        assert recovered is not None
        history = recovered.get_entity_history("asset-1")
        assert history[-1]["details"] == {"$binary": "00ff"}
        recovered.add_event({"entity_id": "asset-1", "event": "packed"})
        assert recovered.flush_pending_and_finalize(timeout=10.0) is not None
    finally:
        restarted.close()


def _channel(manager: HierarchyManager) -> Channel:
    assert manager.create_organization("org-a", "Org A")
    manager.register_organization_member(
        "org-a", "admin-a", {"user_id": "admin-a", "org_id": "org-a", "role": "admin"}, "admin",
    )
    assert manager.create_channel("shared", ["org-a"], {"write": "ADMIN"})
    channel = manager.get_channel("shared")
    assert channel is not None
    assert channel.create_private_collection(
        "records", ["org-a"], {"endorsement_policy": "ANY", "block_to_purge": 1},
    )
    return channel


def test_channel_blocks_private_data_and_registry_changes_do_not_deadlock(manager: HierarchyManager) -> None:
    channel = _channel(manager)
    rounds = 15
    start = threading.Barrier(3)
    errors: list[BaseException] = []

    def until_registry_is_current(action: Callable[[], object]) -> None:
        for _ in range(200):
            try:
                action()
                return
            except RuntimeError as error:
                if "Failed to persist channel ledger" not in str(error):
                    raise
        raise AssertionError("channel ledger never accepted the write")

    def submit(index: int) -> None:
        event = {"entity_id": f"e{index}", "event": "created", "event_id": f"event-{index}"}
        until_registry_is_current(lambda: channel.submit_event(event, "org-a", submitter_user_id="admin-a"))
        until_registry_is_current(channel.finalize_block)

    def store(index: int) -> None:
        assert channel.private_collections["records"].add_data(f"k{index}", index, {"endorsements": ["org-a"]}, "org-a")

    def register(index: int) -> None:
        assert manager.create_organization(f"org-{index}", "Org")

    def repeat(action: Callable[[int], None]) -> None:
        try:
            start.wait(timeout=5)
            for index in range(rounds):
                action(index)
        except BaseException as error:
            errors.append(error)

    workers = [threading.Thread(target=repeat, args=(action,), daemon=True) for action in (submit, store, register)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=20)

    assert not any(worker.is_alive() for worker in workers)
    assert errors == []
    channel.finalize_block()
    committed = [event["entity_id"] for block in channel.ledger.blocks for event in block.to_event_list()]
    assert [entity for entity in committed if entity in {f"e{index}" for index in range(rounds)}] == [
        f"e{index}" for index in range(rounds)
    ]


def test_channel_block_purges_expired_private_data(manager: HierarchyManager) -> None:
    channel = _channel(manager)
    records = channel.private_collections["records"]
    assert records.add_data("secret", {"v": 1}, {"endorsements": ["org-a"]}, "org-a")
    assert channel.submit_event({"entity_id": "e1", "event": "created"}, "org-a", submitter_user_id="admin-a")
    channel.finalize_block()

    assert records.get_data("secret", "org-a") is None
    assert records.statistics["purged_entries"] == 1


def test_entity_accepts_a_new_operation_after_the_manager_completes_one(manager: HierarchyManager) -> None:
    chain = _domain_chain(manager)
    for _ in range(2):
        assert manager.start_operation("orders", "asset-1", "inspection")
        assert not manager.start_operation("orders", "asset-1", "inspection")
        _commit(chain)
        assert not manager.start_operation("orders", "asset-1", "inspection")
        assert manager.complete_operation("orders", "asset-1", "inspection")
        _commit(chain)
    assert chain.operation_metrics["successful_operations"] == 2


def test_entity_accepts_a_new_operation_after_a_completion_event_is_recorded(manager: HierarchyManager) -> None:
    chain = _domain_chain(manager)
    assert manager.start_operation("orders", "asset-1", "inspection")
    _commit(chain)
    chain.add_event({
        "entity_id": "asset-1", "event": "operation_complete", "details": {"operation_type": "inspection"},
    })
    _commit(chain)
    assert manager.start_operation("orders", "asset-1", "inspection")


def test_entity_accepts_a_new_operation_after_the_start_event_is_rejected(manager: HierarchyManager) -> None:
    chain = _domain_chain(manager)
    chain.ordering_service.add_validation_rule(
        lambda event: "forbidden" not in str(event.get("details"))
    )
    assert manager.start_operation("orders", "asset-1", "forbidden")
    chain.flush_pending_and_finalize(timeout=10.0)
    assert manager.start_operation("orders", "asset-1", "inspection")
    _commit(chain)
    info = chain.get_entity_info("asset-1")
    assert info is not None and info["current_operation"] == "inspection"


def test_pending_operation_survives_the_commit_of_an_earlier_one(manager: HierarchyManager) -> None:
    chain = _domain_chain(manager)
    assert chain.start_domain_operation("asset-1", "inspection")
    assert chain.complete_domain_operation("asset-1", "inspection")
    assert chain.start_domain_operation("asset-1", "repair")
    assert not chain.start_domain_operation("asset-1", "inspection")
    _commit(chain)
    info = chain.get_entity_info("asset-1")
    assert info is not None and info["current_operation"] == "repair"
