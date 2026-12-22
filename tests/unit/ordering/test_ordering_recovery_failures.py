"""Fail-closed coverage for nested ordering recovery failures."""

import asyncio
import threading
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from typing import NoReturn, cast

import pytest

import hierachain.consensus.ordering.certifier as certifier_module
from hierachain.adapters.database.sql_types import SQLRow, StoredBlock
from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter
from hierachain.consensus.ordering.block_builder import BlockBuilder
from hierachain.consensus.ordering.certifier import EventCertifier
from hierachain.consensus.ordering.lifecycle import OrderingLifecycleHost
from hierachain.consensus.ordering.metrics import OrderingMetrics
from hierachain.consensus.ordering.processor import OrderingProcessor
from hierachain.consensus.ordering.storage import OrderingStorageHandler
from hierachain.consensus.ordering.types import (
    EventStatus,
    OrderingStatus,
    PendingEvent,
)
from hierachain.core.block import Block
from hierachain.core.block_verifier import sign_block
from hierachain.core.identity_loader import load_node_identity
from hierachain.security.zk_prover import ZKProver
from tests.support.clock import FIXED_NOW


def _make_processor(
    tmp_path: Path,
    journal_events: list[dict[str, object] | None],
    block_size: int = 1,
) -> tuple[SimpleNamespace, OrderingProcessor, OrderingStorageHandler]:
    config = {
        "db_url": f"sqlite:///{tmp_path / 'ordering.db'}",
        "chain_name": "test-chain",
        "batch_size": 1,
        "block_size": block_size,
        "batch_timeout": 0.1,
    }
    storage_handler = OrderingStorageHandler(config)
    identity = load_node_identity()
    assert identity is not None, "Test signer must be configured"
    service = SimpleNamespace(
        _commit_lock=threading.RLock(),
        node_identity=identity,
        should_stop=threading.Event(),
        event_pool=Queue(),
        pending_events={},
        metrics=OrderingMetrics(),
        storage_handler=storage_handler,
        block_builder=BlockBuilder(config),
        certifier=EventCertifier(),
        config=config,
        journal=SimpleNamespace(
            replay=lambda: iter(journal_events),
            log_event=lambda _event: True,
        ),
        commit_queue=Queue(),
        blocks_created=0,
        status=OrderingStatus.MAINTENANCE,
        _unconfirmed_block=None,
        _recovery_blocks=None,
        _bootstrap_blocks=None,
    )
    return service, OrderingProcessor(cast(OrderingLifecycleHost, service)), storage_handler


def _journal_event() -> dict[str, object]:
    return {
        "event_id": "event-1",
        "channel_id": "channel-1",
        "entity_id": "entity-1",
        "event": "created",
        "timestamp": 1.0,
    }


def test_callable_validation_rule_reports_its_class_name() -> None:
    class RejectEvent:
        def __call__(self, _event: dict[str, object]) -> bool:
            return False

    certifier = EventCertifier()
    certifier.add_validation_rule(RejectEvent())
    event = PendingEvent(
        event_id="event-1", event_data=_journal_event(), channel_id="channel-1",
        submitter_org="test-org", received_at=FIXED_NOW, status=EventStatus.PENDING,
    )

    result = certifier.validate(event)

    assert result["valid"] is False
    assert result["validation_errors"] == ["Validation rule failed: RejectEvent"]


def test_save_block_failure_during_replay_keeps_service_in_maintenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, processor, storage_handler = _make_processor(
        tmp_path, [_journal_event()]
    )
    monkeypatch.setattr(storage_handler.storage, "save_block", lambda _data: False)

    with pytest.raises(RuntimeError, match="Journal recovery failed for event event-1") as exc:
        asyncio.run(processor._initialize_service())

    assert isinstance(exc.value.__cause__, RuntimeError)
    assert "Storage adapter rejected block 0" in str(exc.value.__cause__)
    assert service.status is OrderingStatus.MAINTENANCE
    assert service.blocks_created == 0
    assert service.commit_queue.empty()


def test_final_recovery_flush_failure_keeps_service_in_maintenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, processor, storage_handler = _make_processor(
        tmp_path, [_journal_event()], block_size=2
    )
    monkeypatch.setattr(storage_handler.storage, "save_block", lambda _data: False)

    with pytest.raises(RuntimeError, match="Storage adapter rejected block 0"):
        asyncio.run(processor._initialize_service())

    assert service.status is OrderingStatus.MAINTENANCE
    assert service.blocks_created == 0
    assert service.commit_queue.empty()


def test_duplicate_journal_entry_is_replayed_once_before_commit(tmp_path: Path) -> None:
    event = _journal_event()
    service, processor, storage_handler = _make_processor(tmp_path, [event, dict(event)], block_size=10)

    asyncio.run(processor._initialize_service())

    assert service.status is OrderingStatus.ACTIVE
    blocks = storage_handler.get_blocks_from_db(0)
    assert [item["event_id"] for block in blocks for item in block.to_event_list()] == [event["event_id"]]


def test_stale_journal_event_is_persisted_before_service_activates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    event_data = _journal_event()
    event_data["timestamp"] = FIXED_NOW - 301
    service, processor, storage_handler = _make_processor(
        tmp_path, [event_data], block_size=2
    )
    save_observations: list[tuple[OrderingStatus, bool]] = []
    save_block = storage_handler.save_block

    def observe_save(block: Block, chain_name: str | None) -> tuple[int, float]:
        result = save_block(block, chain_name)
        event_persisted = (
            storage_handler.storage.get_event_by_id("event-1") is not None
        )
        save_observations.append((service.status, event_persisted))
        return result

    monkeypatch.setattr(storage_handler, "save_block", observe_save)

    asyncio.run(processor._initialize_service())

    assert save_observations == [(OrderingStatus.MAINTENANCE, True)]
    assert storage_handler.get_latest_block_from_db() is not None
    assert service.status is OrderingStatus.ACTIVE


def test_replay_keeps_uncommitted_events_before_a_committed_block_marker(
    tmp_path: Path,
) -> None:
    committed = _journal_event()
    pending = {**committed, "event_id": "event-2"}
    journal_events: list[dict[str, object] | None] = [
        committed,
        pending,
        {
            "entity_id": "SYSTEM",
            "event": "$SYSTEM_BLOCK_CUT",
            "timestamp": FIXED_NOW,
            "details": {"block_index": 0},
        },
    ]
    service, processor, storage_handler = _make_processor(tmp_path, journal_events, block_size=2)
    processor.block_manager.commit_block(Block(index=0, events=[committed], previous_hash="0"))

    asyncio.run(processor._initialize_service())

    assert service.status is OrderingStatus.ACTIVE
    blocks = storage_handler.get_blocks_from_db(0)
    assert [[event["event_id"] for event in block.to_event_list()] for block in blocks] == [
        ["event-1"], ["event-2"],
    ]


@pytest.mark.parametrize("verified_startup_snapshot", [False, True])
def test_recovery_refuses_journal_content_that_conflicts_with_a_signed_block(
    tmp_path: Path, verified_startup_snapshot: bool,
) -> None:
    committed = {**_journal_event(), "details": {"quantity": 1}}
    changed = {**committed, "details": {"quantity": 2}}
    service, processor, storage_handler = _make_processor(tmp_path, [changed])
    processor.block_manager.commit_block(Block(index=0, events=[committed], previous_hash="0"))
    before = storage_handler.get_blocks_from_db(0)
    if verified_startup_snapshot:
        service._recovery_blocks = before

    with pytest.raises(RuntimeError, match="Journal recovery failed for event event-1") as exc:
        asyncio.run(processor._initialize_service())

    assert str(exc.value.__cause__) == "Ordering journal content conflicts with the stored block"
    assert service.status is OrderingStatus.MAINTENANCE
    assert [block.hash for block in storage_handler.get_blocks_from_db(0)] == [before[0].hash]


def test_database_read_failure_during_replay_keeps_service_in_maintenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, processor, storage_handler = _make_processor(
        tmp_path, [_journal_event()]
    )

    def unavailable_connection() -> NoReturn:
        raise OSError("database unavailable")

    monkeypatch.setattr(
        storage_handler.storage, "_get_connection", unavailable_connection
    )

    with pytest.raises(RuntimeError, match="Journal recovery failed for event event-1") as exc:
        asyncio.run(processor._initialize_service())

    assert isinstance(exc.value.__cause__, OSError)
    assert service.status is OrderingStatus.MAINTENANCE


def test_certification_failure_during_replay_keeps_service_in_maintenance(
    tmp_path: Path,
) -> None:
    service, processor, _storage_handler = _make_processor(
        tmp_path, [_journal_event()]
    )

    def failed_certification(
        _event: PendingEvent, *, allow_stale_timestamp: bool = False
    ) -> dict[str, bool]:
        raise OSError("certifier unavailable")

    service.certifier.validate = failed_certification

    with pytest.raises(RuntimeError, match="Journal recovery failed for event event-1") as exc:
        asyncio.run(processor._initialize_service())

    assert isinstance(exc.value.__cause__, OSError)
    assert service.status is OrderingStatus.MAINTENANCE


def test_rejected_event_during_replay_keeps_service_in_maintenance(
    tmp_path: Path,
) -> None:
    service, processor, storage_handler = _make_processor(
        tmp_path, [_journal_event()]
    )
    service.certifier.validate = lambda *_args, **_kwargs: {
        "valid": False,
        "validation_errors": ["invalid signature"],
    }

    with pytest.raises(
        RuntimeError, match="Journal recovery failed for event event-1"
    ) as exc:
        asyncio.run(processor._initialize_service())

    assert isinstance(exc.value.__cause__, ValueError)
    assert "Replay rejected event event-1" in str(exc.value.__cause__)
    assert service.status is OrderingStatus.MAINTENANCE
    assert storage_handler.storage.get_event_by_id("event-1") is None


def test_get_latest_block_database_failure_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = SQLiteAdapter(str(tmp_path / "ordering.db"))

    def unavailable_connection() -> NoReturn:
        raise OSError("database unavailable")

    monkeypatch.setattr(adapter, "_get_connection", unavailable_connection)

    with pytest.raises(OSError, match="database unavailable"):
        adapter.get_latest_block(chain_name="test-chain")


def test_load_from_db_propagates_failure_on_nonterminal_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _processor, storage_handler = _make_processor(tmp_path, [])
    previous_hash: str = "0"
    for index in range(3):
        block = Block(
            index=index,
            events=[
                {
                    "event_id": f"stored-event-{index}",
                    "entity_id": "entity-1",
                    "event": "created",
                    "timestamp": float(index + 1),
                }
            ],
            previous_hash=previous_hash,
        )
        sign_block(block, service.node_identity.node_id, service.node_identity.signing_keypair)
        storage_handler.save_block(block, "test-chain")
        previous_hash = block.hash
    sqlite_storage = cast(SQLiteAdapter, storage_handler.storage)
    create_block_data = sqlite_storage._create_block_data

    def fail_after_first_block(row: SQLRow, events: list[dict[str, object]]) -> StoredBlock:
        if row["index"] == 1:
            raise OSError("database unavailable at block 1")
        return create_block_data(row, events)

    monkeypatch.setattr(
        storage_handler.storage, "_create_block_data", fail_after_first_block
    )

    with pytest.raises(OSError, match="database unavailable at block 1"):
        storage_handler.get_blocks_from_db(0)


def test_list_chains_returns_sorted_subchain_metadata(tmp_path: Path) -> None:
    _service, _processor, storage_handler = _make_processor(tmp_path, [])
    with cast(SQLiteAdapter, storage_handler.storage)._get_connection() as conn:
        conn.cursor().executemany(
            "INSERT INTO chains (name, chain_type, domain_type, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                ("z-chain", "sub", "retail", 1.0, 1.0),
                ("a-chain", "sub", "finance", 1.0, 1.0),
                ("main-chain", "main", None, 1.0, 1.0),
            ],
        )
        conn.commit()

    assert storage_handler.storage.list_chains() == [
        {"name": "a-chain", "chain_type": "sub", "domain_type": "finance"},
        {"name": "z-chain", "chain_type": "sub", "domain_type": "retail"},
    ]


def test_list_chains_database_failure_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = SQLiteAdapter(str(tmp_path / "ordering.db"))

    def unavailable_connection() -> NoReturn:
        raise OSError("database unavailable")

    monkeypatch.setattr(adapter, "_get_connection", unavailable_connection)

    with pytest.raises(OSError, match="database unavailable"):
        adapter.list_chains()


def test_runtime_processing_failure_stops_without_retrying(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, processor, storage_handler = _make_processor(tmp_path, [])
    event_data = _journal_event()
    event_data["timestamp"] = FIXED_NOW
    pending_event = PendingEvent(
        event_id="event-1",
        event_data=event_data,
        channel_id="channel-1",
        submitter_org="test",
        received_at=FIXED_NOW,
        status=EventStatus.PENDING,
        admitted_at=FIXED_NOW,
    )
    initialize = processor._initialize_service

    async def initialize_with_runtime_event() -> None:
        await initialize()
        service.event_pool.put(pending_event)

    monkeypatch.setattr(processor, "_initialize_service", initialize_with_runtime_event)
    failed_saves = 0

    def reject_save(_data: dict[str, object]) -> bool:
        nonlocal failed_saves
        failed_saves += 1
        return False

    monkeypatch.setattr(storage_handler.storage, "save_block", reject_save)

    with pytest.raises(RuntimeError, match="Storage adapter rejected block"):
        asyncio.run(processor.run_async())

    assert failed_saves == 1
    assert service.status is OrderingStatus.MAINTENANCE


def test_null_journal_entry_fails_closed(tmp_path: Path) -> None:
    service, processor, _storage_handler = _make_processor(tmp_path, [None])

    with pytest.raises(RuntimeError, match="Journal recovery failed for event unknown") as exc:
        asyncio.run(processor._initialize_service())

    assert isinstance(exc.value.__cause__, ValueError)
    assert service.status is OrderingStatus.MAINTENANCE


def test_runtime_stale_event_is_rejected(tmp_path: Path) -> None:
    service, processor, storage_handler = _make_processor(tmp_path, [])
    service.rejections = SimpleNamespace(record=lambda _event: None)
    event_data = _journal_event()
    event_data["timestamp"] = FIXED_NOW - 301
    pending_event = PendingEvent(
        event_id="event-1",
        event_data=event_data,
        channel_id="channel-1",
        submitter_org="client",
        received_at=FIXED_NOW,
        status=EventStatus.PENDING,
        admitted_at=FIXED_NOW,
    )
    service.status = OrderingStatus.ACTIVE

    asyncio.run(processor.process_single_event(pending_event))

    assert pending_event.status is EventStatus.REJECTED
    assert service.status is OrderingStatus.ACTIVE
    assert storage_handler.storage.get_event_by_id("event-1") is None


def test_replay_timestamp_override_still_rejects_future_and_nonfinite_values() -> None:
    for index, timestamp in enumerate((FIXED_NOW + 301, float("inf"), float("nan"))):
        event_data = _journal_event()
        event_data["event_id"] = f"event-{index}"
        event_data["timestamp"] = timestamp
        pending_event = PendingEvent(
            event_id=event_data["event_id"],
            event_data=event_data,
            channel_id="channel-1",
            submitter_org="recovery",
            received_at=FIXED_NOW,
            status=EventStatus.PENDING,
            admitted_at=FIXED_NOW,
        )

        result = EventCertifier().validate(
            pending_event, allow_stale_timestamp=True
        )

        assert result["valid"] is False


def test_stale_replay_still_runs_signature_and_optional_zk_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    event_data = _journal_event()
    event_data.update(
        {
            "timestamp": FIXED_NOW - 301,
            "sender": "public-key",
            "signature": "signature",
            "details": {"payload": "signed-payload"},
            "zk_proof": "proof",
        }
    )
    pending_event = PendingEvent(
        event_id="event-1",
        event_data=event_data,
        channel_id="channel-1",
        submitter_org="recovery",
        received_at=FIXED_NOW,
        status=EventStatus.PENDING,
        admitted_at=FIXED_NOW,
    )
    checks: list[str] = []

    def check_signature(_event: PendingEvent, _certification: dict[str, object]) -> None:
        checks.append("signature")

    def check_zk_proof(_event: PendingEvent, *_args: object) -> bool:
        checks.append("zk")
        return False

    monkeypatch.setattr(certifier_module, "verify_event_signature", check_signature)
    monkeypatch.setattr(certifier_module, "_verify_zk_proof", check_zk_proof)
    monkeypatch.setattr(certifier_module.settings, "ENABLE_ZK_PROOFS", True)
    monkeypatch.setattr(
        certifier_module.settings, "ZK_PROOF_REQUIRED_FOR_MAINCHAIN", True
    )

    result = EventCertifier().validate(
        pending_event, allow_stale_timestamp=True
    )

    assert checks == ["signature", "zk"]
    assert result["valid"] is False
    assert result["zk_verified"] is False
    assert result["validation_errors"] == ["ZK proof verification failed"]


@pytest.mark.parametrize(("required_on_main_chain", "proof_status", "verified"), [
    (False, "missing", False),
    (True, "missing", False),
    (True, "invalid", False),
    (True, "valid", True),
])
def test_ordering_reports_actual_zk_verification(
    monkeypatch: pytest.MonkeyPatch, required_on_main_chain: bool, proof_status: str, verified: bool,
) -> None:
    monkeypatch.setattr(certifier_module.settings, "ENABLE_ZK_PROOFS", True)
    monkeypatch.setattr(certifier_module.settings, "ZK_PROOF_REQUIRED_FOR_MAINCHAIN", required_on_main_chain)
    monkeypatch.setattr(certifier_module.settings, "ZK_MODE", "mock")

    now = FIXED_NOW
    event_data = _journal_event()
    event_data["timestamp"] = now
    if proof_status != "missing":
        event_data["details"] = {"previous_state": "a" * 64, "current_state": "b" * 64, "block_index": 1}
        if proof_status == "valid":
            proof = ZKProver(mode="mock").generate_proof_bytes("a" * 64, "b" * 64, 1)
            event_data["zk_proof"] = proof.hex()
        else:
            event_data["zk_proof"] = "00"

    event = PendingEvent(
        event_id="event-1", event_data=event_data, channel_id="channel-1", submitter_org="test-org",
        received_at=now, status=EventStatus.PENDING,
        admitted_at=now,
    )

    result = EventCertifier().validate(event)

    assert result["zk_verified"] is verified
    expected_valid = verified or proof_status == "missing"
    assert result["valid"] is expected_valid
    if not expected_valid:
        assert "ZK proof verification failed" in result["validation_errors"]
