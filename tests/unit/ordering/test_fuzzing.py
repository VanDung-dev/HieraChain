"""Adversarial input tests for OrderingService admission.

Every case asserts an outcome and its effect on pending state: rejected
input must raise a typed error and leave pending untouched; accepted
input must be accounted for by its returned event id.
"""

import shutil
import uuid
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import cast

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from hierachain.consensus.ordering import OrderingService
from hierachain.consensus.ordering.certifier import EventCertifier
from hierachain.consensus.ordering.types import (
    BLOCK_CUT_EVENT,
    JOURNAL_ADMITTED_AT,
    REJECTED_EVENT,
    EventStatus,
    OrderingNode,
    OrderingStatus,
    PendingEvent,
)
from tests.support.clock import FIXED_NOW, ManualClock


def _pending_ids(service: OrderingService) -> set[str]:
    pending = service.pending_events
    if isinstance(pending, dict):
        return set(pending.keys())
    return {entry.event_id for entry in pending}


@pytest.fixture
def ordering_service(manual_clock: ManualClock) -> Iterator[OrderingService]:
    data_dir = Path.cwd() / "data" / f"test_fuzzing_{uuid.uuid4().hex}"
    journal_dir = data_dir / "journal"
    journal_dir.mkdir(parents=True)
    node = OrderingNode(
        node_id="fuzz-node",
        endpoint="localhost:9999",
        is_leader=True,
        weight=1.0,
        status=OrderingStatus.ACTIVE,
        last_heartbeat=FIXED_NOW,
    )
    config = {
        "storage_dir": str(journal_dir),
        "block_size": 10,
        "batch_timeout": 0.5,
        "db_url": f"sqlite:///{data_dir / 'test.db'}",
    }
    service = OrderingService(nodes=[node], config=config)
    assert service.wait_for_active(timeout=5.0), "Ordering service did not become ACTIVE"
    try:
        yield service
    finally:
        service.shutdown()
        shutil.rmtree(data_dir, ignore_errors=True)


@pytest.mark.parametrize("non_dict", [None, 42, "text", ["x"], True])
def test_receive_event_rejects_non_dict(ordering_service: OrderingService, non_dict: object) -> None:
    before = _pending_ids(ordering_service)
    with pytest.raises(ValueError, match="must be a dictionary"):
        ordering_service.receive_event(
            cast(Mapping[str, object], non_dict), "fuzz-channel", "fuzz-org"
        )
    assert _pending_ids(ordering_service) == before


@pytest.mark.parametrize("reserved_event", [
    BLOCK_CUT_EVENT,
    REJECTED_EVENT,
    "$SYSTEM_ANYTHING",
    "consensus_finalization",
    "proof_submitted",
    "main_chain_connection",
])
def test_receive_event_rejects_reserved_system_event_types(
    ordering_service: OrderingService, reserved_event: str
) -> None:
    before = _pending_ids(ordering_service)
    event = {"entity_id": "e1", "event": reserved_event, "timestamp": FIXED_NOW}
    with pytest.raises(ValueError, match="reserved"):
        ordering_service.receive_event(event, "fuzz-channel", "fuzz-org")
    assert _pending_ids(ordering_service) == before


def test_receive_event_internal_flag_only_admits_internal_event_types(
    ordering_service: OrderingService,
) -> None:
    before = _pending_ids(ordering_service)
    with pytest.raises(ValueError, match="reserved"):
        ordering_service.receive_event(
            {"entity_id": "e1", "event": "consensus_finalization", "timestamp": FIXED_NOW},
            "fuzz-channel", "fuzz-org", internal=True,
        )
    assert _pending_ids(ordering_service) == before

    event_id = ordering_service.receive_event(
        {"entity_id": "e1", "event": "proof_submitted", "timestamp": FIXED_NOW},
        "fuzz-channel", "fuzz-org", internal=True,
    )
    assert _pending_ids(ordering_service) == before | {event_id}


def test_receive_event_rejects_reserved_admitted_at_field(ordering_service: OrderingService) -> None:
    before = _pending_ids(ordering_service)
    event = {
        "entity_id": "e1",
        "event": "production_start",
        "timestamp": FIXED_NOW,
        JOURNAL_ADMITTED_AT: FIXED_NOW,
    }
    with pytest.raises(ValueError, match="Reserved field"):
        ordering_service.receive_event(event, "fuzz-channel", "fuzz-org")
    assert _pending_ids(ordering_service) == before


def test_receive_event_rejects_non_string_event_id(ordering_service: OrderingService) -> None:
    before = _pending_ids(ordering_service)
    event = {
        "entity_id": "e1",
        "event": "production_start",
        "timestamp": FIXED_NOW,
        "event_id": 12345,
    }
    with pytest.raises(ValueError, match="event_id"):
        ordering_service.receive_event(event, "fuzz-channel", "fuzz-org")
    assert _pending_ids(ordering_service) == before


def test_certifier_rejects_events_missing_required_fields() -> None:
    now = FIXED_NOW
    cases = [
        {},
        {"event": "production_start", "timestamp": now},
        {"entity_id": "e1", "timestamp": now},
        {"entity_id": "e1", "event": "production_start"},
    ]
    for event_data in cases:
        pending = PendingEvent(
            event_id="fuzz-missing-field",
            event_data=dict(event_data),
            channel_id="fuzz-channel",
            submitter_org="fuzz-org",
            received_at=now,
            status=EventStatus.PENDING,
            admitted_at=now,
        )
        result = EventCertifier().validate(pending)
        assert result["valid"] is False
        assert result["validation_errors"]


@given(
    event_data=st.dictionaries(
        keys=st.text(max_size=20),
        values=st.one_of(
            st.none(),
            st.booleans(),
            st.integers(),
            st.floats(allow_nan=False),
            st.text(max_size=50),
            st.lists(st.integers(), max_size=3),
            st.dictionaries(st.text(max_size=10), st.integers(), max_size=3),
        ),
        max_size=8,
    )
)
@settings(
    max_examples=15,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
def test_receive_event_arbitrary_dicts_never_corrupt_pending_state(
    ordering_service: OrderingService, event_data: dict[str, object]
) -> None:
    before = _pending_ids(ordering_service)
    try:
        result = ordering_service.receive_event(
            dict(event_data), "fuzz-channel", "fuzz-org"
        )
    except (ValueError, TypeError):
        # The processor may concurrently drain previously accepted events;
        # a rejected input must never add new pending ids.
        assert _pending_ids(ordering_service) <= before
        return
    returned_id = getattr(result, "event_id", result)
    assert returned_id
    assert _pending_ids(ordering_service) - before <= {returned_id}
