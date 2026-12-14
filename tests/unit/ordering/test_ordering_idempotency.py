"""Stable-ID and journal-admission contracts for the ordering facade."""

from __future__ import annotations

import threading
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from typing import cast

import pytest

from hierachain.api.ledger.events import _build_event_data, _verify_request_signature
from hierachain.api.ledger.schemas import EventRequest
from hierachain.api.storage.endpoint_helpers import process_event_details
from hierachain.consensus.ordering import admission, idempotency
from hierachain.consensus.ordering.service import OrderingService
from hierachain.consensus.ordering.types import (
    EventStatus,
    OrderingBackpressureError,
    OrderingStatus,
    PendingEvent,
)
from hierachain.consensus.ordering.utils import _verify_canonical_event
from hierachain.security.security_utils import KeyPair
from hierachain.security.verify.signature_verifier import SignatureVerifier


@pytest.mark.parametrize("details", [None, {}, {"label": "A & B"}])
def test_signed_ledger_event_uses_same_normalization_before_and_after_enqueue(
    details: dict[str, str] | None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hierachain.config.settings import get_settings

    monkeypatch.setattr(get_settings(), "BLOCK_TRUSTED_KEYS_FILE", "")
    keypair = KeyPair.generate()
    body: dict[str, object] = {"entity_id": "one & two", "event_type": "created", "sender": keypair.public_key}
    if details is not None:
        body["details"] = details
    signature = keypair.sign(SignatureVerifier.get_canonical_bytes(body))
    request = EventRequest(entity_id="one & two", event_type="created", sender=keypair.public_key,
                           details=dict(details) if details is not None else None, signature=signature)
    _verify_request_signature(request)
    event = _build_event_data(request, *process_event_details(request))

    assert _verify_canonical_event(event)
    if details is None:
        assert "details" not in event
        assert _verify_canonical_event({**event, "details": {}})
        assert not _verify_canonical_event({**event, "details": {"unsigned": "value"}})
    assert not _verify_canonical_event({**event, "entity_id": "different"})


def test_ledger_request_rejects_inline_details_with_an_offchain_reference() -> None:
    with pytest.raises(ValueError, match="Provide either details or details_cid"):
        EventRequest(
            entity_id="item", event_type="created", details={},
            details_cid="Qm" + "a" * 44, details_nonce="ab" * 12,
        )


def test_signed_event_sender_must_be_trusted_when_registry_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json as _json

    from fastapi import HTTPException

    from hierachain.api.ledger import events as events_module
    from hierachain.config.settings import get_settings

    trusted_pair = KeyPair.generate()
    trust_file = tmp_path / "trusted.json"
    trust_file.write_text(_json.dumps({"node-1": trusted_pair.public_key}))
    monkeypatch.setattr(get_settings(), "BLOCK_TRUSTED_KEYS_FILE", str(trust_file))
    monkeypatch.setattr(events_module, "_trusted_sender_keys", None)

    def _request(pair: KeyPair) -> EventRequest:
        body: dict[str, object] = {
            "entity_id": "item", "event_type": "created", "sender": pair.public_key,
        }
        return EventRequest(
            entity_id="item", event_type="created", sender=pair.public_key,
            signature=pair.sign(SignatureVerifier.get_canonical_bytes(body)),
        )

    events_module._verify_request_signature(_request(trusted_pair))
    with pytest.raises(HTTPException, match="not a registered trusted identity"):
        events_module._verify_request_signature(_request(KeyPair.generate()))


def _event(event_id: str = "event-1", channel_id: str = "orders") -> PendingEvent:
    data = {
        "event_id": event_id,
        "entity_id": "item-1",
        "event": "created",
        "timestamp": 1.0,
        "details": {"label": "original"},
    }
    return PendingEvent(
        event_id=event_id,
        event_data=data,
        channel_id=channel_id,
        submitter_org="org-a",
        received_at=1.0,
        status=EventStatus.PENDING,
    )


def _service(journal_result: bool = True) -> SimpleNamespace:
    calls: list[dict[str, object]] = []

    def log_event(row: dict[str, object]) -> bool:
        calls.append(row)
        return journal_result

    journal = SimpleNamespace(
        log_event=log_event,
        read_since=lambda: ([], (0, 0)),
        replay=lambda: [],
    )
    storage = SimpleNamespace(get_event_by_id=lambda _event_id: None)
    return SimpleNamespace(
        enqueue_timeout=0.01,
        event_pool=Queue(maxsize=1),
        pending_events={},
        should_stop=threading.Event(),
        status=OrderingStatus.ACTIVE,
        journal=journal,
        storage_handler=SimpleNamespace(
            processed_events={}, storage=storage, last_block=None,
            may_have_ordered_event=lambda _event_id: False,
        ),
        block_builder=None,
        _commit_lock=threading.RLock(),
        _journal_lookup=None,
        journal_calls=calls,
    )


def test_fingerprint_ignores_routing_fields_but_not_content() -> None:
    base = {"event_id": "a", "channel_id": "orders", "entity_id": "item", "timestamp": 1.0}
    rerouted = {**base, "event_id": "b", "channel_id": "other"}
    changed = {**base, "timestamp": 2.0}

    assert idempotency.event_content_fingerprint(base) == idempotency.event_content_fingerprint(rerouted)
    assert idempotency.event_content_fingerprint(base) != idempotency.event_content_fingerprint(changed)


def test_same_event_commitment_rejects_channel_or_content_drift() -> None:
    candidate = _event().event_data

    with pytest.raises(ValueError, match="different content"):
        idempotency.assert_same_event("event-1", "orders", "other", candidate, candidate)
    with pytest.raises(ValueError, match="different content"):
        idempotency.assert_same_event(
            "event-1", "orders", "orders", candidate, {**candidate, "timestamp": 9.0}
        )


def test_journal_body_drops_only_routing_channel() -> None:
    row = {"event_id": "event-1", "channel_id": "orders", "event": "created"}

    assert idempotency.event_body_from_journal(row) == {
        "event_id": "event-1",
        "event": "created",
    }


def test_unknown_stable_id_reports_no_live_or_journal_match() -> None:
    service = _service()

    assert idempotency.find_stable_event(
        service, "missing", "orders", _event("missing").event_data
    ) == (None, None)


def test_admission_persists_durably_before_publishing() -> None:
    service = _service()
    event = _event()
    logged = {**event.event_data, "channel_id": event.channel_id}

    admission.enqueue_event(cast(OrderingService, service), event, logged)

    assert service.journal_calls == [logged]
    assert service.pending_events == {event.event_id: event}
    assert service.event_pool.get_nowait() is event


def test_admission_journal_failure_leaves_event_unpublished() -> None:
    service = _service(journal_result=False)
    event = _event()

    with pytest.raises(RuntimeError, match="Failed to persist event event-1"):
        admission.enqueue_event(
            cast(OrderingService, service), event, {**event.event_data, "channel_id": event.channel_id}
        )

    assert service.pending_events == {}
    assert service.event_pool.empty()


def test_full_queue_reports_whether_the_event_is_already_durable() -> None:
    service = _service()
    service.event_pool.put(object())
    event = _event()

    with pytest.raises(OrderingBackpressureError) as unjournaled:
        admission.enqueue_event(
            cast(OrderingService, service), event, {**event.event_data, "channel_id": event.channel_id}
        )
    assert unjournaled.value.journaled is False
    assert service.journal_calls == []

    with pytest.raises(OrderingBackpressureError) as journaled:
        admission.enqueue_event(cast(OrderingService, service), event)
    assert journaled.value.journaled is True
    assert service.pending_events == {}


def test_admission_rechecks_stored_duplicate_inside_commit_lock() -> None:
    service = _service()
    event = _event()
    stored = {
        "data": {**event.event_data, "channel_id": event.channel_id},
        "chain_name": event.channel_id,
    }
    service.storage_handler.may_have_ordered_event = lambda _event_id: True
    service.storage_handler.storage.get_event_by_id = lambda *_args, **_kwargs: stored

    admitted = admission.enqueue_event(
        cast(OrderingService, service), event,
        {**event.event_data, "channel_id": event.channel_id},
        checked_tip=None,
    )

    assert admitted is False
    assert service.journal_calls == []
    assert service.pending_events == {}
    assert service.event_pool.empty()


def test_persist_and_publish_skips_block_already_at_tip() -> None:
    from queue import Queue as StdQueue

    from hierachain.consensus.ordering.block_manager import OrderingBlockManager
    from hierachain.core.block import Block

    block = Block(
        index=3,
        events=[{"entity_id": "item", "event": "created", "timestamp": 1.0}],
        previous_hash="0" * 64,
        timestamp=2.0,
    )
    save_calls: list[Block] = []
    storage_handler = SimpleNamespace(
        last_block=block,
        save_block=lambda blk, _chain: save_calls.append(blk) or (1, 0.0),
    )
    service = SimpleNamespace(
        blocks_created=4,
        _unconfirmed_block=block,
        _bootstrap_blocks=None,
        should_stop=threading.Event(),
        status=OrderingStatus.ACTIVE,
    )
    from hierachain.consensus.ordering.lifecycle import OrderingLifecycleHost
    from hierachain.consensus.ordering.metrics import OrderingMetrics
    from hierachain.consensus.ordering.storage import OrderingStorageHandler

    manager = OrderingBlockManager.__new__(OrderingBlockManager)
    manager.service = cast(OrderingLifecycleHost, service)
    manager.storage_handler = cast(OrderingStorageHandler, storage_handler)
    manager.commit_queue = StdQueue()
    manager.config = {}
    manager.metrics = cast(
        OrderingMetrics, SimpleNamespace(record_block_created=lambda *_a: None)
    )

    manager._persist_and_publish(block)

    assert save_calls == []
    assert manager.commit_queue.empty()
    assert service.blocks_created == 4
    assert service._unconfirmed_block is None

    divergent = Block(
        index=3,
        events=[{"entity_id": "other", "event": "created", "timestamp": 1.0}],
        previous_hash="0" * 64,
        timestamp=2.0,
    )
    with pytest.raises(RuntimeError, match="divergent block"):
        manager._persist_and_publish(divergent)
