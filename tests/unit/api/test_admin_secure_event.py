"""Regression tests for signed admin event submission."""

import json
import threading
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hierachain.api.admin import endpoints
from hierachain.api.admin.endpoints import router
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.config.settings import get_settings
from hierachain.consensus.ordering.types import EventAdmission, OrderingBackpressureError, OrderingUnavailableError
from hierachain.core.utils import validate_event_structure
from hierachain.hierarchical.sub_chain import SubChain
from hierachain.security.security_utils import KeyPair
from hierachain.security.verify.api_key_verifier import require_chain_access
from hierachain.security.verify.signature_verifier import SignatureVerifier


def _trust_signer(
    monkeypatch: pytest.MonkeyPatch, keypair: KeyPair, trust_file: Path
) -> None:
    existing: dict[str, object] = {}
    current_path = get_settings().BLOCK_TRUSTED_KEYS_FILE
    if current_path and Path(current_path).exists():
        loaded = json.loads(Path(current_path).read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            existing = loaded
    existing[keypair.public_key] = keypair.public_key
    trust_file.write_text(json.dumps(existing), encoding="utf-8")
    monkeypatch.setattr(get_settings(), "BLOCK_TRUSTED_KEYS_FILE", str(trust_file))


def test_secure_event_preserves_signed_fields_and_rejects_tampering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keypair = KeyPair.generate()
    _trust_signer(monkeypatch, keypair, tmp_path / "trusted.json")
    event = {
        "entity_id": "asset-001",
        "event_type": "transfer",
        "details": {"value": 100},
        "sender": f"0x{keypair.public_key}",
        "nonce": "nonce-0001",
    }
    event["signature"] = f"0x{keypair.sign(SignatureVerifier.get_canonical_bytes(event))}"

    committed: list[dict[str, object]] = []

    class Chain:
        # Exercise the real SubChain validation/queue path, without starting a backend.
        name = "test-chain"
        _PENDING_EVENTS_LIMIT = 1000
        lock = threading.RLock()
        pending_events = committed
        ordering_service = Mock()
        ordering_service.receive_event_result.return_value = EventAdmission("event-hash", True)
        ordering_service.is_event_in_flight.return_value = True
        add_event = SubChain.add_event
        add_event_result = SubChain.add_event_result

    class Manager:
        def get_sub_chain(self, name: str) -> Chain | None:
            return Chain() if name == "test-chain" else None

        def can_access_chain(self, name: str, _user_id: str | None, _permission: str) -> bool:
            return name == "test-chain"

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_hierarchy_manager] = Manager
    app.dependency_overrides[require_chain_access] = lambda: None
    client = TestClient(app)

    response: httpx.Response = client.post("/api/admin/chains/test-chain/secure-events", json=event)
    assert response.status_code == 200, response.text
    assert len(committed) == 1
    assert all(committed[0][key] == value for key, value in event.items())
    Chain.ordering_service.receive_event_result.assert_called_once()

    tampered = {**event, "details": {"value": 200}}
    response = client.post("/api/admin/chains/test-chain/secure-events", json=tampered)
    assert response.status_code == 422, response.text
    assert len(committed) == 1
    Chain.ordering_service.receive_event_result.assert_called_once()


@pytest.mark.parametrize("first_failure", [None, "unjournaled", "journaled", "unavailable"])
@pytest.mark.parametrize("shared", [False, True])
def test_secure_event_nonce_tracks_admission(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, first_failure: str | None, shared: bool,
) -> None:
    monkeypatch.setenv("HRC_AUTH_STATE_REDIS_URL", "")
    monkeypatch.setenv("HRC_API_STATE_DB", str(tmp_path / "api-state.sqlite3") if shared else "")
    keypair = KeyPair.generate()
    _trust_signer(monkeypatch, keypair, tmp_path / "trusted.json")
    event = {
        "entity_id": "asset-001",
        "event_type": "transfer",
        "details": {"value": 100},
        "sender": f"0x{keypair.public_key}",
        "nonce": f"nonce-0002-{first_failure}-{shared}",
    }
    event["signature"] = f"0x{keypair.sign(SignatureVerifier.get_canonical_bytes(event))}"

    committed: list[dict[str, object]] = []

    class Chain:
        name = "test-chain"
        _PENDING_EVENTS_LIMIT = 1000
        lock = threading.RLock()
        pending_events = committed
        ordering_service = Mock()
        ordering_service.receive_event_result.return_value = EventAdmission("event-hash", True)
        ordering_service.is_event_in_flight.return_value = True
        add_event = SubChain.add_event
        add_event_result = SubChain.add_event_result

    class Manager:
        def get_sub_chain(self, name: str) -> Chain | None:
            return Chain() if name == "test-chain" else None

        def can_access_chain(self, name: str, _user_id: str | None, _permission: str) -> bool:
            return name == "test-chain"

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_hierarchy_manager] = Manager
    app.dependency_overrides[require_chain_access] = lambda: None
    client = TestClient(app)

    path = "/api/admin/chains/test-chain/secure-events"
    if first_failure is not None:
        failure = (
            OrderingUnavailableError()
            if first_failure == "unavailable"
            else OrderingBackpressureError("event-hash", journaled=first_failure == "journaled")
        )
        Chain.ordering_service.receive_event_result.side_effect = [failure, EventAdmission("event-hash", True)]
        response = client.post(path, json=event)
        assert response.status_code == 503, response.text
        if first_failure != "unavailable":
            assert response.json()["detail"]["journaled"] is (first_failure == "journaled")

    if first_failure != "journaled":
        assert client.post(path, json=event).status_code == 200
    replay = client.post(path, json=event)
    assert replay.status_code == 409, replay.text
    assert len(committed) == (0 if first_failure == "journaled" else 1)
    assert Chain.ordering_service.receive_event_result.call_count == (
        2 if first_failure in {"unjournaled", "unavailable"} else 1
    )


@pytest.mark.parametrize("historical_event", [False, True])
def test_same_signed_request_recovers_its_id_after_writer_restart(
    isolated_chain_storage: None, monkeypatch: pytest.MonkeyPatch, historical_event: bool,
) -> None:
    monkeypatch.setenv("HRC_AUTH_STATE_REDIS_URL", "")
    monkeypatch.setenv("HRC_API_STATE_DB", "")
    monkeypatch.setattr(endpoints, "_seen_nonces", {})
    keypair = KeyPair.generate()
    _trust_signer(monkeypatch, keypair, Path.cwd() / "trusted_signer.json")
    event = {
        "entity_id": "restart-asset",
        "event_type": "transfer",
        "details": {"value": 100},
        "sender": f"0x{keypair.public_key}",
        "nonce": "restart-nonce",
    }
    event["signature"] = f"0x{keypair.sign(SignatureVerifier.get_canonical_bytes(event))}"

    class Manager:
        chain: SubChain

        def get_sub_chain(self, name: str) -> SubChain | None:
            return self.chain if self.chain.name == name else None

        def can_access_chain(self, name: str, _user_id: str | None, _permission: str) -> bool:
            return name == self.chain.name

    manager = Manager()
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_hierarchy_manager] = lambda: manager
    app.dependency_overrides[require_chain_access] = lambda: None
    client = TestClient(app)
    path = "/api/admin/chains/test-chain/secure-events"
    manager.chain = SubChain("test-chain", "generic")
    try:
        if historical_event:
            event_id = manager.chain.add_event({
                **event,
                "event": event["event_type"],
                "signature_content": {key: value for key, value in event.items() if key not in {"sender", "signature"}},
            })
        else:
            accepted = client.post(path, json=event)
            assert accepted.status_code == 200
            event_id: str = accepted.json()["event_hash"]
    finally:
        manager.chain.shutdown()

    endpoints._seen_nonces.clear()
    manager.chain = SubChain("test-chain", "generic")
    try:
        repeated = client.post(path, json=event)
        assert repeated.status_code == 200
        assert repeated.json()["event_hash"] == event_id
        endpoints._seen_nonces.clear()
        changed = {key: value for key, value in event.items() if key != "signature"}
        changed["details"] = {"value": 101}
        changed["signature"] = f"0x{keypair.sign(SignatureVerifier.get_canonical_bytes(changed))}"
        assert client.post(path, json=changed).status_code == 409
        assert [
            row["event_id"] for row in manager.chain.ordering_service.journal.replay()
            if row.get("nonce") == event["nonce"]
        ] == [event_id]
    finally:
        manager.chain.shutdown()


def test_signed_envelope_does_not_exempt_nested_business_terms() -> None:
    event = {"entity_id": "e", "event": "created", "timestamp": 1, "sender": "0x" + "ab" * 32}
    assert validate_event_structure(event)
    assert not validate_event_structure({**event, "details": {"sender": "person"}})
    assert not validate_event_structure({**event, "details": {"amount": 1}})
    assert not validate_event_structure({**event, "sender": "wallet"})


def test_term_validation_uses_word_boundaries_and_envelope_sender_exception() -> None:
    event = {"entity_id": "e", "event": "created", "timestamp": 1, "sender": "0x" + "ab" * 32}
    assert validate_event_structure({**event, "details": {"value": 100}})
    assert validate_event_structure({**event, "details": {"note": "coffee and tokenization"}})
    assert validate_event_structure({**event, "details": {"ip_address": "10.0.0.1"}})
    assert not validate_event_structure({**event, "details": {"transaction": "transfer"}})
    assert not validate_event_structure({**event, "details": {"note": "service fee"}})
