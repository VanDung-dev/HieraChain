"""
Tests for the 2PC implementation in HierarchyManager.

This module contains tests for the 2PC implementation in HierarchyManager.
It includes tests for both successful and failed 2PC transactions.
"""

import threading
from collections.abc import Iterator

import pytest

from hierachain.consensus.ordering.types import PendingEvent
from hierachain.domains.chains.domain_chain import DomainChain
from hierachain.hierarchical import HierarchyManager, TransactionState
from hierachain.hierarchical.types import CrossChainTransaction

pytestmark = pytest.mark.usefixtures("isolated_chain_storage")


def _assert_2pc_outcome(
    hierarchy: HierarchyManager,
    tx_id: str | None,
    source_chain: DomainChain,
    dest_chain: DomainChain,
    expected_state: TransactionState,
) -> None:
    assert tx_id is not None
    tx = hierarchy.transaction_manager.get_transaction(tx_id)
    assert tx is not None
    assert tx.state == expected_state
    assert len(source_chain.pending_transactions) == 0
    assert len(dest_chain.pending_transactions) == 0


@pytest.fixture
def hierarchy_setup() -> Iterator[tuple[HierarchyManager, DomainChain, DomainChain]]:
    hierarchy = HierarchyManager("TestMainChain")
    # Create Source Chain
    hierarchy.create_sub_chain("SourceChain", "generic")
    # Create Dest Chain
    hierarchy.create_sub_chain("DestChain", "generic")
    
    source_chain = hierarchy.get_sub_chain("SourceChain")
    dest_chain = hierarchy.get_sub_chain("DestChain")
    assert source_chain is not None
    assert dest_chain is not None

    # Register entities
    source_chain.register_entity("item-123", {"owner": "Alice"})
    dest_chain.register_entity("item-123", {"owner": "None"})  # Pre-register on dest for validation
    
    source_chain.register_entity("item-fail", {"owner": "Bob"})
    dest_chain.register_entity("item-fail", {"owner": "None"})
    assert source_chain.flush_pending_and_finalize(timeout=10.0) is not None
    assert dest_chain.flush_pending_and_finalize(timeout=10.0) is not None
    
    try:
        yield hierarchy, source_chain, dest_chain
    finally:
        hierarchy.close()


def test_2pc_success(
    hierarchy_setup: tuple[HierarchyManager, DomainChain, DomainChain], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test a successful 2PC transaction."""
    hierarchy, source_chain, dest_chain = hierarchy_setup
    committed = threading.Event()
    coordinator = hierarchy.transaction_manager
    set_state = coordinator._set_state

    def observe_state(transaction: CrossChainTransaction, state: TransactionState) -> None:
        set_state(transaction, state)
        if state is TransactionState.COMMITTED:
            committed.set()

    monkeypatch.setattr(coordinator, "_set_state", observe_state)
    
    payload = {
        "entity_id": "item-123",
        "operation_type": "transfer",
        "details": {"quantity": 100}
    }
    
    # Initiate transaction
    tx_id = hierarchy.initiate_cross_chain_transaction(
        "SourceChain", "DestChain", payload
    )
    assert tx_id is not None
    assert committed.wait(timeout=8)
    
    _assert_2pc_outcome(
        hierarchy,
        tx_id,
        source_chain,
        dest_chain,
        TransactionState.COMMITTED,
    )
    for chain in (source_chain, dest_chain):
        events = [
            event for event in chain.ordering_service.journal.replay()
            if event.get("transaction_id") == tx_id
        ]
        assert [event["transaction_step"] for event in events] == ["start", "complete"]
        # The journal preserves typed nested details before block serialization.
        details = events[0]["details"]
        assert isinstance(details, dict) and details["operation_details"] == payload["details"]
        blocks = chain.ordering_service.storage_handler.get_blocks_from_db(0)
        assert [
            event["transaction_step"]
            for block in blocks for event in block.to_event_list()
            if event.get("transaction_id") == tx_id
        ] == ["start", "complete"]
    assert coordinator._read_latest_records()[tx_id]["blocks_confirmed"] is True


def test_2pc_stays_in_doubt_after_durable_certification_rejection(
    hierarchy_setup: tuple[HierarchyManager, DomainChain, DomainChain], monkeypatch: pytest.MonkeyPatch,
) -> None:
    hierarchy, _, destination = hierarchy_setup
    coordinator = hierarchy.transaction_manager
    orderer = destination.ordering_service
    orderer.certifier.add_validation_rule(lambda event: event.get("transaction_step") != "complete")
    rejected = threading.Event()
    rejected_ids: list[str] = []
    record_rejection = orderer.rejections.record

    def observe_rejection(event: PendingEvent) -> None:
        record_rejection(event)
        rejected_ids.append(event.event_id)
        rejected.set()

    monkeypatch.setattr(orderer.rejections, "record", observe_rejection)
    tx_id = hierarchy.initiate_cross_chain_transaction(
        "SourceChain", "DestChain", {"entity_id": "item-123", "operation_type": "transfer", "details": {}},
    )
    assert tx_id is not None
    assert rejected.wait(timeout=8)
    coordinator.retry_pending()

    tx = coordinator.get_transaction(tx_id)
    assert tx is not None and tx.state is TransactionState.IN_DOUBT
    records = coordinator._read_latest_records()
    record = records.get(tx_id)
    assert record is not None and record["phase"] == "commit"
    rejected_status = orderer.get_event_status(rejected_ids[0], require_durable_rejection=True)
    assert rejected_status is not None and rejected_status["status"] == "rejected"


def test_2pc_prepare_failure(hierarchy_setup: tuple[HierarchyManager, DomainChain, DomainChain]) -> None:
    """Test failure during prepare phase (e.g. invalid domain rule)."""
    hierarchy, source_chain, dest_chain = hierarchy_setup
    
    # Add a rule to SourceChain that rejects this operation
    # Note: We use the fact that add_domain_rule adds to self.domain_rules
    source_chain.add_domain_rule("fail_prepare", lambda *args, **kwargs: False)

    payload = {
        "entity_id": "item-fail",
        "operation_type": "transfer",
        "details": {}
    }
    
    tx_id = hierarchy.initiate_cross_chain_transaction(
        "SourceChain", "DestChain", payload
    )
    
    _assert_2pc_outcome(
        hierarchy,
        tx_id,
        source_chain,
        dest_chain,
        TransactionState.ROLLED_BACK,
    )
