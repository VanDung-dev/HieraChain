"""API regression coverage for authenticated channel event submission."""

from collections.abc import Iterator
from pathlib import Path
from threading import Event
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter
from hierachain.api.business.router import business_router
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.api.ledger.events import router
from hierachain.api.websocket import endpoints
from hierachain.api.websocket.manager import WebSocketManager
from hierachain.core.block import Block
from hierachain.hierarchical.hierarchy_manager import HierarchyManager
from hierachain.security.identity_loader import NodeIdentity
from hierachain.security.key_manager import KeyManager
from hierachain.security.verify.api_key_verifier import APIKeyVerifier
from tests.support.infra import load_registry_snapshot, require_channel, require_registry_storage, synchronize_call


@pytest.fixture(autouse=True)
def isolated_managers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep registry tests independent and close all managers on assertion failure."""
    monkeypatch.chdir(tmp_path)
    created: list[HierarchyManager] = []
    original_init = HierarchyManager.__init__

    def tracked_init(
        manager: HierarchyManager, name: str = "MainChain", node_identity: NodeIdentity | None = None
    ) -> None:
        original_init(manager, name, node_identity)
        created.append(manager)

    monkeypatch.setattr(HierarchyManager, "__init__", tracked_init)
    yield
    for manager in reversed(created):
        manager.close()


def test_channel_event_submission_uses_verified_user_and_live_role_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(lambda: None))
    manager = HierarchyManager()
    org_id = "org-a"
    admin_id = "org-admin"
    member_id = "org-member"
    unknown_id = "not-a-member"
    org = manager.create_organization(org_id, "Organization A", [admin_id])
    org.register_member(
        member_id,
        {"user_id": member_id, "org_id": org_id, "role": "member"},
        "member",
    )
    channel = manager.create_channel("admin-only", [org_id])

    key_manager = KeyManager()
    keys = {
        user_id: key_manager.create_key(user_id=user_id, permissions=["events"])
        for user_id in (admin_id, member_id, unknown_id)
    }
    verifier = APIKeyVerifier(
        {
            "enabled": True,
            "key_location": "header",
            "key_name": "x-api-key",
            "cache_ttl": 0,
        }
    )
    verifier.key_manager = key_manager

    app = FastAPI()
    app.state.auth_verifier = verifier
    app.include_router(router)
    app.dependency_overrides[get_hierarchy_manager] = lambda: manager
    path = f"/channels/{channel.channel_id}/organizations/{org_id}/events"
    body = {
        "entity_id": "entity-1",
        "event_type": "created",
        "sender": "a" * 64,
        "details": {"status": "new"},
    }

    with TestClient(app) as client:
        accepted = client.post(path, headers={"x-api-key": keys[admin_id]}, json=body)
        assert accepted.status_code == 200, accepted.text
        assert channel.ledger.current_block_events[0]["submitted_by"] == admin_id

        stored_events = list(channel.ledger.current_block_events)
        add_event = channel.ledger.add_event
        monkeypatch.setattr(channel.ledger, "add_event", lambda _event: False)
        rejected_ledger = client.post(
            path,
            headers={"x-api-key": keys[admin_id]},
            json={**body, "entity_id": "entity-ledger-rejected"},
        )
        assert rejected_ledger.status_code == 403, rejected_ledger.text
        assert channel.ledger.current_block_events == stored_events
        assert channel.event_statistics["total_events"] == 1
        monkeypatch.setattr(channel.ledger, "add_event", add_event)

        denied_principal = client.post(
            path,
            headers={"x-api-key": keys[unknown_id]},
            json={**body, "entity_id": "entity-2"},
        )
        assert denied_principal.status_code == 403, denied_principal.text
        assert channel.ledger.current_block_events == stored_events

        denied_role = client.post(
            path,
            headers={"x-api-key": keys[member_id]},
            json={**body, "entity_id": "entity-3"},
        )
        assert denied_role.status_code == 403, denied_role.text
        assert channel.ledger.current_block_events == stored_events

        denied_key = client.post(
            path,
            headers={"x-api-key": "invalid-api-key"},
            json={**body, "entity_id": "entity-4"},
        )
        assert denied_key.status_code == 401, denied_key.text
        assert channel.ledger.current_block_events == stored_events

    assert channel.event_statistics["total_events"] == 1
    assert channel.event_statistics["events_by_org"][org_id] == 1


def test_business_provisioning_connects_to_authenticated_channel_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(lambda: None))
    manager = HierarchyManager()
    org_id = "provisioned-org"
    channel_id = "provisioned-channel"
    admin_id = "provisioning-admin"
    member_id = "provisioned-member"
    outsider_id = "provisioning-outsider"

    key_manager = KeyManager()
    permissions = {
        admin_id: ["chains", "events", "organizations:manage", "channels:manage"],
        member_id: ["chains", "events"],
        outsider_id: ["chains", "events"],
    }
    keys = {
        user_id: key_manager.create_key(user_id=user_id, permissions=user_permissions)
        for user_id, user_permissions in permissions.items()
    }
    verifier = APIKeyVerifier(
        {
            "enabled": True,
            "key_location": "header",
            "key_name": "x-api-key",
            "cache_ttl": 0,
        }
    )
    verifier.key_manager = key_manager

    app = FastAPI()
    app.state.auth_verifier = verifier
    app.include_router(business_router)
    app.include_router(router)
    app.dependency_overrides[get_hierarchy_manager] = lambda: manager

    with TestClient(app) as client:
        admin_headers = {"x-api-key": keys[admin_id]}
        member_headers = {"x-api-key": keys[member_id]}
        outsider_headers = {"x-api-key": keys[outsider_id]}

        created_org = client.post(
            "/api/business/organizations",
            headers=admin_headers,
            json={"org_id": org_id, "ca_config": {}},
        )
        assert created_org.status_code == 200, created_org.text
        organization = manager.get_organization(org_id)
        assert organization is not None
        assert organization.members[admin_id]["role"] == "admin"

        denied_org = client.post(
            "/api/business/organizations",
            headers=outsider_headers,
            json={"org_id": "outsider-org", "ca_config": {}},
        )
        assert denied_org.status_code == 403, denied_org.text
        assert manager.get_organization("outsider-org") is None

        denied_member = client.post(
            f"/api/business/organizations/{org_id}/members",
            headers=member_headers,
            json={"member_id": outsider_id},
        )
        assert denied_member.status_code == 403, denied_member.text

        registered_member = client.post(
            f"/api/business/organizations/{org_id}/members",
            headers=admin_headers,
            json={"member_id": member_id, "role": "member"},
        )
        assert registered_member.status_code == 200, registered_member.text
        assert organization.members[member_id]["role"] == "member"

        denied_registered_member = client.post(
            f"/api/business/organizations/{org_id}/members",
            headers=member_headers,
            json={"member_id": outsider_id, "role": "admin"},
        )
        assert denied_registered_member.status_code == 403, denied_registered_member.text
        assert outsider_id not in organization.members

        denied_channel = client.post(
            "/api/business/channels",
            headers=outsider_headers,
            json={
                "channel_id": "outsider-channel",
                "organizations": [org_id],
                "policy": {"write": "ADMIN"},
            },
        )
        assert denied_channel.status_code == 403, denied_channel.text
        assert manager.get_channel("outsider-channel") is None

        created_channel = client.post(
            "/api/business/channels",
            headers=admin_headers,
            json={
                "channel_id": channel_id,
                "organizations": [org_id],
                "policy": {"read": "MEMBER", "write": "ADMIN"},
            },
        )
        assert created_channel.status_code == 200, created_channel.text
        channel = manager.get_channel(channel_id)
        assert channel is not None

        collection_path = f"/api/business/channels/{channel_id}/private-collections"
        created_collection = client.post(
            collection_path,
            headers=admin_headers,
            json={"name": "sensitive", "members": [org_id], "config": {}},
        )
        assert created_collection.status_code == 200, created_collection.text
        assert "sensitive" in channel.private_collections
        duplicate_collection = client.post(
            collection_path,
            headers=admin_headers,
            json={"name": "sensitive", "members": [org_id], "config": {}},
        )
        assert duplicate_collection.status_code == 409, duplicate_collection.text

        event_path = f"/channels/{channel_id}/organizations/{org_id}/events"
        event_body = {
            "entity_id": "entity-1",
            "event_type": "created",
            "sender": "a" * 64,
            "details": {"status": "new"},
        }
        accepted_event = client.post(event_path, headers=admin_headers, json=event_body)
        assert accepted_event.status_code == 200, accepted_event.text
        submitted = next(
            event for event in channel.ledger.current_block_events
            if event.get("entity_id") == "entity-1"
        )
        assert submitted["submitted_by"] == admin_id

        existing_events = list(channel.ledger.current_block_events)
        denied_event = client.post(event_path, headers=member_headers, json=event_body)
        assert denied_event.status_code == 403, denied_event.text
        assert channel.ledger.current_block_events == existing_events


def test_channel_event_rest_submission_uses_restored_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = str(tmp_path / "channel-registry.sqlite")
    monkeypatch.setattr(
        HierarchyManager,
        "_create_storage",
        staticmethod(lambda: SQLiteAdapter(db_path)),
    )
    initial_manager = HierarchyManager()
    initial_manager.create_organization("org-a", "Organization A", ["admin-a"])
    initial_manager.register_organization_member(
        "org-a",
        "member-a",
        {"user_id": "member-a", "org_id": "org-a", "role": "member"},
        "member",
    )
    initial_manager.create_channel("admin-only", ["org-a"])
    require_registry_storage(initial_manager).close()

    manager = HierarchyManager()
    key_manager = KeyManager()
    admin_key = key_manager.create_key(
        user_id="admin-a", permissions=["chains", "events"]
    )
    member_key = key_manager.create_key(user_id="member-a", permissions=["events"])
    verifier = APIKeyVerifier(
        {
            "enabled": True,
            "key_location": "header",
            "key_name": "x-api-key",
            "cache_ttl": 0,
        }
    )
    verifier.key_manager = key_manager

    app = FastAPI()
    app.state.auth_verifier = verifier
    app.include_router(business_router)
    app.include_router(router)
    app.dependency_overrides[get_hierarchy_manager] = lambda: manager

    event_path = "/channels/admin-only/organizations/org-a/events"
    event_body = {"entity_id": "entity-1", "event_type": "created"}
    admin_headers = {"x-api-key": admin_key}
    with TestClient(app) as client:
        assert client.get(
            "/api/business/organizations/org-a", headers=admin_headers
        ).status_code == 200
        assert client.get(
            "/api/business/channels/admin-only", headers=admin_headers
        ).status_code == 200
        accepted = client.post(
            event_path, headers=admin_headers, json=event_body
        )
        assert accepted.status_code == 200, accepted.text
        denied = client.post(
            event_path, headers={"x-api-key": member_key}, json=event_body
        )
        assert denied.status_code == 403, denied.text

    channel = manager.get_channel("admin-only")
    assert channel is not None
    assert len(channel.ledger.current_block_events) == 1
    assert channel.event_statistics["events_by_org"]["org-a"] == 1
    require_registry_storage(manager).close()


def test_channel_http_ack_survives_restart_and_finalization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        HierarchyManager, "_create_storage",
        staticmethod(lambda: SQLiteAdapter(str(tmp_path / "durable-channel.sqlite"))),
    )
    manager = HierarchyManager()
    manager.create_organization("org", "Organization", ["admin"])
    manager.create_channel("durable", ["org"])
    keys = KeyManager()
    key = keys.create_key("admin", permissions=["events"])
    verifier = APIKeyVerifier({"enabled": True, "key_location": "header", "key_name": "x-api-key"})
    verifier.key_manager = keys
    app = FastAPI()
    app.state.auth_verifier = verifier
    app.include_router(router)
    app.dependency_overrides[get_hierarchy_manager] = lambda: manager
    with TestClient(app) as client:
        response = client.post(
            "/channels/durable/organizations/org/events", headers={"x-api-key": key},
            json={"entity_id": "retained", "event_type": "created", "details": {"nested": {"value": "original"}}},
        )
        assert response.status_code == 200, response.text
    require_registry_storage(manager).close()

    restored = HierarchyManager()
    channel = require_channel(restored, "durable")
    assert channel.ledger.current_block_events[0]["entity_id"] == "retained"
    assert channel.ledger.current_block_events[0]["submitted_by"] == "admin"
    assert channel.event_statistics["total_events"] == 1
    block = channel.finalize_block()
    assert block is not None and block.signature
    require_registry_storage(restored).close()

    finalized = HierarchyManager()
    finalized_channel = require_channel(finalized, "durable")
    assert not finalized_channel.ledger.current_block_events
    assert finalized_channel.ledger.height == 1
    assert finalized_channel.ledger.last_block_hash == block.hash
    events = finalized_channel.query_events({"entity_id": "retained"}, "org")
    assert events and events[0]["details"] == {
        "nested": {"value": "original"}
    }
    assert finalized_channel.event_statistics["total_events"] == 1
    require_registry_storage(finalized).close()


def test_channel_failed_finalization_keeps_durable_pending_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        HierarchyManager, "_create_storage",
        staticmethod(lambda: SQLiteAdapter(str(tmp_path / "finalization.sqlite"))),
    )
    manager = HierarchyManager()
    manager.create_organization("org", "Organization", ["admin"])
    channel = manager.create_channel("durable", ["org"])
    assert channel.submit_event({"entity_id": "pending", "event": "created"}, "org", submitter_user_id="admin")
    monkeypatch.setattr(require_registry_storage(manager), "append_channel_record", lambda *_args, **_kwargs: False)
    with pytest.raises(RuntimeError, match="persist channel ledger"):
        channel.finalize_block()
    assert channel.ledger.height == 0
    assert channel.ledger.last_block_hash == "0"
    assert channel.ledger.blocks == []
    assert channel.ledger.current_block_events[0]["entity_id"] == "pending"
    require_registry_storage(manager).close()
    restored = HierarchyManager()
    assert require_channel(restored, "durable").ledger.current_block_events[0]["entity_id"] == "pending"
    assert require_channel(restored, "durable").finalize_block() is not None
    require_registry_storage(restored).close()


def test_channel_workers_refresh_pending_events_before_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        HierarchyManager, "_create_storage",
        staticmethod(lambda: SQLiteAdapter(str(tmp_path / "workers.sqlite"))),
    )
    first = HierarchyManager()
    first.create_organization("org", "Organization", ["admin"])
    first_channel = first.create_channel("durable", ["org"])
    second = HierarchyManager()
    second_channel = require_channel(second, "durable")
    assert first_channel.submit_event({"entity_id": "first", "event": "created"}, "org", submitter_user_id="admin")
    assert second_channel.submit_event({"entity_id": "second", "event": "created"}, "org", submitter_user_id="admin")
    block = first_channel.finalize_block()
    assert block is not None
    assert {event["entity_id"] for event in block.to_event_list()} == {"first", "second"}
    require_registry_storage(first).close()
    require_registry_storage(second).close()
    restored = HierarchyManager()
    channel = require_channel(restored, "durable")
    assert channel.event_statistics["total_events"] == 2
    assert channel.ledger.height == 1
    assert channel.ledger.current_block_events == []
    require_registry_storage(restored).close()


def test_channel_restore_rejects_tampered_and_swapped_signed_histories(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from copy import deepcopy

    from hierachain.hierarchical.channel.ledger import ChannelLedger

    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(lambda: None))
    manager = HierarchyManager()
    manager.create_organization("org", "Organization", ["admin"])
    channel = manager.create_channel("original", ["org"])
    assert channel.submit_event({"entity_id": "signed", "event": "created"}, "org", submitter_user_id="admin")
    channel.finalize_block()
    snapshot = channel.ledger.snapshot()
    other = ChannelLedger(manager.main_chain.node_identity, manager.main_chain.trusted_public_keys, "other")
    with pytest.raises(RuntimeError, match="signed channel block history"):
        other.restore(snapshot)
    changed = deepcopy(snapshot)
    changed["blocks"][0]["previous_hash"] = "altered"
    with pytest.raises(RuntimeError, match="signed channel block history"):
        channel.ledger.restore(changed)
    assert channel.ledger.height == 1
    assert channel.ledger.blocks[0].previous_hash == "0"


@pytest.mark.parametrize("same_event", [False, True])
def test_channel_conflicting_workers_ack_only_the_persisted_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, same_event: bool,
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    monkeypatch.setattr(
        HierarchyManager, "_create_storage",
        staticmethod(lambda: SQLiteAdapter(str(tmp_path / "conflict.sqlite"))),
    )
    first = HierarchyManager()
    first.create_organization("org", "Organization", ["admin"])
    first.create_channel("durable", ["org"])
    second = HierarchyManager()
    barrier = Barrier(2)
    original_saves = []
    for manager in (first, second):
        save = require_registry_storage(manager).append_channel_record
        original_saves.append(save)

        monkeypatch.setattr(
            require_registry_storage(manager), "append_channel_record", synchronize_call(save, barrier)
        )

    def submit(manager: HierarchyManager, entity_id: str) -> bool:
        event = {"entity_id": entity_id, "event": "created"}
        if same_event:
            event.update(entity_id="shared", event_id="stable-id")
        try:
            return require_channel(manager, "durable").submit_event(
                event, "org", submitter_user_id="admin",
            )
        except RuntimeError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit, manager, name) for manager, name in ((first, "first"), (second, "second"))]
        accepted = [future.result(timeout=10) for future in futures]
    assert sorted(accepted) == ([True, True] if same_event else [False, True])
    for manager, save in zip((first, second), original_saves):
        monkeypatch.setattr(require_registry_storage(manager), "append_channel_record", save)
        require_registry_storage(manager).close()
    restored = HierarchyManager()
    channel = require_channel(restored, "durable")
    assert [event["entity_id"] for event in channel.ledger.current_block_events] == [
        "shared" if same_event else ("first" if accepted[0] else "second")
    ]
    assert channel.event_statistics["total_events"] == 1
    require_registry_storage(restored).close()


def test_channel_http_retry_survives_finalization_and_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        HierarchyManager, "_create_storage",
        staticmethod(lambda: SQLiteAdapter(str(tmp_path / "retry.sqlite"))),
    )
    manager: HierarchyManager = HierarchyManager()
    manager.create_organization("org", "Organization", ["admin"])
    channel = manager.create_channel("retries", ["org"])
    key_manager = KeyManager()
    key = key_manager.create_key(user_id="admin", permissions=["events", "chains"])
    outsider = key_manager.create_key(user_id="outsider", permissions=["chains"])
    verifier = APIKeyVerifier({"enabled": True, "key_location": "header", "key_name": "x-api-key"})
    verifier.key_manager = key_manager
    app = FastAPI()
    app.state.auth_verifier = verifier
    app.include_router(router)
    app.dependency_overrides[get_hierarchy_manager] = lambda: manager
    path = "/channels/retries/organizations/org/events"
    status_path = "/channels/retries/events/status"
    params = {"event_id": "stable-id"}
    headers = {"x-api-key": key}
    body = {"entity_id": "item", "event_type": "created", "event_id": "stable-id", "details": {"status": "new"}}
    broadcast = AsyncMock()
    monkeypatch.setattr("hierachain.api.ledger.events.ws_manager.broadcast_channel_event", broadcast)

    with TestClient(app) as client:
        for _ in range(2):
            response = client.post(path, json=body, headers=headers)
            assert response.status_code == 200, response.text
            assert response.json()["event_id"] == "stable-id"
        assert len(channel.ledger.current_block_events) == 1
        assert client.get(status_path, params=params, headers=headers).json()["status"] == "pending"
        denied = client.get(status_path, params=params, headers={"x-api-key": outsider})
        assert denied.status_code == 403
        assert channel.finalize_block() is not None
        manager.close()
        manager = HierarchyManager()
        restored_channel = require_channel(manager, "retries")
        retried = client.post(path, json=body, headers=headers)
        assert retried.status_code == 200, retried.text
        assert retried.json()["event_id"] == "stable-id"
        assert client.get(status_path, params=params, headers=headers).json()["status"] == "ordered"
        conflict = client.post(path, json={**body, "details": {"status": "changed"}}, headers=headers)
        assert conflict.status_code == 409, conflict.text
        invalid = client.post(path, json={**body, "event_id": " "}, headers=headers)
        assert invalid.status_code == 422, invalid.text
        assert restored_channel.ledger.current_block_events == []
        assert restored_channel.event_statistics["total_events"] == 1
    broadcast.assert_awaited_once()


def test_channel_http_rejects_failed_storage_without_accepting_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        HierarchyManager, "_create_storage",
        staticmethod(lambda: SQLiteAdapter(str(tmp_path / "channel-failure.sqlite"))),
    )
    manager = HierarchyManager()
    manager.create_organization("org", "Organization", ["admin"])
    channel = manager.create_channel("durable", ["org"])
    keys = KeyManager()
    key = keys.create_key("admin", permissions=["events"])
    verifier = APIKeyVerifier({"enabled": True, "key_location": "header", "key_name": "x-api-key"})
    verifier.key_manager = keys
    app = FastAPI()
    app.state.auth_verifier = verifier
    app.include_router(router)
    app.dependency_overrides[get_hierarchy_manager] = lambda: manager
    monkeypatch.setattr(require_registry_storage(manager), "append_channel_record", lambda *_args, **_kwargs: False)
    with TestClient(app) as client:
        response = client.post(
            "/channels/durable/organizations/org/events", headers={"x-api-key": key},
            json={"entity_id": "not-accepted", "event_type": "created"},
        )
        assert response.status_code == 503, response.text
    assert channel.ledger.current_block_events == []
    assert channel.event_statistics["total_events"] == 0
    require_registry_storage(manager).close()
    restored = HierarchyManager()
    assert require_channel(restored, "durable").ledger.current_block_events == []
    require_registry_storage(restored).close()


def test_channel_event_submission_broadcasts_to_websocket_subscribers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from hierachain.api.ledger import events as events_module

    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(lambda: None))
    manager = HierarchyManager()
    manager.create_organization("org", "Organization", ["admin"])
    manager.create_channel("broadcast", ["org"])
    keys = KeyManager()
    key = keys.create_key("admin", permissions=["events"])
    verifier = APIKeyVerifier(
        {"enabled": True, "key_location": "header", "key_name": "x-api-key"}
    )
    verifier.key_manager = keys
    broadcasts: list[tuple[str, dict[str, object]]] = []

    async def broadcast_event(chain_name: str, event_data: dict[str, object]) -> None:
        broadcasts.append((chain_name, event_data))

    monkeypatch.setattr(
        events_module, "ws_manager", SimpleNamespace(broadcast_channel_event=broadcast_event)
    )
    app = FastAPI()
    app.state.auth_verifier = verifier
    app.include_router(router)
    app.dependency_overrides[get_hierarchy_manager] = lambda: manager
    with TestClient(app) as client:
        response = client.post(
            "/channels/broadcast/organizations/org/events",
            headers={"x-api-key": key},
            json={"entity_id": "live", "event_type": "created"},
        )
        assert response.status_code == 200, response.text
        event_id = response.json()["event_id"]

    assert len(broadcasts) == 1
    chain_name, payload = broadcasts[0]
    assert chain_name == "broadcast"
    assert event_id and payload["event_id"] == event_id
    assert payload["entity_id"] == "live"
    assert payload["event"] == "created"
    assert payload["submitted_by"] == "admin"


def test_private_collection_data_survives_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HRC_PRIVATE_COLLECTION_KEY", "83" * 32)
    monkeypatch.setattr(
        HierarchyManager, "_create_storage",
        staticmethod(lambda: SQLiteAdapter(str(tmp_path / "private.sqlite"))),
    )
    manager = HierarchyManager()
    manager.create_organization("org", "Organization", ["admin"])
    channel = manager.create_channel("private", ["org"])
    assert channel.create_private_collection(
        "records", ["org"], {"endorsement_policy": "ANY", "block_to_purge": 0}
    )
    assert channel.private_collections["records"].add_data(
        "record-1", {"value": 42}, {"endorsements": ["org"]}, "org"
    )
    registry = load_registry_snapshot(require_registry_storage(manager))
    snapshot = registry["channels"]["private"]["private_collections"]["records"]
    assert "encryption_key" not in snapshot
    assert "wrapped_key" in snapshot
    manager.close()

    with monkeypatch.context() as wrong_key:
        wrong_key.setenv("HRC_PRIVATE_COLLECTION_KEY", "41" * 32)
        with pytest.raises(RuntimeError, match="Could not authenticate the stored private collection key"):
            HierarchyManager()

    restored = HierarchyManager()
    restored_channel = restored.get_channel("private")
    assert restored_channel is not None
    assert restored_channel.private_collections["records"].get_data(
        "record-1", "org"
    ) == {"value": 42}
    restored.close()


def test_legacy_private_collection_is_rekeyed_on_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HRC_PRIVATE_COLLECTION_KEY", "83" * 32)
    monkeypatch.setattr(
        HierarchyManager, "_create_storage",
        staticmethod(lambda: SQLiteAdapter(str(tmp_path / "legacy-private.sqlite"))),
    )
    manager = HierarchyManager()
    manager.create_organization("org", "Organization", ["admin"])
    channel = manager.create_channel("private", ["org"])
    assert channel.create_private_collection("records", ["org"], {"endorsement_policy": "ANY"})
    collection = channel.private_collections["records"]
    assert collection.add_data("record-1", {"value": 42}, {"endorsements": ["org"]}, "org")
    legacy = load_registry_snapshot(require_registry_storage(manager))
    previous_revision = legacy["_revision"]
    legacy["_revision"] = uuid4().hex
    legacy.pop("_private_collection_key_version")
    legacy["channels"]["private"]["private_collections"]["records"] = collection.snapshot()
    assert require_registry_storage(manager).save_hierarchy_registry(legacy, expected_revision=previous_revision)
    manager.close()

    restored = HierarchyManager()
    migrated = require_channel(restored, "private").private_collections["records"]
    assert migrated.encryption_key != collection.encryption_key
    assert migrated.get_data("record-1", "org") == {"value": 42}
    state = load_registry_snapshot(require_registry_storage(restored))
    assert state["_private_collection_key_version"] == 1
    assert "encryption_key" not in state["channels"]["private"]["private_collections"]["records"]


@pytest.mark.asyncio
async def test_channel_delivery_checks_current_role_even_with_a_same_named_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(lambda: None))
    manager = HierarchyManager()
    manager.create_organization("org", "Organization", ["admin"])
    name = manager.main_chain.name
    manager.create_channel(name, ["org"], {"read": "ADMIN"})
    monkeypatch.setattr(endpoints, "get_hierarchy_manager", lambda: manager)
    streams = WebSocketManager()
    sockets = {user_id: AsyncMock() for user_id in ("admin", "other")}

    for user_id, websocket in sockets.items():
        context = {"user_id": user_id}
        await streams.connect(
            user_id, websocket, name,
            authorize_chain=lambda resource, ctx=context: endpoints._can_stream_chain(resource, ctx),
            authorize_resource=lambda resource, is_channel, ctx=context: endpoints._can_deliver(
                resource, is_channel, ctx,
            ),
        )

    await streams.broadcast_channel_event(name, {"entity_id": "private"})
    sockets["admin"].send_text.assert_awaited_once()
    sockets["other"].send_text.assert_not_awaited()
    manager.organizations["org"].members.pop("admin")
    await streams.broadcast_channel_event(name, {"entity_id": "private"})
    sockets["admin"].send_text.assert_awaited_once()

    await streams.broadcast_event(name, {"entity_id": "shared"})
    sockets["other"].send_text.assert_awaited_once()


def test_channel_finalizes_below_batch_size_after_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(lambda: None))
    manager = HierarchyManager()
    manager.create_organization("org", "Organization", ["admin"])
    channel = manager.create_channel("orders", ["org"], {"batch_timeout": 0.02, "block_size": 10})
    finalized = Event()
    original_finalize = channel.ledger.finalize_block

    def finalize() -> Block | None:
        block = original_finalize()
        finalized.set()
        return block

    monkeypatch.setattr(channel.ledger, "finalize_block", finalize)
    assert channel.submit_event({"entity_id": "order", "event": "created"}, "org", submitter_user_id="admin")
    assert finalized.wait(5)
    events = channel.query_events({"entity_id": "order"}, "org")
    assert events and events[0]["event"] == "created"
