"""Focused regression coverage for durable cross-chain 2PC recovery."""

import copy
import threading
from collections.abc import Iterator, Mapping
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from typing import Never, Protocol, cast

import pytest

from hierachain.config.settings import settings
from hierachain.consensus.ordering.service import OrderingService
from hierachain.consensus.ordering.types import JOURNAL_ADMITTED_AT, OrderingStatus
from hierachain.core.identity_loader import NodeIdentity
from hierachain.domains.chains.domain_chain import DomainChain
from hierachain.domains.chains.tx_manager import TransactionManager
from hierachain.hierarchical.hierarchy_manager.base import HierarchyManager
from hierachain.hierarchical.transaction_manager import CrossChainTransactionManager, TransactionParticipant
from hierachain.hierarchical.types import CrossChainTransaction, TransactionState


class _MemoryJournal:
    def __init__(self) -> None:
        self.records: list[dict[str, object]] = []
        self.fail_before: set[str] = set()
        self.fail_after: set[str] = set()

    def log_event(self, record: Mapping[str, object]) -> bool:
        phase = record["phase"]
        assert isinstance(phase, str)
        if phase in self.fail_before:
            return False
        self.records.append(copy.deepcopy(dict(record)))
        return phase not in self.fail_after

    def replay(self) -> Iterator[dict[str, object]]:
        yield from self.records

    def close(self) -> None:
        pass


class _Participant:
    def __init__(self, name: str, journal: _MemoryJournal) -> None:
        self.name: str = name
        self.journal: _MemoryJournal = journal
        self.prepared: set[str] = set()
        self.committed: set[str] = set()
        self.prepare_result: bool = True
        self.commit_results: list[bool] = []
        self.rollback_results: list[bool] = []
        self.commit_calls: list[str] = []
        self.rollback_calls: list[str] = []

    def prepare_transaction(self, tx_id: str, payload: dict[str, object], is_source: bool) -> bool:
        if self.prepare_result:
            self.prepared.add(tx_id)
        return self.prepare_result

    def recover_committed_transaction(
        self, tx_id: str, payload: dict[str, object], is_source: bool
    ) -> bool:
        self.prepared.add(tx_id)
        return True

    def commit_transaction(self, tx_id: str) -> bool:
        assert any(record["phase"] == "commit" for record in self.journal.records)
        self.commit_calls.append(tx_id)
        if self.commit_results and not self.commit_results.pop(0):
            return False
        self.committed.add(tx_id)
        return True

    def rollback_transaction(self, tx_id: str) -> bool:
        self.rollback_calls.append(tx_id)
        result = self.rollback_results.pop(0) if self.rollback_results else True
        if result:
            self.prepared.discard(tx_id)
        return result


class _NamedParticipant(TransactionParticipant, Protocol):
    name: str


class _Hierarchy:
    def __init__(self, source: _NamedParticipant, destination: _NamedParticipant) -> None:
        self.chains: dict[str, _NamedParticipant] = {source.name: source, destination.name: destination}

    def get_sub_chain(self, name: str) -> _NamedParticipant | None:
        return self.chains.get(name)


def _manager(
    journal: _MemoryJournal, source: _NamedParticipant, destination: _NamedParticipant
) -> CrossChainTransactionManager:
    return CrossChainTransactionManager(_Hierarchy(source, destination), journal=journal)


def _require_transaction(manager: CrossChainTransactionManager, tx_id: str) -> CrossChainTransaction:
    transaction = manager.get_transaction(tx_id)
    assert transaction is not None
    return transaction


def _payload() -> dict[str, object]:
    return {"entity_id": "asset-1", "operation_type": "transfer", "details": {}}


def test_commit_decision_is_durable_before_any_participant_commit() -> None:
    journal = _MemoryJournal()
    source = _Participant("source", journal)
    destination = _Participant("destination", journal)
    manager = _manager(journal, source, destination)

    tx_id = manager.initiate_transaction("source", "destination", _payload())

    assert [record["phase"] for record in journal.records] == [
        "begin", "prepared", "commit", "committed"
    ]
    assert source.commit_calls == [tx_id]
    assert destination.commit_calls == [tx_id]
    assert _require_transaction(manager, tx_id).state is TransactionState.COMMITTED


def test_pending_commit_recovers_without_chain_registration() -> None:
    reconciled = threading.Event()

    class ObservedJournal(_MemoryJournal):
        def log_event(self, record: Mapping[str, object]) -> bool:
            saved = super().log_event(record)
            if saved and record["phase"] == "committed":
                reconciled.set()
            return saved

    journal = ObservedJournal()
    source = _Participant("source", journal)
    destination = _Participant("destination", journal)
    destination.commit_results = [False, True]
    manager = _manager(journal, source, destination)
    manager.enable_recovery()
    try:
        tx_id = manager.initiate_transaction("source", "destination", _payload())
        assert _require_transaction(manager, tx_id).state is TransactionState.IN_DOUBT
        assert reconciled.wait(5)
        assert _require_transaction(manager, tx_id).state is TransactionState.COMMITTED
        assert tx_id in source.committed and tx_id in destination.committed
    finally:
        manager.close()


def test_retry_pending_skips_transaction_owned_by_initial_prepare() -> None:
    prepare_entered = threading.Event()
    release_prepare = threading.Event()

    class PausingParticipant(_Participant):
        def prepare_transaction(self, tx_id: str, payload: dict[str, object], is_source: bool) -> bool:
            prepare_entered.set()
            if not release_prepare.wait(timeout=5):
                raise TimeoutError("prepare barrier was not released")
            return super().prepare_transaction(tx_id, payload, is_source)

    journal = _MemoryJournal()
    source = PausingParticipant("source", journal)
    destination = _Participant("destination", journal)
    manager = _manager(journal, source, destination)
    initiated: list[str] = []
    worker = threading.Thread(
        target=lambda: initiated.append(
            manager.initiate_transaction("source", "destination", _payload())
        )
    )
    worker.start()
    try:
        assert prepare_entered.wait(timeout=5)
        tx_id = next(iter(manager.transactions))

        manager.retry_pending()
        manager.retry_pending()

        assert [record["phase"] for record in journal.records] == ["begin"]
        assert source.rollback_calls == []
        assert destination.rollback_calls == []
    finally:
        release_prepare.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert initiated == [tx_id]
    assert [record["phase"] for record in journal.records] == [
        "begin", "prepared", "commit", "committed"
    ]
    assert source.rollback_calls == []
    assert destination.rollback_calls == []
    assert source.commit_calls == [tx_id]
    assert destination.commit_calls == [tx_id]

    manager.retry_pending()
    assert source.rollback_calls == []
    assert destination.rollback_calls == []
    assert source.commit_calls == [tx_id]
    assert destination.commit_calls == [tx_id]


def test_coordinator_does_not_commit_on_unreadable_journal_ack() -> None:
    class FalseAckJournal(_MemoryJournal):
        def log_event(self, record: Mapping[str, object]) -> bool:
            if record["phase"] == "commit":
                return True
            return super().log_event(record)

    journal = FalseAckJournal()
    source = _Participant("source", journal)
    destination = _Participant("destination", journal)
    manager = _manager(journal, source, destination)

    tx_id = manager.initiate_transaction("source", "destination", _payload())

    assert _require_transaction(manager, tx_id).state is TransactionState.IN_DOUBT
    assert source.commit_calls == []
    assert destination.commit_calls == []


def test_terminal_state_waits_for_durable_readback() -> None:
    journal = _MemoryJournal()
    journal.fail_before.add("committed")
    source = _Participant("source", journal)
    destination = _Participant("destination", journal)
    manager = _manager(journal, source, destination)

    tx_id = manager.initiate_transaction("source", "destination", _payload())
    assert _require_transaction(manager, tx_id).state is TransactionState.IN_DOUBT
    assert tx_id in source.committed and tx_id in destination.committed

    journal.fail_before.clear()
    manager.retry_pending()
    assert _require_transaction(manager, tx_id).state is TransactionState.COMMITTED
    assert journal.records[-1]["blocks_confirmed"] is True


def test_retry_uses_the_frozen_commit_payload() -> None:
    journal = _MemoryJournal()
    source = _Participant("source", journal)
    destination = _Participant("destination", journal)
    recovered_inputs: list[dict[str, object]] = []
    recover = destination.recover_committed_transaction

    def observe_recovery(tx_id: str, payload: dict[str, object], is_source: bool) -> bool:
        recovered_inputs.append(copy.deepcopy(payload))
        return recover(tx_id, payload, is_source)

    setattr(destination, "recover_committed_transaction", observe_recovery)
    destination.commit_results = [False, True]
    manager = _manager(journal, source, destination)
    payload = {**_payload(), "details": {"quantity": 3}}
    original = copy.deepcopy(payload)
    tx_id = manager.initiate_transaction("source", "destination", payload)

    payload["details"]["quantity"] = 900
    recovered_details = _require_transaction(manager, tx_id).payload["details"]
    assert isinstance(recovered_details, dict)
    recovered_details["quantity"] = 1000
    manager.retry_pending()

    assert recovered_inputs == [original]
    assert _require_transaction(manager, tx_id).state is TransactionState.COMMITTED
    assert journal.records[-1]["payload"] == original


def test_rollback_is_published_only_after_terminal_readback() -> None:
    journal = _MemoryJournal()
    source = _Participant("source", journal)
    destination = _Participant("destination", journal)
    destination.prepare_result = False
    manager = _manager(journal, source, destination)
    log = journal.log_event
    observations: list[TransactionState] = []

    def fail_first_terminal_write(record: Mapping[str, object]) -> bool:
        if record["phase"] == "rolled_back":
            tx_id = record["tx_id"]
            assert isinstance(tx_id, str)
            observations.append(_require_transaction(manager, tx_id).state)
            if len(observations) == 1:
                return False
        return log(record)

    setattr(journal, "log_event", fail_first_terminal_write)
    tx_id = manager.initiate_transaction("source", "destination", _payload())
    assert observations == [TransactionState.IN_DOUBT]
    assert _require_transaction(manager, tx_id).state is TransactionState.IN_DOUBT

    manager.retry_pending()
    assert observations == [TransactionState.IN_DOUBT, TransactionState.IN_DOUBT]
    assert journal.records[-1]["phase"] == "rolled_back"
    assert _require_transaction(manager, tx_id).state is TransactionState.ROLLED_BACK


def test_legacy_committed_record_is_rechecked_after_restart() -> None:
    journal = _MemoryJournal()
    source = _Participant("source", journal)
    destination = _Participant("destination", journal)
    manager = _manager(journal, source, destination)
    tx_id = manager.initiate_transaction("source", "destination", _payload())
    del journal.records[-1]["blocks_confirmed"]
    destination.commit_results = [False]
    recovered = _manager(journal, source, destination)

    assert _require_transaction(recovered, tx_id).state is TransactionState.IN_DOUBT
    recovered.retry_pending()
    assert _require_transaction(recovered, tx_id).state is TransactionState.IN_DOUBT

    recovered.retry_pending()
    assert _require_transaction(recovered, tx_id).state is TransactionState.COMMITTED
    assert journal.records[-1]["blocks_confirmed"] is True


def test_prepare_failure_requires_both_rollback_acknowledgments() -> None:
    journal = _MemoryJournal()
    source = _Participant("source", journal)
    destination = _Participant("destination", journal)
    destination.prepare_result = False
    source.rollback_results = [False, True]
    manager = _manager(journal, source, destination)

    tx_id = manager.initiate_transaction("source", "destination", _payload())

    assert _require_transaction(manager, tx_id).state is TransactionState.IN_DOUBT
    assert source.rollback_calls == [tx_id]
    assert destination.rollback_calls == [tx_id]
    assert not any(record["phase"] == "commit" for record in journal.records)

    manager.retry_pending()

    assert _require_transaction(manager, tx_id).state is TransactionState.ROLLED_BACK
    assert source.rollback_calls == [tx_id, tx_id]
    assert destination.rollback_calls == [tx_id, tx_id]


def test_failed_commit_retries_forward_without_rollback() -> None:
    journal = _MemoryJournal()
    source = _Participant("source", journal)
    destination = _Participant("destination", journal)
    destination.commit_results = [False, True]
    manager = _manager(journal, source, destination)

    tx_id = manager.initiate_transaction("source", "destination", _payload())

    assert _require_transaction(manager, tx_id).state is TransactionState.IN_DOUBT
    assert source.rollback_calls == []
    assert destination.rollback_calls == []
    assert manager.requires_2pc_participant("source")
    assert manager.requires_2pc_participant("destination")
    assert not manager.requires_2pc_participant("other")
    transaction = manager.get_transaction(tx_id)
    assert transaction is not None
    assert not manager._abort_before_decision(transaction, source, destination)
    assert source.rollback_calls == []
    assert destination.rollback_calls == []

    manager.retry_pending()

    assert _require_transaction(manager, tx_id).state is TransactionState.COMMITTED
    assert len(source.commit_calls) == 2
    assert len(destination.commit_calls) == 2
    assert source.rollback_calls == []
    assert destination.rollback_calls == []
    assert not manager.requires_2pc_participant("source")


def test_restart_replays_durable_commit_forward() -> None:
    journal = _MemoryJournal()
    source = _Participant("source", journal)
    destination = _Participant("destination", journal)
    destination.commit_results = [False]
    first_manager = _manager(journal, source, destination)
    tx_id = first_manager.initiate_transaction("source", "destination", _payload())

    restored_source = _Participant("source", journal)
    restored_destination = _Participant("destination", journal)
    restored_hierarchy = _Hierarchy(restored_source, restored_destination)
    restored_manager = CrossChainTransactionManager(restored_hierarchy, journal=journal)
    assert _require_transaction(restored_manager, tx_id).state is TransactionState.IN_DOUBT

    restored_hierarchy.chains.pop("destination")
    restored_manager.retry_pending()
    assert restored_source.commit_calls == []
    assert restored_destination.commit_calls == []

    restored_hierarchy.chains["destination"] = restored_destination
    restored_manager.retry_pending()

    assert _require_transaction(restored_manager, tx_id).state is TransactionState.COMMITTED
    assert restored_source.commit_calls == [tx_id]
    assert restored_destination.commit_calls == [tx_id]
    assert restored_source.rollback_calls == []
    assert restored_destination.rollback_calls == []


def test_ambiguous_commit_journal_write_is_resolved_before_action() -> None:
    journal = _MemoryJournal()
    source = _Participant("source", journal)
    destination = _Participant("destination", journal)
    journal.fail_after.add("commit")
    manager = _manager(journal, source, destination)

    tx_id = manager.initiate_transaction("source", "destination", _payload())

    assert _require_transaction(manager, tx_id).state is TransactionState.IN_DOUBT
    assert source.commit_calls == []
    assert destination.commit_calls == []
    assert source.rollback_calls == []
    assert destination.rollback_calls == []

    manager.retry_pending()

    assert _require_transaction(manager, tx_id).state is TransactionState.COMMITTED


class _EventJournal:
    def __init__(self, records: list[dict[str, object]] | None = None) -> None:
        self.records: list[dict[str, object]] = records or []

    def replay(self) -> Iterator[dict[str, object]]:
        yield from self.records


def test_participant_retry_skips_already_journaled_start_event() -> None:
    tx_id = "tx-1"
    event_journal = _EventJournal([{
        "event_id": "evt-start",
        "channel_id": "test-chain",
        "transaction_id": tx_id,
        "transaction_step": "start",
    }])
    chain = DomainChain.__new__(DomainChain)
    chain.name = "test-chain"
    chain.ordering_service = cast(OrderingService, SimpleNamespace(
        journal=event_journal,
        reconcile_journal_event=lambda event: event["event_id"],
    ))
    chain._transaction_event_markers = None
    starts: list[str] = []
    completions: list[str] = []

    def start(_entity_id: str, _operation_type: str, _details: object, transaction_id: str) -> bool:
        starts.append(transaction_id)
        event_journal.records.append({
            "event_id": "evt-new-start",
            "channel_id": "test-chain",
            "transaction_id": transaction_id,
            "transaction_step": "start",
        })
        return True

    def complete(_entity_id: str, _operation_type: str, _result: object, transaction_id: str) -> bool:
        completions.append(transaction_id)
        event_journal.records.append({
            "event_id": "evt-new-complete",
            "channel_id": "test-chain",
            "transaction_id": transaction_id,
            "transaction_step": "complete",
        })
        return True

    setattr(chain, "start_domain_operation", start)
    setattr(chain, "complete_domain_operation", complete)
    pending = {"payload": _payload()}

    assert chain._execute_commit(tx_id, pending)
    assert starts == []
    assert completions == [tx_id]

    assert chain._execute_commit(tx_id, pending)
    assert starts == []
    assert completions == [tx_id]


def test_durable_commit_recovery_finishes_start_only_marker_without_validation() -> None:
    tx_id = "tx-start-only"
    event_journal = _EventJournal([{
        "event_id": "evt-start-only",
        "channel_id": "test-chain",
        "transaction_id": tx_id,
        "transaction_step": "start",
    }])
    chain = DomainChain.__new__(DomainChain)
    chain.name = "test-chain"
    chain.entity_registry = {}
    chain._tx_manager = TransactionManager()
    chain._tx_commit_lock = threading.RLock()
    chain.ordering_service = cast(OrderingService, SimpleNamespace(
        journal=event_journal,
        reconcile_journal_event=lambda event: event["event_id"],
        is_journal_event_ordered=lambda _event: True,
    ))
    chain._transaction_event_markers = None

    def reject_validation(*_args: object, **_kwargs: object) -> Never:
        raise AssertionError("durable COMMIT recovery must not rerun business validation")

    setattr(chain, "start_domain_operation", reject_validation)
    setattr(chain, "complete_domain_operation", reject_validation)

    def start(_entity_id: str, _operation_type: str, _details: object, transaction_id: str) -> bool:
        event_journal.records.append({
            "event_id": "evt-start-only",
            "channel_id": "test-chain",
            "transaction_id": transaction_id,
            "transaction_step": "start",
        })
        return True

    def complete(_entity_id: str, _operation_type: str, _result: object, transaction_id: str) -> bool:
        event_journal.records.append({
            "event_id": "evt-complete-only",
            "channel_id": "test-chain",
            "transaction_id": transaction_id,
            "transaction_step": "complete",
        })
        return True

    setattr(chain, "start_operation", start)
    setattr(chain, "complete_operation", complete)

    assert chain.recover_committed_transaction(tx_id, _payload())
    assert chain.commit_transaction(tx_id)
    assert [
        row["transaction_step"]
        for row in event_journal.records
        if row.get("transaction_id") == tx_id
    ] == ["start", "complete"]


def test_ambiguous_event_append_is_reconciled_once_without_duplicate_journal_row() -> None:
    class _AmbiguousJournal(_EventJournal):
        def __init__(self) -> None:
            super().__init__()
            self.fail_after_first_append: bool = True

        def log_event(self, event: Mapping[str, object]) -> bool:
            self.records.append(dict(event))
            if self.fail_after_first_append:
                self.fail_after_first_append = False
                raise OSError("write raised after the event was persisted")
            return True

    journal = _AmbiguousJournal()
    service = OrderingService.__new__(OrderingService)
    service._commit_lock = threading.RLock()
    service.enqueue_timeout = 1.0
    service.should_stop = threading.Event()
    service.status = OrderingStatus.ACTIVE
    service.config = {"chain_name": "test-chain"}
    setattr(service, "metrics", SimpleNamespace(record_received=lambda: None))
    service.pending_events = {}
    service.admitting_events = {}
    service.event_pool = Queue()
    setattr(service, "journal", journal)
    fake_storage = SimpleNamespace(
        storage=SimpleNamespace(get_event_by_id=lambda _event_id, **_scope: None),
        processed_events={},
        last_block=None,
        chain_name="test-chain",
        may_have_ordered_event=lambda _event_id: True,
    )
    setattr(service, "storage_handler", fake_storage)
    setattr(service, "block_builder", SimpleNamespace(current_batch_ids=set()))

    tx_id = "tx-ambiguous-event"
    chain = DomainChain.__new__(DomainChain)
    chain.name = "test-chain"
    chain.domain_type = "finance"
    chain.lock = threading.RLock()
    chain.pending_events = []
    chain.completed_operations = 0
    chain.entity_registry = {"asset-1": {"status": "registered"}}
    chain.event_handlers = {}
    chain._domain_projection_healthy = True
    chain._domain_projection_errors = []
    chain._tx_manager = TransactionManager()
    chain._tx_commit_lock = threading.RLock()
    chain._transaction_event_markers = None
    chain.ordering_service = service
    chain._tx_manager.store_pending(tx_id, _payload(), is_source=True)
    setattr(
        chain, "start_domain_operation",
        lambda entity_id, operation_type, details, transaction_id: chain.start_operation(
            entity_id, operation_type, details, transaction_id=transaction_id,
        ),
    )
    setattr(
        chain, "complete_domain_operation",
        lambda entity_id, operation_type, result, transaction_id: chain.complete_operation(
            entity_id, operation_type, result, transaction_id=transaction_id,
        ),
    )

    assert chain.commit_transaction(tx_id) is False
    assert len(journal.records) == 1
    assert service.pending_events == {}
    assert service.event_pool.empty()
    assert chain._transaction_event_markers is None

    assert chain.commit_transaction(tx_id) is False
    start_record = next(
        record
        for record in journal.records
        if record.get("transaction_step") == "start"
    )
    assert sum(
        record.get("transaction_step") == "start" for record in journal.records
    ) == 1
    assert service.event_pool.qsize() == 2

    queued = list(service.event_pool.queue)
    queued_start, queued_complete = queued
    assert queued_start.event_id == start_record["event_id"]
    assert queued_start.channel_id == start_record["channel_id"]
    assert queued_start.admitted_at == start_record[JOURNAL_ADMITTED_AT]
    assert queued_start.event_data == {
        key: value for key, value in start_record.items() if key not in {"channel_id", JOURNAL_ADMITTED_AT}
    }
    assert queued_complete.event_data["transaction_step"] == "complete"

    assert service.reconcile_journal_event(start_record) == start_record["event_id"]
    assert chain.commit_transaction(tx_id) is False
    assert service.event_pool.qsize() == 2
    assert sum(
        record.get("transaction_step") == "start" for record in journal.records
    ) == 1

    stored_record = {
        **start_record,
        "event_id": "evt-already-stored",
        "transaction_id": "tx-already-stored",
    }
    journal.records.append(stored_record)
    def get_event_by_id(event_id: str, **_scope: object) -> dict[str, object] | None:
        if event_id != "evt-already-stored":
            return None
        return {
            "event_id": event_id,
            "chain_name": "test-chain",
            "data": stored_record,
        }
    fake_storage.storage.get_event_by_id = get_event_by_id
    assert service.reconcile_journal_event(stored_record) == "evt-already-stored"
    assert service.event_pool.qsize() == 2
    assert service.is_journal_event_ordered(stored_record)


def test_transaction_event_markers_round_trip_as_top_level_journal_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hierachain.journal.journal import TransactionJournal

    monkeypatch.chdir(tmp_path)
    journal = TransactionJournal(storage_dir="ordering", active_log_name="events.arrow")
    assert journal.log_event({
        "entity_id": "asset-1",
        "event": "operation_start",
        "timestamp": 1.0,
        "transaction_id": "tx-roundtrip",
        "transaction_step": "start",
    })

    replayed = list(journal.replay())
    journal.close()

    assert replayed[0]["transaction_id"] == "tx-roundtrip"
    assert replayed[0]["transaction_step"] == "start"


def test_participant_keeps_prepared_payload_until_both_events_are_ordered() -> None:
    tx_id = "tx-2"
    chain = DomainChain.__new__(DomainChain)
    chain._tx_manager = TransactionManager()
    chain._tx_commit_lock = threading.RLock()
    chain._transaction_event_markers = {}
    chain.name = "source"
    event_journal = _EventJournal()
    ordered: set[str] = set()
    chain.ordering_service = cast(OrderingService, SimpleNamespace(
        journal=event_journal,
        reconcile_journal_event=lambda event: event["event_id"],
        is_journal_event_ordered=lambda event: event["event_id"] in ordered,
    ))
    chain._tx_manager.store_pending(tx_id, _payload(), is_source=True)

    def execute(_tx_id: str, _pending: Mapping[str, object], **_kwargs: object) -> bool:
        if not event_journal.records:
            event_journal.records.extend(
                {
                    "event_id": f"evt-{step}",
                    "channel_id": chain.name,
                    "transaction_id": tx_id,
                    "transaction_step": step,
                }
                for step in ("start", "complete")
            )
        return True

    setattr(chain, "_execute_commit", execute)

    assert chain.commit_transaction(tx_id) is False
    assert tx_id in chain.pending_transactions
    ordered.add("evt-start")
    assert chain.commit_transaction(tx_id) is False
    assert tx_id in chain.pending_transactions
    ordered.add("evt-complete")
    assert chain.commit_transaction(tx_id) is True
    assert tx_id not in chain.pending_transactions
    assert chain.commit_transaction(tx_id) is True


def test_participant_keeps_pending_when_ordering_ack_has_no_durable_events() -> None:
    tx_id = "tx-false-ack"
    chain = DomainChain.__new__(DomainChain)
    chain.name = "source"
    chain._tx_manager = TransactionManager()
    chain._tx_commit_lock = threading.RLock()
    chain._transaction_event_markers = None
    chain.ordering_service = cast(OrderingService, SimpleNamespace(journal=_EventJournal()))
    chain._tx_manager.store_pending(tx_id, _payload(), is_source=True)
    setattr(chain, "_execute_commit", lambda _tx_id, _pending, **_kwargs: True)

    assert chain.commit_transaction(tx_id) is False
    assert tx_id in chain.pending_transactions
    assert tx_id not in chain._tx_manager.committed_transactions


def test_restart_finishes_prepared_decision_without_duplicate_events() -> None:
    coordinator_journal = _MemoryJournal()
    source_events = _EventJournal()
    destination_events = _EventJournal()

    def participant(name: str, event_journal: _EventJournal, fail_complete: bool = False) -> _NamedParticipant:
        chain = DomainChain.__new__(DomainChain)
        chain.name = name
        chain._tx_manager = TransactionManager()
        chain._tx_commit_lock = threading.RLock()
        chain._transaction_event_markers = None
        chain.ordering_service = cast(OrderingService, SimpleNamespace(
            journal=event_journal,
            reconcile_journal_event=lambda event: event["event_id"],
            is_journal_event_ordered=lambda _event: True,
        ))
        fail_next_complete = [fail_complete]

        def start(_entity_id: str, _operation_type: str, _details: object, transaction_id: str) -> bool:
            event_journal.records.append({
                "event_id": f"evt-{transaction_id}-start",
                "channel_id": name,
                "transaction_id": transaction_id,
                "transaction_step": "start",
            })
            return True

        def complete(_entity_id: str, _operation_type: str, _result: object, transaction_id: str) -> bool:
            if fail_next_complete[0]:
                fail_next_complete[0] = False
                return False
            event_journal.records.append({
                "event_id": f"evt-{transaction_id}-complete",
                "channel_id": name,
                "transaction_id": transaction_id,
                "transaction_step": "complete",
            })
            return True

        setattr(chain, "start_domain_operation", start)
        setattr(chain, "complete_domain_operation", complete)
        setattr(chain, "start_operation", start)
        setattr(chain, "complete_operation", complete)

        class _Adapter:
            def __init__(self) -> None:
                self.name: str = name

            def prepare_transaction(self, tx_id: str, payload: dict[str, object], is_source: bool) -> bool:
                if tx_id not in chain._tx_manager.pending_transactions:
                    chain._tx_manager.store_pending(tx_id, payload, is_source)
                return True

            def recover_committed_transaction(self, tx_id: str, payload: dict[str, object], is_source: bool) -> bool:
                return chain.recover_committed_transaction(
                    tx_id, payload, is_source=is_source
                )

            def commit_transaction(self, tx_id: str) -> bool:
                return chain.commit_transaction(tx_id)

            def rollback_transaction(self, tx_id: str) -> bool:
                return chain.rollback_transaction(tx_id)

        return _Adapter()

    source = participant("source", source_events)
    destination = participant("destination", destination_events, fail_complete=True)
    manager = _manager(coordinator_journal, source, destination)
    tx_id = manager.initiate_transaction("source", "destination", _payload())

    assert _require_transaction(manager, tx_id).state is TransactionState.IN_DOUBT
    assert [row["transaction_step"] for row in source_events.records] == ["start", "complete"]
    assert [row["transaction_step"] for row in destination_events.records] == ["start"]

    restored_source = participant("source", source_events)
    restored_destination = participant("destination", destination_events)
    restored_manager = _manager(coordinator_journal, restored_source, restored_destination)
    restored_manager.retry_pending()

    assert _require_transaction(restored_manager, tx_id).state is TransactionState.COMMITTED
    assert [row["transaction_step"] for row in source_events.records] == ["start", "complete"]
    assert [row["transaction_step"] for row in destination_events.records] == ["start", "complete"]


def test_real_hierarchy_restart_recovers_entity_state_and_committed_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter
    from hierachain.hierarchical.hierarchy_manager.base import HierarchyManager

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "sqlite")
    monkeypatch.setattr(
        settings, "DATABASE_URL", f"sqlite:///{tmp_path / 'metadata.db'}"
    )
    monkeypatch.setattr(settings, "CROSS_LEVEL_SYNC_ENABLED", False)

    manager = HierarchyManager()
    try:
        assert isinstance(manager.storage, SQLiteAdapter)
        assert manager.create_sub_chain("source", "finance")
        assert manager.create_sub_chain("destination", "finance")
        source: DomainChain | None = manager.get_sub_chain("source")
        destination: DomainChain | None = manager.get_sub_chain("destination")
        assert source is not None and destination is not None
        initial_data = {"asset_type": "equipment"}
        assert source.register_entity("asset-1", initial_data)
        assert source.flush_pending_and_finalize(timeout=10.0) is not None
        assert destination.register_entity("asset-1", initial_data)
        assert destination.flush_pending_and_finalize(timeout=10.0) is not None

        monkeypatch.setattr(destination, "commit_transaction", lambda _tx_id: False)
        tx_id = manager.initiate_cross_chain_transaction(
            "source", "destination", _payload()
        )
        assert tx_id is not None
        assert (
            _require_transaction(manager.transaction_manager, tx_id).state
            is TransactionState.IN_DOUBT
        )

        source_events: list[dict[str, object]] = list(source.ordering_service.journal.replay())
        destination_events: list[dict[str, object]] = list(destination.ordering_service.journal.replay())
        assert [
            event["transaction_step"]
            for event in source_events
            if event.get("transaction_id") == tx_id
        ] == ["start", "complete"]
        assert [
            event["transaction_step"]
            for event in destination_events
            if event.get("transaction_id") == tx_id
        ] == []
    finally:
        manager.close()

    committed = threading.Event()
    set_state = CrossChainTransactionManager._set_state

    def observe_state(
        self: CrossChainTransactionManager, transaction: CrossChainTransaction, state: TransactionState,
    ) -> None:
        set_state(self, transaction, state)
        if transaction.transaction_id == tx_id and state is TransactionState.COMMITTED:
            committed.set()

    monkeypatch.setattr(CrossChainTransactionManager, "_set_state", observe_state)
    recovered = HierarchyManager()
    try:
        source = recovered.get_sub_chain("source")
        destination = recovered.get_sub_chain("destination")
        assert source is not None and destination is not None
        source_info = source.get_entity_info("asset-1")
        destination_info = destination.get_entity_info("asset-1")
        assert source_info is not None and source_info["asset_type"] == "equipment"
        assert destination_info is not None and destination_info["asset_type"] == "equipment"
        assert source_info.get("current_operation") is None
        assert source.start_domain_operation("asset-1", "inspection")
        assert source.flush_pending_and_finalize(timeout=10.0) is not None
        inspection = source.get_entity_info("asset-1")
        assert inspection is not None and inspection["current_operation"] == "inspection"
        assert not source.start_domain_operation("asset-1", "approval")
        assert source.complete_domain_operation("asset-1", "inspection")
        assert committed.wait(timeout=8)
        assert (
            _require_transaction(recovered.transaction_manager, tx_id).state
            is TransactionState.COMMITTED
        )

        source_events = list(source.ordering_service.journal.replay())
        destination_events = list(destination.ordering_service.journal.replay())
        assert [
            event["transaction_step"]
            for event in source_events
            if event.get("transaction_id") == tx_id
        ] == ["start", "complete"]
        assert [
            event["transaction_step"]
            for event in destination_events
            if event.get("transaction_id") == tx_id
        ] == ["start", "complete"]
    finally:
        recovered.close()


def test_generic_restored_placeholder_is_not_promoted_and_still_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hierachain.hierarchical.hierarchy_manager import HierarchyManager
    from hierachain.hierarchical.sub_chain import SubChain

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "sqlite")
    monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite:///{tmp_path / 'metadata.db'}")
    monkeypatch.setattr(settings, "CROSS_LEVEL_SYNC_ENABLED", False)
    manager: HierarchyManager = HierarchyManager()
    try:
        chain = SubChain("payments", "finance", node_identity=manager.node_identity)
        manager.add_sub_chain("payments", chain)
        committed_id = chain.add_event({"entity_id": "payment", "event": "created"})
        chain.flush_pending_and_finalize()
        before = [block.hash for block in chain.chain]
        assert len(before) >= 2
    finally:
        manager.close()

    manager = HierarchyManager()
    try:
        placeholder = manager.get_sub_chain("payments")
        assert type(placeholder) is SubChain
        pending_id = placeholder.add_event({"entity_id": "payment", "event": "reviewed"})

        assert manager.create_sub_chain("payments", "finance") is False
        assert manager.get_sub_chain("payments") is placeholder
        assert placeholder.ordering_service.status is OrderingStatus.ACTIVE

        current = manager.get_sub_chain("payments")
        current.flush_pending_and_finalize(timeout=10.0)
        assert current.pending_events == []
        assert [block.hash for block in current.chain][:len(before)] == before
        events = [event.get("event_id") for block in current.chain for event in block.to_event_list()]
        assert [event_id for event_id in events if event_id in {committed_id, pending_id}] == [
            committed_id, pending_id,
        ]
    finally:
        manager.close()

    manager = HierarchyManager()
    try:
        assert type(manager.get_sub_chain("payments")) is SubChain
    finally:
        manager.close()


def test_restore_uses_domain_chains_only_for_unresolved_participants(monkeypatch: pytest.MonkeyPatch) -> None:
    from hierachain.hierarchical.hierarchy_manager import base as hierarchy_module

    class _Storage:
        def store_chain(self, _chain: object) -> bool:
            return True

        def list_chains(self) -> list[dict[str, str]]:
            return [
                {"name": "source", "domain_type": "generic"},
                {"name": "unrelated", "domain_type": "generic"},
            ]

        def load_chain(self, name: str) -> dict[str, object]:
            return {"name": name, "chain": []}

        def close(self) -> None:
            pass

    class _TransactionManager:
        def __init__(self, manager: HierarchyManager) -> None:
            self.manager: HierarchyManager = manager
            self.journal: _MemoryJournal = _MemoryJournal()

        def requires_2pc_participant(self, chain_name: str) -> bool:
            return chain_name == "source"

        def retry_pending(self) -> None:
            return None

        def enable_recovery(self) -> None:
            return None

        def close(self) -> None:
            self.journal.close()

        def get_transaction(self, _tx_id: str) -> None:
            return None

    class _MainChain:
        def __init__(self, name: str, node_identity: NodeIdentity | None = None) -> None:
            self.name: str = name
            self.node_identity: NodeIdentity | None = node_identity
            self.registered_sub_chains: set[str] = set()
            self.pending_events: list[dict[str, object]] = []

        def bind_proof_storage(self, _storage: object) -> None:
            return None

        def _restore_pending_from_journal(self) -> None:
            return None

        def join_federation(self, _connect: object) -> None:
            return None

    class _Chain:
        def __init__(self, name: str, domain_type: str, **_kwargs: object) -> None:
            self.name: str = name
            self.domain_type: str = domain_type

        def connect_to_main_chain(self, _main_chain: object) -> bool:
            return True

        def shutdown(self) -> None:
            return None

    class _DomainParticipant(_Chain):
        def prepare_transaction(self, *_args: object, **_kwargs: object) -> bool:
            return True

        def commit_transaction(self, *_args: object, **_kwargs: object) -> bool:
            return True

        def rollback_transaction(self, *_args: object, **_kwargs: object) -> bool:
            return True

    monkeypatch.setattr(hierarchy_module, "MainChain", _MainChain)
    monkeypatch.setattr(
        "hierachain.hierarchical.hierarchy_manager.transaction_ops.CrossChainTransactionManager",
        lambda manager: _TransactionManager(manager),
    )
    monkeypatch.setattr(
        hierarchy_module.HierarchyManager,
        "_create_storage",
        staticmethod(lambda: _Storage()),
    )
    monkeypatch.setattr("hierachain.hierarchical.chain_factory.SubChain", _Chain)
    monkeypatch.setattr("hierachain.domains.chains.domain_chain.DomainChain", _DomainParticipant)

    manager = hierarchy_module.HierarchyManager()

    assert isinstance(manager.get_sub_chain("source"), _DomainParticipant)
    assert type(manager.get_sub_chain("unrelated")) is _Chain


def test_manual_operation_blocked_while_reserved_and_commit_skips_revalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "sqlite")
    monkeypatch.setattr(
        settings, "DATABASE_URL", f"sqlite:///{tmp_path / 'metadata.db'}"
    )
    monkeypatch.setattr(settings, "CROSS_LEVEL_SYNC_ENABLED", False)

    manager = HierarchyManager()
    try:
        assert isinstance(manager.storage, SQLiteAdapter)
        assert manager.create_sub_chain("source", "finance")
        source = manager.get_sub_chain("source")
        assert source is not None
        assert source.register_entity("asset-1", {"asset_type": "equipment"})
        assert source.flush_pending_and_finalize(timeout=10.0) is not None

        tx_id = "tx-reservation-fault-injection"
        assert source.prepare_transaction(tx_id, _payload(), is_source=True)

        assert not source.start_operation("asset-1", "inspection", {})
        assert not source.start_domain_operation("asset-1", "inspection")

        monkeypatch.setattr(
            source, "validate_domain_operation", lambda *_args, **_kwargs: False
        )
        committed: bool = False
        for _ in range(10):
            if source.commit_transaction(tx_id):
                committed = True
                break
            assert source.flush_pending_and_finalize(timeout=10.0) is not None
        assert committed
        info = source.get_entity_info("asset-1")
        assert info is not None and info.get("current_operation") is None

        monkeypatch.undo()
        assert source.start_domain_operation("asset-1", "inspection")
        assert source.complete_domain_operation("asset-1", "inspection")

        tx_id2 = "tx-reservation-rollback"
        assert source.prepare_transaction(tx_id2, _payload(), is_source=True)
        assert not source.start_operation("asset-1", "inspection", {})
        assert source.rollback_transaction(tx_id2)
        assert source.start_domain_operation("asset-1", "inspection")
        assert source.complete_domain_operation("asset-1", "inspection")
    finally:
        manager.close()
