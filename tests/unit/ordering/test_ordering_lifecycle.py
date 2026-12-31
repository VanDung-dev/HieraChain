"""Queue cancellation and certification retention preserve durable outcomes."""

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import hierachain.consensus.ordering.processor as processor_module
from hierachain.api.ledger import events as events_module
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.api.ledger.events import router
from hierachain.config.settings import settings
from hierachain.consensus.ordering import idempotency
from hierachain.consensus.ordering.certifier import EventCertifier
from hierachain.consensus.ordering.service import OrderingService
from hierachain.consensus.ordering.types import (
    JOURNAL_ADMITTED_AT,
    REJECTED_EVENT,
    EventAdmission,
    EventStatus,
    OrderingBackpressureError,
    OrderingStatus,
    PendingEvent,
)
from hierachain.core.block import Block
from hierachain.core.cryptographic import KeyPair
from hierachain.domains.chains.domain_chain import DomainChain
from hierachain.domains.chains.tx_manager import TransactionManager
from hierachain.hierarchical.sub_chain.base import SubChain
from hierachain.security.key_manager import KeyManager
from hierachain.security.verify.api_key_verifier import APIKeyVerifier
from tests.support.clock import FIXED_NOW, TickingClock
from tests.support.infra import require_event_status


@pytest.fixture(autouse=True)
def _deterministic_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time, "time", TickingClock())


@pytest.fixture
def service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[OrderingService]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(OrderingService, "_start_processing_thread", lambda self: None)
    instance = OrderingService(
        {
            "db_url": f"sqlite:///{tmp_path / 'ordering.db'}",
            "chain_name": "p2",
            "storage_dir": "p2-journal",
            "enqueue_timeout": 0.1,
        }
    )
    instance.status = OrderingStatus.ACTIVE
    yield instance
    instance.shutdown()


def _capacity_marker() -> PendingEvent:
    return PendingEvent("test-capacity", {}, "p2", "org", FIXED_NOW, EventStatus.PENDING)


def test_full_queue_rejects_before_journal_write(service: OrderingService) -> None:
    service.event_pool = Queue(maxsize=1)
    service.event_pool.put(_capacity_marker())
    with pytest.raises(OrderingBackpressureError) as error:
        service.receive_event(
            {"entity_id": "item", "event": "created", "timestamp": FIXED_NOW},
            "p2",
            "org",
        )
    assert error.value.journaled is False
    assert service.pending_events == {}
    assert service.journal.read_since()[0] == []


@pytest.mark.parametrize("explicit_id", [False, True])
def test_authenticated_http_backpressure_and_retry_broadcast(
    service: OrderingService, monkeypatch: pytest.MonkeyPatch, explicit_id: bool,
) -> None:
    keys = KeyManager()
    key = keys.create_key(user_id="p2-user", permissions=["events", "chains"])
    verifier = APIKeyVerifier(
        {"enabled": True, "key_location": "header", "key_name": "x-api-key"}
    )
    verifier.key_manager = keys
    chain = object.__new__(SubChain)
    chain.name = "p2"
    chain.lock = threading.RLock()
    chain.pending_events = []
    chain.ordering_service = service
    broadcast = AsyncMock()
    monkeypatch.setattr(events_module.ws_manager, "broadcast_event", broadcast)
    app = FastAPI()
    app.state.auth_verifier = verifier
    app.include_router(router)
    app.dependency_overrides[get_hierarchy_manager] = lambda: SimpleNamespace(
        get_sub_chain=lambda _: chain,
        can_access_chain=lambda name, user, permission: (
            name == "p2" and user == "p2-user" and permission in {"read", "write"}
        ),
    )
    service.event_pool = Queue(maxsize=1)
    service.event_pool.put(_capacity_marker())
    body = {
        "entity_id": "item",
        "event_type": "created",
        "details": {},
        "timestamp": FIXED_NOW,
    }
    if explicit_id:
        body["event_id"] = "retry-event"
    with TestClient(app) as client:
        denied = client.post(
            "/chains/p2/events", json=body, headers={"x-api-key": "invalid"}
        )
        assert denied.status_code == 401
        overloaded = client.post(
            "/chains/p2/events", json=body, headers={"x-api-key": key}
        )
        assert overloaded.status_code == 503, overloaded.text
        assert overloaded.json()["detail"]["journaled"] is False
        assert overloaded.json()["detail"]["event_id"]
        assert service.pending_events == {}
        assert service.journal.read_since()[0] == []
        service.event_pool.get_nowait()
        accepted = client.post(
            "/chains/p2/events", json=body, headers={"x-api-key": key}
        )
        assert accepted.status_code == 200, accepted.text
        event_id = accepted.json()["event_id"]
        assert event_id in service.pending_events
        status_path = "/chains/p2/events/status"
        assert client.get(status_path, params={"event_id": event_id}, headers={"x-api-key": key}).json()[
            "status"
        ] == "pending"
        retry = client.post("/chains/p2/events", json=body, headers={"x-api-key": key})
        assert retry.status_code == 200 and retry.json()["event_id"] == event_id
        asyncio.run(service.processor.process_single_event(service.event_pool.get_nowait()))
        service.event_pool.task_done()
        asyncio.run(service.processor.block_manager.check_timeout_block_creation(force=True))
        assert service.certifier.get_certification(event_id) is not None
        assert require_event_status(service, event_id)["status"] == "ordered"
        assert client.get(status_path, params={"event_id": event_id}, headers={"x-api-key": key}).json()[
            "status"
        ] == "ordered"
        ordered_retry = client.post("/chains/p2/events", json=body, headers={"x-api-key": key})
        assert ordered_retry.status_code == 200 and ordered_retry.json()["event_id"] == event_id
        if explicit_id:
            conflict = client.post(
                "/chains/p2/events", json={**body, "entity_id": "other"}, headers={"x-api-key": key},
            )
            assert conflict.status_code == 409, conflict.text
        assert service.event_pool.empty()
        broadcast.assert_awaited_once()
    keys.key_cache.clear()
    keys.permission_cache.clear()


def test_shutdown_during_block_spacing_reopens_and_recovers_pending_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    service = OrderingService({
        "db_url": f"sqlite:///{tmp_path / 'ordering.db'}", "chain_name": "p2",
        "block_size": 1, "batch_size": 1, "batch_timeout": 0.1, "block_spacing": 30,
    })
    try:
        assert service.wait_for_active()
        event = {"entity_id": "first", "event": "created", "timestamp": FIXED_NOW}
        service.receive_event(event, "p2", "org")
        first = service.get_next_block(timeout=5)
        assert first is not None

        waiting = threading.Event()
        wait = service.processor.block_manager._wait_for_block_spacing

        async def observed_wait() -> None:
            waiting.set()
            await wait()

        monkeypatch.setattr(service.processor.block_manager, "_wait_for_block_spacing", observed_wait)
        event_id = service.receive_event({**event, "entity_id": "second"}, "p2", "org")
        assert waiting.wait(5)
        adapter = service.storage_handler.storage
        service.shutdown()
        assert service.status == OrderingStatus.SHUTDOWN

        service.config["block_spacing"] = 0
        service.start()
        assert service.wait_for_active()
        assert service.storage_handler.storage is not adapter
        second = service.get_next_block(timeout=5)
        assert second is not None and second.previous_hash == first.hash
        assert [event["event_id"] for event in second.to_event_list()] == [event_id]
    finally:
        service.shutdown()


def test_shutdown_wakes_a_producer_waiting_for_capacity(
    service: OrderingService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service.enqueue_timeout = 10
    service.event_pool = Queue(maxsize=1)
    service.event_pool.put(_capacity_marker())
    waiting = threading.Event()
    wait = service.event_pool.not_full.wait
    errors: list[Exception] = []

    def observed_wait(timeout: float) -> bool:
        waiting.set()
        return wait(timeout)

    def submit() -> None:
        try:
            service.receive_event(
                {"entity_id": "item", "event": "created"}, "p2", "org"
            )
        except Exception as exc:
            errors.append(exc)

    monkeypatch.setattr(service.event_pool.not_full, "wait", observed_wait)
    producer = threading.Thread(target=submit)
    producer.start()
    assert waiting.wait(1)
    service.shutdown()
    producer.join(timeout=1)
    assert not producer.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], OrderingBackpressureError)
    assert errors[0].journaled is False
    assert service.pending_events == {}


def test_durable_reconcile_retries_same_id_without_another_append(
    service: OrderingService,
) -> None:
    row = {
        "event_id": "durable-item",
        "channel_id": "p2",
        "entity_id": "item",
        "event": "created",
        "timestamp": FIXED_NOW,
    }
    assert service.journal.log_event(row)
    service.event_pool = Queue(maxsize=1)
    service.event_pool.put(_capacity_marker())
    with pytest.raises(OrderingBackpressureError) as error:
        service.reconcile_journal_event(row)
    assert error.value.journaled is True
    assert error.value.event_id == "durable-item"
    assert service.pending_events == {}
    service.event_pool.get_nowait()
    assert service.reconcile_journal_event(row) == "durable-item"
    assert service.event_pool.get_nowait().event_id == "durable-item"
    assert [event["event_id"] for event in service.journal.read_since()[0]] == [
        "durable-item"
    ]


def test_supplied_event_id_is_stable_and_payload_is_snapshotted(
    service: OrderingService,
) -> None:
    original = {
        "event_id": "stable-retry-id",
        "entity_id": "item",
        "event": "created",
        "details": {"items": ["one"]},
    }

    assert service.receive_event(original, "p2", "org") == "stable-retry-id"
    original["details"]["items"].append("caller-mutation")

    pending = service.pending_events["stable-retry-id"]
    details = pending.event_data["details"]
    assert isinstance(details, dict) and details["items"] == ["one"]
    assert service.receive_event(
        {
            "event_id": "stable-retry-id",
            "entity_id": "item",
            "event": "created",
            "details": {"items": ["one"]},
        },
        "p2",
        "org",
    ) == "stable-retry-id"
    assert service.event_pool.qsize() == 1
    assert [row["event_id"] for row in service.journal.read_since()[0]] == [
        "stable-retry-id"
    ]

    with pytest.raises(ValueError, match="already bound to different content"):
        service.receive_event(
            {
                "event_id": "stable-retry-id",
                "entity_id": "item",
                "event": "created",
                "details": {"items": ["different"]},
            },
            "p2",
            "org",
        )


def test_subchain_snapshots_nested_event_before_ordering_and_local_retention() -> None:
    chain = object.__new__(SubChain)
    chain.name = "p2"
    chain.pending_events = []
    chain.lock = threading.RLock()
    received: list[dict[str, object]] = []

    def receive_event_result(
        event_data: dict[str, object], channel_id: str, submitter_org: str, **_kwargs: object
    ) -> EventAdmission:
        assert channel_id == "p2"
        assert submitter_org == "p2"
        received.append(event_data)
        return EventAdmission("subchain-stable-id", True)

    chain.ordering_service = cast(OrderingService, SimpleNamespace(
        receive_event_result=receive_event_result,
        is_event_in_flight=lambda _event_id: True,
    ))
    values = [1]
    caller_event = {
        "event_id": "subchain-stable-id",
        "entity_id": "item",
        "event": "created",
        "timestamp": 1.0,
        "details": {"values": values},
    }

    assert chain.add_event(caller_event) == "subchain-stable-id"
    values.append(2)

    assert received[0]["details"] == {"values": [1]}
    details = chain.pending_events[0]["details"]
    assert isinstance(details, dict) and details["values"] == [1]
    assert chain.pending_events[0]["event_id"] == "subchain-stable-id"


def test_stable_retry_requeues_matching_journal_content_without_second_append(
    service: OrderingService,
) -> None:
    row = {
        "event_id": "stable-after-ambiguous-ack",
        "channel_id": "p2",
        "entity_id": "item",
        "event": "created",
        "details": {"amount": 3},
        "timestamp": 1.0,
    }
    assert service.journal.log_event(row)

    assert service.receive_event(
        {
            "event_id": row["event_id"],
            "entity_id": "item",
            "event": "created",
            "details": {"amount": 3},
            "timestamp": 1.0,
        },
        "p2",
        "org",
    ) == row["event_id"]
    assert service.pending_events[row["event_id"]].event_data["details"] == {
        "amount": 3
    }
    assert service.event_pool.qsize() == 1
    assert [item["event_id"] for item in service.journal.read_since()[0]] == [
        row["event_id"]
    ]


def test_stable_id_conflicting_durable_content_is_rejected(
    service: OrderingService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        service.storage_handler.storage,
        "get_event_by_id",
        lambda _event_id, **_scope: {
            "event_id": "durable-stable-id",
            "chain_name": "p2",
            "data": {
                "event_id": "durable-stable-id",
                "entity_id": "item",
                "event": "created",
                "details": {"value": "committed"},
            },
        },
    )
    with pytest.raises(ValueError, match="already bound to different content"):
        service.receive_event(
            {
                "event_id": "durable-stable-id",
                "entity_id": "item",
                "event": "created",
                "details": {"value": "conflict"},
            },
            "p2",
            "org",
        )
    assert service.event_pool.empty()
    assert service.journal.read_since()[0] == []


def test_concurrent_stable_retries_only_append_one_journal_record(
    service: OrderingService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    both_checked = threading.Barrier(2)
    find_stable = service._find_stable_event

    def synchronized_find(
        event_id: str, channel_id: str, candidate: dict[str, object]
    ) -> tuple[str | None, dict[str, object] | None]:
        result = find_stable(event_id, channel_id, candidate)
        both_checked.wait(timeout=2)
        return result

    monkeypatch.setattr(service, "_find_stable_event", synchronized_find)
    results: list[str] = []
    errors: list[Exception] = []
    candidate = {
        "event_id": "concurrent-stable-id",
        "entity_id": "item",
        "event": "created",
        "details": {"value": 1},
    }

    def submit() -> None:
        try:
            results.append(service.receive_event(candidate, "p2", "org"))
        except Exception as error:
            errors.append(error)

    producers = [threading.Thread(target=submit) for _ in range(2)]
    for producer in producers:
        producer.start()
    for producer in producers:
        producer.join(timeout=3)

    assert all(not producer.is_alive() for producer in producers)
    assert not errors
    assert results == ["concurrent-stable-id", "concurrent-stable-id"]
    assert service.event_pool.qsize() == 1
    assert [row["event_id"] for row in service.journal.read_since()[0]] == [
        "concurrent-stable-id"
    ]


@pytest.mark.parametrize("processing_path", ["single", "batch", "replay"])
def test_rejected_results_do_not_remain_in_pending_or_grow_history(
    service: OrderingService,
    processing_path: str,
) -> None:
    service.certifier = EventCertifier(max_history=8)
    events = []
    for index in range(32):
        event = PendingEvent(
            str(index),
            {"entity_id": "", "event": "created", "timestamp": FIXED_NOW},
            "p2",
            "org",
            FIXED_NOW,
            EventStatus.PENDING,
        )
        service.pending_events[event.event_id] = event
        events.append(event)
    if processing_path == "batch":
        asyncio.run(service.processor.process_batch(events))
    else:
        for event in events:
            if processing_path == "replay":
                with pytest.raises(ValueError, match="Replay rejected event"):
                    asyncio.run(service.processor.process_replayed_event(event))
            else:
                asyncio.run(service.processor.process_single_event(event))
    assert not service.pending_events
    assert len(service.certifier.certified_events) == 8
    assert service.certifier.get_certification("0") is None
    assert require_event_status(service, "31")["status"] == "rejected"


def test_evicted_certification_uses_persisted_event_status(
    service: OrderingService,
) -> None:
    block = Block(
        0,
        [
            {
                "event_id": "old-event",
                "entity_id": "item",
                "event": "created",
                "timestamp": FIXED_NOW,
            }
        ],
    )
    service.processor.block_manager.commit_block(block)
    service.certifier.certified_events.clear()
    assert require_event_status(service, "old-event")["status"] == "ordered"
    assert service.get_event_status("missing") is None


def test_restart_preserves_durable_rejections_and_recovers_pending_events(service: OrderingService) -> None:
    signer = KeyPair.generate()
    stale_event = {
        "event_id": "stale-event", "entity_id": "item", "event": "created", "timestamp": FIXED_NOW - 301,
    }
    invalid_signature = {
        "event_id": "invalid-signature", "entity_id": "item", "event": "created", "timestamp": FIXED_NOW,
        "sender": signer.public_key, "signature": signer.sign(b"different content"), "details": {"payload": "expected"},
    }
    for event in (stale_event, invalid_signature):
        service.receive_event(event, "p2", "org")
    asyncio.run(service.processor.process_batch([service.event_pool.get_nowait() for _ in range(2)]))
    service.receive_event({**stale_event, "event_id": "durable-pending", "timestamp": FIXED_NOW}, "p2", "org")
    service.shutdown()

    restarted = OrderingService(dict(service.config))
    try:
        asyncio.run(restarted.processor._initialize_service())
        assert restarted.status is OrderingStatus.ACTIVE
        for event in (stale_event, invalid_signature):
            event_id = event["event_id"]
            assert isinstance(event_id, str)
            assert require_event_status(restarted, event_id)["status"] == "rejected"
            assert restarted.storage_handler.storage.get_event_by_id(event_id) is None
            assert restarted.receive_event(event, "p2", "org") == event_id
            with pytest.raises(ValueError, match="already bound"):
                restarted.receive_event({**event, "entity_id": "another-item"}, "p2", "org")
            with pytest.raises(ValueError, match="already rejected"):
                restarted.reconcile_journal_event({**event, "channel_id": "p2"})
        assert restarted.event_pool.empty()
        assert restarted.storage_handler.storage.get_event_by_id("durable-pending") is not None
    finally:
        restarted.shutdown()


def test_acknowledged_event_recovers_once_after_process_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    config = {"db_url": "sqlite:///ordering.db", "chain_name": "p2", "storage_dir": "p2-journal"}
    event = {"event_id": "before-exit", "entity_id": "item", "event": "created", "timestamp": FIXED_NOW}
    result = subprocess.run(
        [sys.executable, "-c", """
import json
import os
import sys

import time

from hierachain.consensus.ordering.service import OrderingService
from hierachain.consensus.ordering.types import OrderingStatus
from tests.support.clock import ManualClock

time.time = ManualClock()

OrderingService._start_processing_thread = lambda self: None
service = OrderingService(json.loads(sys.argv[1]))
service.status = OrderingStatus.ACTIVE
admission = service.receive_event_result(json.loads(sys.argv[2]), "p2", "org")
assert admission.newly_journaled
assert service.storage_handler.storage.get_event_by_id(admission.event_id) is None
os._exit(0)
""", json.dumps(config), json.dumps(event)],
        cwd=tmp_path,
        env={
            **os.environ,
            "PYTHONPATH": str(Path(__file__).resolve().parents[3]),
            "HRC_VALIDATOR_IDENTITY": settings.VALIDATOR_IDENTITY_PATH,
            "HRC_BLOCK_TRUSTED_KEYS_FILE": settings.BLOCK_TRUSTED_KEYS_FILE,
        },
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stderr

    monkeypatch.setattr(OrderingService, "_start_processing_thread", lambda self: None)
    for _ in range(2):
        restarted = OrderingService(config.copy())
        try:
            asyncio.run(restarted.processor._initialize_service())
            assert require_event_status(restarted, event["event_id"])["status"] == "ordered"
            stored = [
                record
                for block in restarted.storage_handler.get_blocks_from_db(0)
                for record in block.to_event_list()
                if record.get("event_id") == event["event_id"]
            ]
            assert len(stored) == 1
        finally:
            restarted.shutdown()


def test_rejection_write_failure_keeps_event_unresolved(
    service: OrderingService, monkeypatch: pytest.MonkeyPatch,
) -> None:
    event_id = service.receive_event(
        {"event_id": "stale-event", "entity_id": "item", "event": "created", "timestamp": FIXED_NOW - 301},
        "p2", "org",
    )
    monkeypatch.setattr(service.rejections.journal, "log_event", lambda _event: False)

    with pytest.raises(RuntimeError, match="Could not persist rejection"):
        asyncio.run(service.processor.process_single_event(service.event_pool.get_nowait()))

    assert service.status is OrderingStatus.MAINTENANCE
    assert require_event_status(service, event_id)["status"] == "processing"
    assert service.metrics.get_stats()["events_rejected"] == 0
    assert not service.rejections.contains(event_id)
    service.event_pool.task_done()
    service.processor._discard_volatile_events()
    assert service.get_event_status(event_id, require_durable_rejection=True) is None


def test_watchdog_rebuilds_from_journal_and_discards_live_queue_and_batch(service: OrderingService) -> None:
    first = {"event_id": "first", "entity_id": "item", "event": "created", "timestamp": FIXED_NOW}
    second = {**first, "event_id": "second"}
    service.receive_event(first, "p2", "org")
    service.receive_event(second, "p2", "org")
    batch: list[PendingEvent] = []
    service.processor.batch_size = 1
    service.processor._drain_event_pool(batch)
    asyncio.run(service.processor.process_single_event(batch[0]))
    assert service.block_builder.current_batch_ids == {"first"}
    assert service.event_pool.qsize() == 1
    service.status = OrderingStatus.MAINTENANCE

    replacement = processor_module.OrderingProcessor(service)
    asyncio.run(replacement._initialize_service())

    assert service.status is OrderingStatus.ACTIVE
    assert service.event_pool.empty()
    assert service.event_pool.unfinished_tasks == 0
    assert not service.pending_events
    assert not service.storage_handler.processed_events
    assert service.storage_handler.get_blocks_from_db(0)[0].to_event_list() == [first, second]


def test_watchdog_retries_identical_block_after_losing_save_confirmation(
    service: OrderingService, monkeypatch: pytest.MonkeyPatch,
) -> None:
    event = {"entity_id": "item", "event": "created", "timestamp": FIXED_NOW}
    event_id = service.receive_event(event, "p2", "org")
    adapter = service.storage_handler.storage
    real_save = adapter.save_block
    attempts: list[dict[str, object]] = []

    def lose_confirmation(block: dict[str, object]) -> bool:
        attempts.append(block)
        if len(attempts) == 2:
            raise OSError("Storage temporarily unavailable")
        assert real_save(block)
        return len(attempts) != 1

    monkeypatch.setattr(adapter, "save_block", lose_confirmation)
    asyncio.run(service.processor.process_single_event(service.event_pool.get_nowait()))
    service.event_pool.task_done()
    with pytest.raises(RuntimeError, match="Storage adapter rejected block"):
        asyncio.run(service.processor.block_manager.check_timeout_block_creation(force=True))

    assert service.blocks_created == 0
    assert service.get_next_block() is None
    with pytest.raises(OSError, match="temporarily unavailable"):
        asyncio.run(processor_module.OrderingProcessor(service)._initialize_service())
    assert service.status is OrderingStatus.MAINTENANCE

    asyncio.run(processor_module.OrderingProcessor(service)._initialize_service())
    published = service.get_next_block()
    assert published is not None and published.hash == attempts[0]["hash"]
    assert published.to_event_list() == [{**event, "event_id": event_id}]
    assert attempts[0] == attempts[1] == attempts[2]
    assert service.get_next_block() is None
    assert service.status is OrderingStatus.ACTIVE
    assert service.blocks_created == 1
    assert len(service.storage_handler.get_blocks_from_db(0)) == 1


@pytest.mark.parametrize("commit_during_retry", [False, True])
def test_generated_event_id_is_deduplicated_across_commit(
    service: OrderingService, monkeypatch: pytest.MonkeyPatch, commit_during_retry: bool,
) -> None:
    event = {"entity_id": "item", "event": "created", "timestamp": FIXED_NOW}

    def commit() -> None:
        asyncio.run(service.processor.process_single_event(service.event_pool.get_nowait()))
        service.event_pool.task_done()
        asyncio.run(service.processor.block_manager.check_timeout_block_creation(force=True))

    if commit_during_retry:
        find = idempotency.is_stored_duplicate

        def lookup_before_first_submission_finishes(
            orderer: OrderingService, event_id: str, channel_id: str, payload: dict[str, object],
        ) -> bool:
            result = find(orderer, event_id, channel_id, payload)
            with monkeypatch.context() as patch:
                patch.setattr(idempotency, "is_stored_duplicate", find)
                assert service.receive_event(event, "p2", "org") == event_id
            commit()
            return result

        monkeypatch.setattr(idempotency, "is_stored_duplicate", lookup_before_first_submission_finishes)
        event_id: str = service.receive_event(event, "p2", "org")
    else:
        event_id = service.receive_event(event, "p2", "org")
        commit()
        assert service.receive_event(event, "p2", "org") == event_id

    assert service.event_pool.empty()
    assert [row["event_id"] for row in service.journal.read_since()[0] if "event_id" in row] == [event_id]
    assert service.storage_handler.get_blocks_from_db(0)[0].to_event_list() == [{**event, "event_id": event_id}]


def test_recovery_uses_original_admission_time_without_a_prior_decision(service: OrderingService) -> None:
    admitted = FIXED_NOW - 1000
    good = {"event_id": "old-good", "entity_id": "item", "event": "created", "timestamp": admitted}
    bad = {**good, "event_id": "old-bad", "timestamp": admitted - 301}
    for event in (bad, good):
        assert service.journal.log_event({**event, "channel_id": "p2", JOURNAL_ADMITTED_AT: admitted})

    asyncio.run(service.processor._initialize_service())

    assert service.status is OrderingStatus.ACTIVE
    assert service.rejections.contains("old-bad", "p2")
    assert service.storage_handler.get_blocks_from_db(0)[0].to_event_list() == [good]


def test_replay_validation_dependency_failure_leaves_event_unresolved(service: OrderingService) -> None:
    service.receive_event({
        "event_id": "dependency-failure", "entity_id": "item", "event": "created", "timestamp": FIXED_NOW,
    }, "p2", "org")

    def unavailable(_event: dict[str, object]) -> bool:
        raise OSError("Dependency unavailable")

    service.add_validation_rule(unavailable)
    with pytest.raises(RuntimeError, match="Journal recovery failed for event dependency-failure"):
        asyncio.run(service.processor._initialize_service())
    assert service.status is OrderingStatus.MAINTENANCE
    assert not service.rejections.contains("dependency-failure")


def test_batch_verifier_failure_does_not_record_a_terminal_rejection(
    service: OrderingService, monkeypatch: pytest.MonkeyPatch,
) -> None:
    signer = KeyPair.generate()
    event_id = service.receive_event({
        "entity_id": "item", "event": "created", "timestamp": FIXED_NOW,
        "sender": signer.public_key, "signature": signer.sign(b"expected"), "details": {"payload": "expected"},
    }, "p2", "org")

    def unavailable(_verification_items: list[dict[str, object]]) -> list[bool]:
        raise OSError("Batch verifier unavailable")

    monkeypatch.setattr(processor_module, "verify_batch_signatures", unavailable)
    asyncio.run(service.processor.process_batch([service.event_pool.get_nowait()]))

    assert require_event_status(service, event_id)["status"] == "certified"
    assert not service.rejections.contains(event_id)


def test_participant_tail_reads_new_markers_and_keeps_pending_on_missing_write(
    service: OrderingService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for index in range(100):
        assert service.journal.log_event(
            {"entity_id": str(index), "event": "seed", "timestamp": FIXED_NOW}
        )
    chain = DomainChain.__new__(DomainChain)
    chain.name = "p2"
    chain.domain_type = "finance"
    chain.lock = threading.RLock()
    chain.pending_events = []
    chain.completed_operations = 0
    chain._pending_operations = {}
    chain.entity_registry = {"item": {"status": "registered"}}
    chain.event_handlers = {}
    chain._domain_projection_healthy = True
    chain._domain_projection_errors = []
    chain._tx_manager = TransactionManager()
    chain._tx_commit_lock = threading.RLock()
    chain._transaction_event_markers = None
    chain.ordering_service = service
    setattr(chain, "start_domain_operation", chain.start_operation)
    setattr(chain, "complete_domain_operation", chain.complete_operation)
    assert chain._load_transaction_event_markers()
    original = service.journal.read_since
    counts: list[int] = []

    def observed(
        cursor: tuple[int, int] | None = None,
    ) -> tuple[list[dict[str, object]], tuple[int, int]]:
        rows, next_cursor = original(cursor)
        counts.append(len(rows))
        return rows, next_cursor

    monkeypatch.setattr(service.journal, "read_since", observed)
    payload = {"entity_id": "item", "operation_type": "transfer", "details": {}}
    for index in range(3):
        tx_id = f"participant-{index}"
        chain._tx_manager.store_pending(tx_id, payload, is_source=True)
        assert not chain.commit_transaction(tx_id)
        assert tx_id in chain.pending_transactions
    assert max(counts) == 2
    assert sum(counts) == 6
    assert len(service.pending_events) == 6
    monkeypatch.setattr(service.journal, "log_event", lambda _row: True)
    chain._tx_manager.store_pending("missing-write", payload, is_source=True)
    assert not chain.commit_transaction("missing-write")
    assert "missing-write" in chain._tx_manager.pending_transactions
    assert "missing-write" not in chain._tx_manager.committed_transactions


def test_builder_poison_event_is_tombstoned_and_skipped_on_replay(
    service: OrderingService, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import Mock

    event_id = service.receive_event(
        {"entity_id": "item", "event": "created", "timestamp": FIXED_NOW},
        "p2", "org",
    )
    pending = service.event_pool.get_nowait()

    def boom(_event: PendingEvent) -> None:
        raise RuntimeError("arrow conversion failed")

    monkeypatch.setattr(service.block_builder, "add_event", boom)
    asyncio.run(service.processor.process_single_event(pending))

    assert pending.status is EventStatus.REJECTED
    records = list(service.journal.replay())
    assert any(
        row.get("event") == REJECTED_EVENT and row.get("entity_id") == event_id
        for row in records
    )

    guard = Mock(side_effect=AssertionError("poison event reached the builder"))
    monkeypatch.setattr(service.block_builder, "add_event", guard)
    restored, skipped = asyncio.run(service.processor.recovery._replay_journal_events())
    guard.assert_not_called()
    assert restored == 0
    assert skipped >= 2
