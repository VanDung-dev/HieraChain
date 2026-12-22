"""Executable evidence for duplicated runtime paths and state ownership."""

from queue import Queue
from threading import Lock, RLock
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest

from hierachain.consensus.ordering.service import OrderingService
from hierachain.consensus.ordering.types import EventAdmission, OrderingStatus
from hierachain.core.block import Block
from hierachain.hierarchical.hierarchy_manager.base import HierarchyManager
from hierachain.hierarchical.sub_chain.base import SubChain
from hierachain.hierarchical.sub_chain.block import (
    _consumer_loop,
    _process_and_finalize_single_block,
)
from hierachain.security.key_manager import KeyManager


class _OrderingStub:
    authoritative_id = "ordering-event-id"

    def __init__(self) -> None:
        self.pending_events: dict[str, dict[str, object]] = {}
        self.event_pool: Queue[dict[str, object]] = Queue()

    def receive_event_result(
        self, event_data: dict[str, object], channel_id: str, submitter_org: str, **_kwargs: object
    ) -> EventAdmission:
        self.pending_events[self.authoritative_id] = event_data.copy()
        self.event_pool.put(event_data.copy())
        return EventAdmission(self.authoritative_id, True)

    def is_event_in_flight(self, event_id: str) -> bool:
        return event_id in self.pending_events


def _bare_sub_chain(ordering_service: _OrderingStub) -> SubChain:
    sub_chain = object.__new__(SubChain)
    sub_chain.name = "orders"
    sub_chain.ordering_service = cast(OrderingService, ordering_service)
    sub_chain.lock = RLock()
    sub_chain.pending_events = []
    return sub_chain


def test_sub_chain_returns_ordering_service_event_id() -> None:
    ordering = _OrderingStub()
    sub_chain = _bare_sub_chain(ordering)

    returned_id = SubChain.add_event(
        sub_chain,
        {"entity_id": "E-1", "event": "created", "details": {}},
    )

    assert returned_id == ordering.authoritative_id
    assert len(sub_chain.pending_events) == 1
    assert len(ordering.pending_events) == 1
    assert ordering.event_pool.qsize() == 1


def test_proof_submission_uses_one_cross_level_path() -> None:
    manager = object.__new__(HierarchyManager)
    chain = Mock()
    chain.submit_proof_to_main.return_value = True
    sync = Mock()
    sync.sync_to_mainchain.return_value = SimpleNamespace(
        success=True, error_message=None
    )
    setattr(manager, "main_chain", object())
    manager.cross_level_sync = sync
    manager.get_sub_chain = Mock(return_value=chain)

    assert HierarchyManager.submit_proof_to_main_chain(manager, "orders")
    chain.submit_proof_to_main.assert_not_called()
    sync.sync_to_mainchain.assert_called_once_with("orders")


def test_auto_proof_uses_new_block_when_certification_removed_pending_event() -> None:
    sub_chain = object.__new__(SubChain)
    sub_chain.last_proof_submission = 0.0
    sub_chain.proof_submission_interval = 60.0
    sub_chain.last_proof_block_index = 0
    sub_chain.lock = RLock()
    sub_chain.chain = cast(list[Block], [SimpleNamespace(index=1)])
    sub_chain.ordering_service = cast(OrderingService, SimpleNamespace(pending_events={}))

    assert SubChain.should_submit_proof(sub_chain)


def test_rejected_committed_block_does_not_change_state_or_rewrite_storage() -> None:
    block = SimpleNamespace(
        index=-1,
        previous_hash=None,
        hash=None,
        calculate_hash=Mock(return_value="a" * 64),
    )
    sub_chain = SimpleNamespace(
        name="orders",
        block_processing_lock=Lock(),
        get_latest_block=Mock(return_value=SimpleNamespace(index=0, hash="b" * 64)),
        consensus=SimpleNamespace(finalize_block=Mock(return_value=block)),
        _sign_block=Mock(),
        is_valid_new_block=Mock(return_value=True),
        ordering_service=SimpleNamespace(
            should_stop=Mock(),
            storage_handler=SimpleNamespace(
                save_block=Mock(side_effect=OSError("storage unavailable"))
            )
        ),
        add_block=Mock(return_value=False),
        world_state=SimpleNamespace(apply_block=Mock()),
        auto_submit_proof_if_needed=Mock(),
    )

    assert not _process_and_finalize_single_block(cast(SubChain, sub_chain), cast(Block, block))
    sub_chain.ordering_service.storage_handler.save_block.assert_not_called()
    sub_chain.consensus.finalize_block.assert_not_called()
    sub_chain._sign_block.assert_not_called()
    sub_chain.world_state.apply_block.assert_not_called()
    sub_chain.auto_submit_proof_if_needed.assert_not_called()
    sub_chain.ordering_service.should_stop.set.assert_called_once()
    assert block.index == -1
    assert block.previous_hash is None
    assert block.hash is None


def test_key_manager_does_not_start_cache_cleanup_workers(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[object] = []

    class _Thread:
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.target: object = kwargs.get("target") or (args[0] if args else None)

        def start(self) -> None:
            started.append(self.target)

    monkeypatch.setattr("hierachain.core.cache.threading.Thread", _Thread)

    KeyManager(storage_backend={}, config={"verify_signatures": True})

    assert not started


def test_auto_proof_submission_requires_explicit_opt_in() -> None:
    sub_chain = SimpleNamespace(
        auto_proof_submission=False,
        should_submit_proof=Mock(return_value=True),
        lock=RLock(),
        name="orders",
        last_proof_block_index=0,
        _next_auto_proof_attempt=0.0,
        _pending_proof_acknowledgements={},
        chain=[object(), SimpleNamespace(to_event_list=lambda: [{"event": "created"}])],
    )
    sub_chain.main_chain_connection = object()
    sub_chain.submit_proof_to_main = Mock(return_value=True)

    assert not SubChain.auto_submit_proof_if_needed(cast(SubChain, sub_chain))
    sub_chain.submit_proof_to_main.assert_not_called()

    sub_chain.auto_proof_submission = True
    assert SubChain.auto_submit_proof_if_needed(cast(SubChain, sub_chain))
    sub_chain.submit_proof_to_main.assert_called_once_with(
        sub_chain.main_chain_connection
    )


def test_idle_consumer_checks_due_proof_without_a_new_block() -> None:
    sub_chain = SimpleNamespace(
        running=True,
        is_shutting_down=False,
        finalize_sub_chain_block=Mock(return_value=None),
        ordering_service=SimpleNamespace(status=OrderingStatus.ACTIVE),
        auto_submit_proof_if_needed=Mock(return_value=True),
        _shutdown_event=Mock(),
    )

    def stop_consumer(_timeout: float) -> None:
        sub_chain.running = False

    sub_chain._shutdown_event.wait.side_effect = stop_consumer
    _consumer_loop(cast(SubChain, sub_chain))

    sub_chain.auto_submit_proof_if_needed.assert_called_once_with()


def test_idle_proof_skips_its_own_acknowledgement_and_backs_off_failed_submission() -> None:
    acknowledgement = SimpleNamespace(to_event_list=lambda: [
        {
            "event": "proof_submitted", "entity_id": "orders", "event_id": "proof-submitted:orders:1:hash-1",
            "details": {"block_index": 1, "proof_hash": "hash-1"},
        },
        {"event": "consensus_finalization"},
    ])
    sub_chain = SimpleNamespace(
        auto_proof_submission=True,
        should_submit_proof=Mock(return_value=True),
        main_chain_connection=object(),
        submit_proof_to_main=Mock(return_value=False),
        lock=RLock(),
        name="orders",
        last_proof_block_index=1,
        _next_auto_proof_attempt=0.0,
        _pending_proof_acknowledgements={},
        chain=[object(), SimpleNamespace(hash="hash-1"), acknowledgement],
    )

    assert not SubChain.auto_submit_proof_if_needed(cast(SubChain, sub_chain))
    sub_chain.submit_proof_to_main.assert_not_called()

    sub_chain.chain.append(SimpleNamespace(to_event_list=lambda: [{"event": "created"}]))
    assert not SubChain.auto_submit_proof_if_needed(cast(SubChain, sub_chain))
    assert not SubChain.auto_submit_proof_if_needed(cast(SubChain, sub_chain))
    sub_chain.submit_proof_to_main.assert_called_once_with(sub_chain.main_chain_connection)


def test_hierarchy_manager_never_imports_domains_at_runtime() -> None:
    import ast
    from pathlib import Path

    package_dir = Path(__file__).resolve().parents[3] / "hierachain/hierarchical/hierarchy_manager"
    offenders: list[str] = []

    def visit(node: ast.AST, in_type_checking: bool = False) -> None:
        for child in ast.iter_child_nodes(node):
            nested = in_type_checking or (
                isinstance(child, ast.If)
                and isinstance(child.test, ast.Name)
                and child.test.id == "TYPE_CHECKING"
            )
            if isinstance(child, ast.ImportFrom) and not nested and child.module:
                if child.module == "hierachain.domains" or child.module.startswith(
                    "hierachain.domains."
                ):
                    offenders.append(child.module)
            elif isinstance(child, ast.Import) and not nested:
                offenders.extend(
                    alias.name for alias in child.names
                    if alias.name == "hierachain.domains"
                    or alias.name.startswith("hierachain.domains.")
                )
            visit(child, nested)

    for path in sorted(package_dir.glob("*.py")):
        visit(ast.parse(path.read_text(encoding="utf-8")))

    assert offenders == []


def test_system_operations_report_and_configure_subchains() -> None:
    manager = object.__new__(HierarchyManager)
    first = SimpleNamespace(
        auto_proof_submission=False,
        proof_submission_interval=60.0,
        domain_type="generic",
        entity_registry={"asset-1": {}},
        get_domain_statistics=lambda: {"total_operations": 1, "total_events": 2, "total_blocks": 3},
    )
    setattr(manager, "sub_chains", {"first": first})
    setattr(manager, "main_chain", SimpleNamespace(chain=[object()], proof_count=2))
    setattr(manager, "system_started_at", 0.0)

    HierarchyManager.configure_auto_proof_submission(manager, True, 15.0)

    assert manager.auto_proof_submission is True
    assert manager.proof_submission_interval == 15
    assert first.auto_proof_submission is True
    assert first.proof_submission_interval == 15.0
    overview = manager.get_system_overview()
    assert overview["total_chains"] == 1
    assert overview["total_system_blocks"] == 4
    assert overview["total_system_transactions"] == 3
    assert overview["domain_distribution"] == {"generic": 1}
    assert manager.get_cross_chain_statistics() == {
        "total_unique_entities": 1,
        "cross_chain_operations": 0,
        "total_proofs_submitted": 2,
        "domain_distribution": {"generic": 1},
    }
