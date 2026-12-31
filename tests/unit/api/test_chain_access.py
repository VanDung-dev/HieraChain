from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from hierachain.api.admin.endpoints import router as admin_router
from hierachain.api.ledger import depds
from hierachain.api.ledger.router import ledger_router
from hierachain.api.websocket.endpoints import router as websocket_router
from hierachain.api.websocket.manager import ws_manager
from hierachain.consensus.ordering.service import OrderingService
from hierachain.consensus.ordering.types import EventAdmission, OrderingStatus
from hierachain.core.block import Block
from hierachain.domains.chains.domain_chain import DomainChain
from hierachain.hierarchical.hierarchy_manager import HierarchyManager
from hierachain.security.key_manager import KeyManager
from hierachain.security.verify.api_key_verifier import APIKeyVerifier

ChainAccessSetup = tuple[FastAPI, HierarchyManager, dict[str, dict[str, str]]]


@pytest.fixture
def setup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> Iterator[ChainAccessSetup]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(lambda: None))
    manager = HierarchyManager()
    manager.create_organization("org-a", "A", ["alice"])
    manager.create_organization("org-b", "B", ["bob"])
    for name in ("private", "public"):
        block = Block(0, [{"entity_id": "item", "event": "created", "timestamp": 1.0,
                           "details": {"value": name}}], previous_hash="0")
        manager.sub_chains[name] = cast(DomainChain, SimpleNamespace(
            name=name, chain=[block], get_latest_block=lambda block=block: block,
            add_event_result=Mock(return_value=EventAdmission("accepted", True)), shutdown=Mock(),
        ))
    assert manager.assign_organization_to_chain("org-a", "private", permissions=["read", "write", "proofs"])
    monkeypatch.setattr(depds, "_hierarchy_manager", manager)
    keys = KeyManager()
    headers = {
        user: {"X-API-Key": keys.create_key(user, permissions)}
        for user, permissions in (
            ("alice", ["chains", "events", "proofs"]),
            ("bob", ["chains", "events", "proofs"]),
            ("outsider", ["all"]),
            ("platform", ["chains", "chains:manage"]),
            ("reader", ["chains"]),
        )
    }
    app = FastAPI()
    app.state.auth_verifier = APIKeyVerifier({"enabled": True}, key_manager=keys)
    app.dependency_overrides[depds.get_hierarchy_manager] = lambda: manager
    tracer = SimpleNamespace(trace_entity_in_chain=lambda entity, name: {
        "events": [{"chain": "private", "entity_id": entity} if name == "public" else {"entity_id": entity}],
    })
    app.dependency_overrides[depds.get_entity_tracer] = lambda: tracer
    app.include_router(ledger_router)
    app.include_router(admin_router)
    app.include_router(websocket_router)
    yield app, manager, headers
    manager.close()


@pytest.mark.parametrize("suffix", ["blocks", "blocks/0", "stats", "create", "submit-proof"])
def test_denied_rest_paths(setup: ChainAccessSetup, suffix: str) -> None:
    app, _manager, headers = setup
    with TestClient(app) as client:
        method = client.post if suffix in {"create", "submit-proof"} else client.get
        assert method(f"/api/ledger/chains/private/{suffix}", headers=headers["bob"]).status_code == 403


def test_rest_reads_writes_and_scope_intersection(setup: ChainAccessSetup) -> None:
    app, manager, headers = setup
    payload = {"entity_id": "item", "event_type": "created", "details": {}}
    with TestClient(app) as client:
        assert client.get("/api/ledger/chains/private/blocks", headers=headers["alice"]).status_code == 200
        assert client.post("/api/admin/chains/private/secure-events", json={},
                           headers=headers["bob"]).status_code == 403
        for user in ("bob", "outsider"):
            assert client.post("/api/ledger/chains/private/events", json=payload,
                               headers=headers[user]).status_code == 403
        assert client.post("/api/ledger/chains/private/events", json=payload,
                           headers=headers["alice"]).status_code == 200
        assert client.post("/api/ledger/chains/public/events", json=payload,
                           headers=headers["reader"]).status_code == 403
        assert client.post("/api/ledger/chains/public/events", json=payload, headers=headers["bob"]).status_code == 200
        assert manager.assign_organization_to_chain("org-a", "private", permissions=["read"])
        assert client.post("/api/ledger/chains/private/events", json=payload,
                           headers=headers["alice"]).status_code == 403
    add_event = manager.sub_chains["private"].add_event_result
    assert isinstance(add_event, Mock)
    assert add_event.call_count == 1


def test_maintenance_run_requires_chain_management_and_invokes_manager(
    setup: ChainAccessSetup, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, manager, headers = setup
    calls: list[str] = []

    def fake_maintenance() -> dict[str, object]:
        calls.append("run")
        fake_block = SimpleNamespace(
            index=1, hash="abc123", to_event_list=lambda: [{"event": "x"}]
        )
        return {
            "operations": [{"operation": "main_chain_finalization", "result": fake_block}],
            "system_uptime": 1.0,
        }

    monkeypatch.setattr(manager, "execute_system_maintenance", fake_maintenance)
    with TestClient(app) as client:
        assert client.post("/api/admin/maintenance/run", headers=headers["alice"]).status_code == 403
        assert calls == []
        response = client.post("/api/admin/maintenance/run", headers=headers["platform"])
        assert response.status_code == 200, response.text
        assert response.json()["system_uptime"] == 1.0
        assert response.json()["operations"][0]["result"] == {
            "block_index": 1,
            "block_hash": "abc123",
            "events_count": 1,
        }
        assert calls == ["run"]


def test_disabled_authentication_cannot_bypass_managed_chain(
    setup: ChainAccessSetup, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _manager, _headers = setup
    app.state.auth_verifier = None
    monkeypatch.setattr("hierachain.api.ledger.chain_access._auth_disabled", lambda: False)
    with TestClient(app) as client:
        assert client.get("/api/ledger/chains/public/blocks").status_code == 200
        assert client.get("/api/ledger/chains/private/blocks").status_code == 403
        assert client.put("/api/ledger/chains/private/organizations/org-b",
                          json={"permissions": ["read"]}).status_code == 403


def test_chain_can_be_created_when_authentication_is_disabled(
    setup: ChainAccessSetup, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, manager, _headers = setup
    app.state.auth_verifier = None
    monkeypatch.setattr("hierachain.api.ledger.chain_access._auth_disabled", lambda: True)
    with TestClient(app) as client:
        assert client.post("/api/ledger/chains/fresh/create").status_code == 201
        assert client.put("/api/ledger/chains/private/organizations/org-b",
                          json={"permissions": ["read"]}).status_code == 403
    assert manager.get_sub_chain("fresh") is not None
    assert manager.auto_proof_submission is False


@pytest.mark.parametrize("event_status", ["pending", "processing", "certified", "ordered", "rejected"])
def test_event_status_requires_chain_read_and_exposes_only_state(setup: ChainAccessSetup, event_status: str) -> None:
    app, manager, headers = setup
    ordering = SimpleNamespace(
        status=OrderingStatus.ACTIVE,
        get_event_status=Mock(return_value={"status": event_status, "certification_result": {"private": True}}),
    )
    manager.sub_chains["private"].ordering_service = cast(OrderingService, ordering)
    path = "/api/ledger/chains/private/events/status"
    event_id = "orders/item#event"
    with TestClient(app) as client:
        assert client.get(path, params={"event_id": event_id}, headers=headers["bob"]).status_code == 403
        ordering.get_event_status.assert_not_called()
        response = client.get(path, params={"event_id": event_id}, headers=headers["alice"])
    ordering.get_event_status.assert_called_once_with(event_id, require_durable_rejection=True)
    assert response.status_code == 200
    assert response.json() == {"chain_name": "private", "event_id": event_id, "status": event_status}


def test_event_status_distinguishes_missing_event_from_recovery(setup: ChainAccessSetup) -> None:
    app, manager, headers = setup
    ordering = SimpleNamespace(status=OrderingStatus.ACTIVE, get_event_status=Mock(return_value=None))
    manager.sub_chains["private"].ordering_service = cast(OrderingService, ordering)
    path = "/api/ledger/chains/private/events/status"
    params = {"event_id": "missing"}
    with TestClient(app) as client:
        assert client.get(path, headers=headers["alice"]).status_code == 422
        assert client.get(path, params=params, headers=headers["alice"]).status_code == 404
        ordering.status = OrderingStatus.MAINTENANCE
        assert client.get(path, params=params, headers=headers["alice"]).status_code == 503


def test_lists_and_cross_chain_trace_filter_private_chain(setup: ChainAccessSetup) -> None:
    app, _manager, headers = setup
    with TestClient(app) as client:
        names = [entry["name"] for entry in client.get("/api/ledger/chains", headers=headers["bob"]).json()]
        assert "private" not in names and "public" in names
        result = client.get("/api/ledger/entities/item/trace", headers=headers["bob"])
        assert result.status_code == 200
        assert result.json()["chains"] == ["public"]
        assert result.json()["events"] == [{"chain": "public", "entity_id": "item"}]
        own_trace = client.get("/api/ledger/entities/item/trace?chain_name=private", headers=headers["alice"])
        assert own_trace.status_code == 200
        assert own_trace.json()["chains"] == ["private"]
        assert own_trace.json()["events"] == [{"chain": "private", "entity_id": "item"}]
        assert client.get("/api/ledger/entities/item/trace?chain_name=private",
                          headers=headers["bob"]).status_code == 403


def test_management_and_last_revocation(setup: ChainAccessSetup) -> None:
    app, manager, headers = setup
    path = "/api/ledger/chains/private/organizations/org-b"
    with TestClient(app) as client:
        assert client.put(path, json={"permissions": ["read"]}, headers=headers["bob"]).status_code == 403
        for invalid in ([], ["all"]):
            assert client.put(path, json={"permissions": invalid}, headers=headers["platform"]).status_code == 422
        assert client.put(path, json={"permissions": ["read"]}, headers=headers["platform"]).status_code == 200
        assert client.get("/api/ledger/chains/private/blocks", headers=headers["bob"]).status_code == 200
        assert client.delete(path, headers=headers["platform"]).status_code == 200
        assert client.get("/api/ledger/chains/private/blocks", headers=headers["bob"]).status_code == 403
        assert client.delete(path.replace("org-b", "org-a"), headers=headers["platform"]).status_code == 200
        policy = client.get("/api/ledger/chains/private/organizations", headers=headers["platform"]).json()
        assert policy["managed"] is True and policy["organizations"] == {}
        assert not manager.can_access_chain("private", "alice", "read")


def test_websocket_subscription_and_live_revocation(setup: ChainAccessSetup) -> None:
    app, manager, headers = setup
    with TestClient(app) as client:
        portal = client.portal
        assert portal is not None
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws?chain_name=private", headers=headers["bob"]):
                pass
        with client.websocket_connect("/ws", headers=headers["alice"]) as alice:
            alice.receive_json()
            with client.websocket_connect("/ws", headers=headers["bob"]) as bob:
                bob.receive_json()
                bob.send_json({"type": "subscribe", "chain_name": "private"})
                assert bob.receive_json()["type"] == "error"
                alice.send_json({"type": "subscribe", "chain_name": "private"})
                assert alice.receive_json()["type"] == "subscribed"
                portal.call(ws_manager.broadcast_event, "private", {"secret": 1})
                assert alice.receive_json()["data"] == {"secret": 1}
                bob.send_json({"type": "ping", "timestamp": 1})
                assert bob.receive_json()["type"] == "pong"
                assert manager.revoke_organization_from_chain("org-a", "private")
                portal.call(ws_manager.broadcast_event, "private", {"secret": 1})
                alice.send_json({"type": "ping", "timestamp": 2})
                assert alice.receive_json()["type"] == "pong"


def test_existing_websocket_observes_first_assignment_and_backend_failure(
    setup: ChainAccessSetup, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, manager, headers = setup
    with TestClient(app) as client:
        portal = client.portal
        assert portal is not None
        with client.websocket_connect("/ws?chain_name=public", headers=headers["bob"]) as bob:
            bob.receive_json()
            bob.send_json({"type": "subscribe", "chain_name": "public", "event_types": ["created"]})
            assert bob.receive_json()["type"] == "subscribed"
            message: dict[str, object] = {
                "type": "event",
                "chain_name": "public",
                "data": {"value": 1, "event_type": "created"},
            }
            portal.call(ws_manager.broadcast_event, "public", {"value": 1, "event_type": "created"})
            assert bob.receive_json()["data"]["value"] == 1
            assert manager.assign_organization_to_chain("org-a", "public", permissions=["read"])
            portal.call(ws_manager.broadcast_to_chain, "public", message)
            portal.call(ws_manager.broadcast_event, "public", {"value": 1, "event_type": "created"})
            bob.send_json({"type": "ping"})
            assert bob.receive_json()["type"] == "pong"
            assert "public" not in client.get("/ws/status", headers=headers["bob"]).json()["stats"]["chains"]
            assert manager.assign_organization_to_chain("org-b", "public", permissions=["read"])

            def unavailable(*_args: object) -> bool:
                raise RuntimeError("backend unavailable")

            monkeypatch.setattr(manager, "can_access_chain", unavailable)
            portal.call(ws_manager.broadcast_to_chain, "public", message)
            bob.send_json({"type": "ping"})
            assert bob.receive_json()["type"] == "pong"
