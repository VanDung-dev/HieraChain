"""Real backend and HTTP contracts for shared registry revisions and access state."""

import os
import threading
import uuid
from collections.abc import Iterator, Mapping
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Never, TypedDict, Unpack, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hierachain.adapters.database import redis_adapter
from hierachain.adapters.database.contract import ChannelLedgerSuffix
from hierachain.adapters.database.postgres_adapter import PostgresAdapter
from hierachain.adapters.database.redis_ledger import RedisLedgerAdapter
from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter
from hierachain.api.business.router import business_router
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.config.serialization import dumps_json
from hierachain.core.block import Block, BlockSnapshot
from hierachain.domains.chains.domain_chain import DomainChain
from hierachain.hierarchical import HierarchyManager
from hierachain.hierarchical.channel import Channel
from hierachain.hierarchical.channel.types import ChannelEventResult
from hierachain.security.key_manager import KeyManager
from hierachain.security.verify.api_key_verifier import APIKeyVerifier
from tests.support.infra import load_registry_snapshot, require_channel, require_registry_storage, synchronize_call


class RegistrySaveOptions(TypedDict, total=False):
    expected_revision: str | None
    channel_ledgers: Mapping[str, object] | None


@pytest.fixture(params=["sqlite", "postgres", "redis"])
def managers(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[HierarchyManager, HierarchyManager]]:
    monkeypatch.chdir(tmp_path)
    backend = request.param
    if backend == "sqlite":
        def cleanup() -> None:
            pass
        def factory() -> SQLiteAdapter:
            return SQLiteAdapter(str(tmp_path / "registry.db"))
    elif backend == "postgres":
        url = os.getenv("HRC_TEST_POSTGRES_URL", "")
        if not url:
            pytest.skip("HRC_TEST_POSTGRES_URL is required")
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import make_conninfo
        schema = "hrc_registry_" + uuid.uuid4().hex
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        isolated_url = make_conninfo(url, options=f"-csearch_path={schema}")
        def cleanup() -> None:
            with psycopg.connect(url, autocommit=True) as conn:
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
        def factory() -> PostgresAdapter:
            return PostgresAdapter(isolated_url)
    else:
        port = os.getenv("HRC_TEST_REDIS_PORT", "")
        if not port:
            pytest.skip("HRC_TEST_REDIS_PORT is required")
        prefix = "hrc_registry_" + uuid.uuid4().hex
        monkeypatch.setattr(redis_adapter, "_KEY_PREFIX", prefix)
        def factory() -> RedisLedgerAdapter:
            return RedisLedgerAdapter(port=int(port), db=14)
        def cleanup() -> None:
            # Cleanup must also work when the ledger durability check rejects setup.
            store = redis_adapter.RedisStorageAdapter(port=int(port), db=14)
            try:
                keys = list(store.client.scan_iter(match=prefix + ":*"))
                if keys:
                    store.client.delete(*keys)
            finally:
                store.close()
    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(factory))
    instances: list[HierarchyManager] = []
    try:
        for _ in range(2):
            instances.append(HierarchyManager("registry-main"))
        yield instances[0], instances[1]
    finally:
        for manager in instances:
            manager.close()
        cleanup()


def _name() -> str:
    return "registry-" + uuid.uuid4().hex[:12]


def _app(manager: HierarchyManager, verifier: APIKeyVerifier) -> FastAPI:
    app = FastAPI()
    app.state.auth_verifier = verifier
    app.include_router(business_router)
    def current_manager() -> HierarchyManager:
        return manager
    app.dependency_overrides[get_hierarchy_manager] = current_manager
    return app


def test_chain_access_refresh_revocation_and_restart(
    managers: tuple[HierarchyManager, HierarchyManager],
) -> None:
    first, second = managers
    org_id, chain_name = _name(), _name()
    first.create_organization(org_id, org_id, ["alice"])
    first.sub_chains[chain_name] = cast(DomainChain, SimpleNamespace(shutdown=lambda: None))
    assert first.assign_organization_to_chain(org_id, chain_name, permissions=["read"])
    assert second.can_access_chain(chain_name, "alice", "read")
    assert not second.can_access_chain(chain_name, "alice", "write")
    assert first.assign_organization_to_chain(org_id, chain_name, permissions=["write"])
    assert not second.can_access_chain(chain_name, "alice", "read")
    assert second.can_access_chain(chain_name, "alice", "write")
    restarted = HierarchyManager("registry-main")
    try:
        assert restarted.can_access_chain(chain_name, "alice", "write")
        assert first.revoke_organization_from_chain(org_id, chain_name)
        assert not restarted.can_access_chain(chain_name, "alice", "write")
        assert second.get_chain_access(chain_name) == {}
        assert load_registry_snapshot(require_registry_storage(first))["chain_access"][chain_name] == {}
    finally:
        restarted.close()


def test_concurrent_chain_assignments_preserve_both_grants(
    managers: tuple[HierarchyManager, HierarchyManager], monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = managers
    chain_name = _name()
    org_ids = [_name(), _name()]
    for org_id, user_id in zip(org_ids, ("alice", "bob")):
        first.create_organization(org_id, org_id, [user_id])
    barrier = threading.Barrier(2)
    errors: list[Exception] = []
    for manager in managers:
        manager.sub_chains[chain_name] = cast(DomainChain, SimpleNamespace(shutdown=lambda: None))
        original = require_registry_storage(manager).save_hierarchy_registry

        monkeypatch.setattr(
            require_registry_storage(manager), "save_hierarchy_registry",
            synchronize_call(original, barrier, once=True),
        )

    def assign(manager: HierarchyManager, org_id: str) -> None:
        try:
            assert manager.assign_organization_to_chain(org_id, chain_name, permissions=["read"])
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=assign, args=(manager, org_id))
               for manager, org_id in zip(managers, org_ids)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert all(not thread.is_alive() for thread in threads)
    assert not errors
    grants = second.get_chain_access(chain_name)
    assert grants is not None and set(grants) == set(org_ids)
    assert second.can_access_chain(chain_name, "alice", "read")
    assert second.can_access_chain(chain_name, "bob", "read")


def test_chain_access_fails_closed_on_backend_error(
    managers: tuple[HierarchyManager, HierarchyManager], monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = managers
    org_id, chain_name = _name(), _name()
    first.create_organization(org_id, org_id, ["alice"])
    first.sub_chains[chain_name] = cast(DomainChain, SimpleNamespace(shutdown=lambda: None))
    assert first.assign_organization_to_chain(org_id, chain_name)
    assert second.can_access_chain(chain_name, "alice", "read")

    def unavailable() -> None:
        raise RuntimeError("backend unavailable")

    monkeypatch.setattr(require_registry_storage(second), "load_hierarchy_registry", unavailable)
    with pytest.raises(RuntimeError, match="backend unavailable"):
        second.can_access_chain(chain_name, "alice", "read")
    monkeypatch.setattr(require_registry_storage(second), "load_hierarchy_registry", lambda: None)
    with pytest.raises(RuntimeError, match="registry is missing"):
        second.can_access_chain(chain_name, "alice", "read")


def test_authenticated_workers_preserve_organizations_and_read_fresh_state(
    managers: tuple[HierarchyManager, HierarchyManager],
) -> None:
    key_manager = KeyManager()
    key = key_manager.create_key("admin", ["chains", "organizations:manage"])
    verifier = APIKeyVerifier({"enabled": True, "key_location": "header", "key_name": "x-api-key",
                               "cache_ttl": 0}, key_manager=key_manager)
    apps = [_app(manager, verifier) for manager in managers]
    first_id, second_id = _name(), _name()
    try:
        with TestClient(apps[0]) as first, TestClient(apps[1]) as second:
            headers = {"x-api-key": key}
            assert first.post("/api/business/organizations", headers=headers,
                              json={"org_id": first_id, "ca_config": {}}).status_code == 200
            assert second.get(f"/api/business/organizations/{first_id}", headers=headers).status_code == 200
            assert second.post("/api/business/organizations", headers=headers,
                               json={"org_id": second_id, "ca_config": {}}).status_code == 200
            assert first.get(f"/api/business/organizations/{second_id}", headers=headers).status_code == 200
        state = load_registry_snapshot(require_registry_storage(managers[0]))
        assert {first_id, second_id} <= set(state["organizations"])
    finally:
        key_manager.key_cache.clear()
        key_manager.permission_cache.clear()


def test_concurrent_member_registration_retries_with_latest_snapshot(
    managers: tuple[HierarchyManager, HierarchyManager], monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = managers
    org_id = _name()
    first.create_organization(org_id, org_id, ["admin"])
    barrier = threading.Barrier(2)
    errors: list[Exception] = []
    for manager in managers:
        original = require_registry_storage(manager).save_hierarchy_registry
        monkeypatch.setattr(
            require_registry_storage(manager), "save_hierarchy_registry",
            synchronize_call(original, barrier, once=True),
        )
    def register(manager: HierarchyManager, member_id: str) -> None:
        try:
            manager.register_organization_member(
                org_id, member_id, {"user_id": member_id, "org_id": org_id, "role": "member"}, "member",
            )
        except Exception as exc:
            errors.append(exc)
    threads = [threading.Thread(target=register, args=(manager, member_id))
               for manager, member_id in zip(managers, ("alice", "bob"))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert all(not thread.is_alive() for thread in threads)
    assert not errors
    organization = second.get_organization(org_id)
    assert organization is not None and {"admin", "alice", "bob"} <= set(organization.members)


def test_held_channel_refreshes_policy_and_fails_closed_on_read_error(
    managers: tuple[HierarchyManager, HierarchyManager], monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = managers
    org_id, channel_id = _name(), _name()
    first.create_organization(org_id, org_id, ["admin"])
    first.register_organization_member(
        org_id, "member", {"user_id": "member", "org_id": org_id, "role": "member"}, "member",
    )
    writer = first.create_channel(channel_id, [org_id], {"write": "MEMBER"})
    held = require_channel(second, channel_id)
    event = {"entity_id": "item", "event": "created"}
    assert held.submit_event(event, org_id, submitter_user_id="member")
    assert writer.update_channel_policy({"write": "ADMIN"}, [org_id])
    assert not held.submit_event(event, org_id, submitter_user_id="member")
    assert held.event_statistics["total_events"] == 1
    assert second.get_channel(channel_id) is held
    def fail_read() -> None:
        raise RuntimeError("backend unavailable")
    monkeypatch.setattr(require_registry_storage(second), "load_hierarchy_registry", fail_read)
    with pytest.raises(RuntimeError, match="backend unavailable"):
        held.submit_event(event, org_id, submitter_user_id="admin")
    monkeypatch.setattr(require_registry_storage(second), "load_hierarchy_registry", lambda: None)
    with pytest.raises(RuntimeError, match="registry is missing"):
        held.submit_event(event, org_id, submitter_user_id="admin")
    assert held.event_statistics["total_events"] == 1


def test_channel_policy_conflict_rolls_back_without_overwriting_remote_policy(
    managers: tuple[HierarchyManager, HierarchyManager], monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = managers
    org_id, channel_id = _name(), _name()
    first.create_organization(org_id, org_id, ["admin"])
    writer = first.create_channel(channel_id, [org_id], {"write": "MEMBER"})
    held = require_channel(second, channel_id)
    save = require_registry_storage(second).save_hierarchy_registry
    def race(state: Mapping[str, object], **kwargs: Unpack[RegistrySaveOptions]) -> bool:
        assert writer.update_channel_policy({"write": "OPERATOR"}, [org_id])
        return save(state, **kwargs)
    monkeypatch.setattr(require_registry_storage(second), "save_hierarchy_registry", race)
    assert not held.update_channel_policy({"write": "ADMIN"}, [org_id])
    assert not held.ledger.current_block_events
    assert second.get_channel(channel_id) is held
    assert held.policy.write_policy == "OPERATOR"


def test_legacy_sqlite_registry_is_upgraded_without_losing_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    def factory() -> SQLiteAdapter:
        return SQLiteAdapter(str(tmp_path / "legacy.db"))
    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(factory))
    seed = HierarchyManager("legacy-main")
    try:
        seed.create_organization("existing-org", "existing-org", ["admin"])
        legacy = load_registry_snapshot(require_registry_storage(seed))
        legacy.pop("_revision")
    finally:
        seed.transaction_manager.journal.close()
        require_registry_storage(seed).close()
    store = factory()
    store.update_state("hierarchy_registry", dumps_json(legacy), "")
    store.close()
    manager = HierarchyManager("legacy-main")
    try:
        manager.create_organization("legacy-org", "legacy-org")
        state = load_registry_snapshot(require_registry_storage(manager))
        assert state["_revision"]
        assert set(state["organizations"]) == {"existing-org", "legacy-org"}
        assert state["organizations"]["existing-org"]["members"]["admin"]["role"] == "admin"
    finally:
        manager.transaction_manager.journal.close()
        require_registry_storage(manager).close()


def test_backend_rejects_stale_and_missing_registry_revision(
    managers: tuple[HierarchyManager, HierarchyManager],
) -> None:
    first, second = managers
    org_id = _name()
    first.create_organization(org_id, org_id)
    original = load_registry_snapshot(require_registry_storage(first))
    revision = original["_revision"]
    state = deepcopy(original)
    state["_revision"] = uuid.uuid4().hex
    assert require_registry_storage(first).save_hierarchy_registry(state, expected_revision=revision)
    stale = deepcopy(original)
    stale["_revision"] = uuid.uuid4().hex
    assert not require_registry_storage(second).save_hierarchy_registry(stale, expected_revision=revision)
    assert not require_registry_storage(second).save_hierarchy_registry(stale)
    assert load_registry_snapshot(require_registry_storage(second)) == state


def test_http_member_retry_rechecks_admin_after_permission_withdrawal(
    managers: tuple[HierarchyManager, HierarchyManager], monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = managers
    org_id = _name()
    first.create_organization(org_id, org_id, ["admin"])
    key_manager = KeyManager()
    key = key_manager.create_key("admin", ["chains"])
    verifier = APIKeyVerifier({"enabled": True, "key_location": "header", "key_name": "x-api-key",
                               "cache_ttl": 0}, key_manager=key_manager)
    original_save = require_registry_storage(second).save_hierarchy_registry
    def withdraw_before_save(state: Mapping[str, object], **kwargs: Unpack[RegistrySaveOptions]) -> bool:
        org = first.get_organization(org_id)
        assert org is not None
        org.members["admin"]["role"] = "member"
        org.members["admin"]["identity"]["role"] = "member"
        assert first._persist_hierarchy_registry()
        return original_save(state, **kwargs)
    monkeypatch.setattr(require_registry_storage(second), "save_hierarchy_registry", withdraw_before_save)
    try:
        with TestClient(_app(second, verifier)) as client:
            response = client.post(f"/api/business/organizations/{org_id}/members",
                                   headers={"x-api-key": key},
                                   json={"member_id": "unauthorized-member", "role": "member"})
            assert response.status_code == 403, response.text
        organization = second.get_organization(org_id)
        assert organization is not None and "unauthorized-member" not in organization.members
        registry = load_registry_snapshot(require_registry_storage(first))
        assert "unauthorized-member" not in registry["organizations"][org_id]["members"]
    finally:
        key_manager.key_cache.clear()
        key_manager.permission_cache.clear()


def test_channel_append_and_finalize_do_not_rewrite_registry_or_old_blocks(
    managers: tuple[HierarchyManager, HierarchyManager], monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = managers
    org_id, channel_id = _name(), _name()
    first.create_organization(org_id, org_id, ["admin"])
    channel = first.create_channel(channel_id, [org_id])
    other = first.create_channel(_name(), [org_id])
    assert channel.submit_event({"entity_id": "old", "event": "created"}, org_id, submitter_user_id="admin")
    old_block = channel.finalize_block()
    metadata = load_registry_snapshot(require_registry_storage(first))
    assert all("ledger" not in saved for saved in metadata["channels"].values())

    def unexpected(*_args: object, **_kwargs: object) -> Never:
        pytest.fail("A channel append must not serialize history or save registry metadata")

    monkeypatch.setattr(channel.ledger, "snapshot", unexpected)
    monkeypatch.setattr(other.ledger, "snapshot", unexpected)
    serialize = Block.to_dict
    def serialize_new(block: Block) -> BlockSnapshot:
        assert block is not old_block, "Must not reserialize committed history"
        return serialize(block)
    monkeypatch.setattr(Block, "to_dict", serialize_new)
    monkeypatch.setattr(require_registry_storage(first), "save_hierarchy_registry", unexpected)
    assert channel.submit_event({"entity_id": "new", "event": "created"}, org_id, submitter_user_id="admin")
    assert channel.finalize_block() is not None
    assert load_registry_snapshot(require_registry_storage(first)) == metadata
    remote = require_channel(second, channel_id)
    assert remote.ledger.height == 2
    assert remote.event_statistics["total_events"] == 2

    calls = []
    load = require_registry_storage(second).load_channel_records
    def suffix(channel_id: str, *, after_sequence: int = 0) -> ChannelLedgerSuffix:
        result = load(channel_id, after_sequence=after_sequence)
        calls.append((after_sequence, len(result["records"])))
        return result
    monkeypatch.setattr(require_registry_storage(second), "load_channel_records", suffix)
    assert channel.submit_event({"entity_id": "suffix", "event": "created"}, org_id, submitter_user_id="admin")
    second.get_channel(channel_id)
    second.get_channel(channel_id)
    assert calls == [(5, 1), (6, 0)]
    assert remote.event_statistics["total_events"] == 3


def test_appends_to_different_channels_do_not_conflict_on_registry_revision(
    managers: tuple[HierarchyManager, HierarchyManager], monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = managers
    org_id = _name()
    first.create_organization(org_id, org_id, ["admin"])
    channels = [first.create_channel(_name(), [org_id]) for _ in range(2)]
    remote = require_channel(second, channels[1].channel_id)
    barrier = threading.Barrier(2)
    errors = []
    for manager in managers:
        append = require_registry_storage(manager).append_channel_record
        monkeypatch.setattr(
            require_registry_storage(manager), "append_channel_record", synchronize_call(append, barrier)
        )
    def submit(channel: Channel) -> None:
        try:
            assert channel.submit_event({"entity_id": "item", "event": "created"}, org_id,
                                        submitter_user_id="admin")
        except Exception as exc:
            errors.append(exc)
    threads = [threading.Thread(target=submit, args=(channel,)) for channel in (channels[0], remote)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert all(not thread.is_alive() for thread in threads)
    assert not errors


def test_channel_append_rejects_access_revision_revoked_after_authorization(
    managers: tuple[HierarchyManager, HierarchyManager], monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = managers
    org_id, channel_id = _name(), _name()
    first.create_organization(org_id, org_id, ["admin"])
    first.register_organization_member(
        org_id, "member", {"user_id": "member", "org_id": org_id, "role": "member"}, "member",
    )
    first.create_channel(channel_id, [org_id], {"write": "MEMBER"})
    held = require_channel(second, channel_id)
    initial_records = require_registry_storage(first).load_channel_records(channel_id)
    append = require_registry_storage(second).append_channel_record
    append_attempts: list[bool] = []

    def revoke(
        active_channel_id: str, record: dict[str, object], *,
        expected_sequence: int, expected_registry_revision: str | None,
    ) -> bool:
        registry = load_registry_snapshot(require_registry_storage(first))
        assert expected_registry_revision == registry["_revision"]
        assert expected_sequence == initial_records["revision"]
        registry["channels"][channel_id]["policy"]["write"] = "ADMIN"
        registry["_revision"] = uuid.uuid4().hex
        assert require_registry_storage(first).save_hierarchy_registry(
            registry, expected_revision=expected_registry_revision
        )
        accepted = append(
            active_channel_id, record, expected_sequence=expected_sequence,
            expected_registry_revision=expected_registry_revision,
        )
        append_attempts.append(accepted)
        return accepted

    monkeypatch.setattr(require_registry_storage(second), "append_channel_record", revoke)
    event = {"entity_id": "denied", "event": "created"}
    assert held.submit_event_result(event, org_id, submitter_user_id="member") is ChannelEventResult.DENIED
    assert held.event_statistics["total_events"] == 0
    assert not held.ledger.current_block_events
    assert not held.submit_event(event, org_id, submitter_user_id="member")
    assert append_attempts == [False]
    assert require_registry_storage(first).load_channel_records(channel_id) == initial_records


def test_legacy_embedded_channel_ledger_migrates_with_signed_blocks_and_pending_events(
    managers: tuple[HierarchyManager, HierarchyManager],
) -> None:
    first, second = managers
    org_id, channel_id = _name(), _name()
    first.create_organization(org_id, org_id, ["admin"])
    storage = require_registry_storage(first)
    # Construct the old embedded format without initializing a durable channel stream.
    first.storage = None
    try:
        channel: Channel | None = first.create_channel(channel_id, [org_id])
        assert channel.submit_event({"entity_id": "committed", "event": "created"}, org_id,
                                    submitter_user_id="admin")
        block = channel.finalize_block()
        assert channel.submit_event({"entity_id": "pending", "event": "created"}, org_id,
                                    submitter_user_id="admin")
        legacy = first._hierarchy_registry_snapshot()
        legacy.pop("_channel_ledger_version")
        legacy["channels"][channel_id]["ledger"] = channel.ledger.snapshot()
        legacy["channels"] = {channel_id: legacy["channels"][channel_id]}
        legacy["_revision"] = uuid.uuid4().hex
    finally:
        first.storage = storage
    revision = load_registry_snapshot(storage)["_revision"]
    assert storage.save_hierarchy_registry(legacy, expected_revision=revision)
    restored = require_channel(second, channel_id)
    assert block is not None
    assert restored.ledger.last_block_hash == block.hash
    assert restored.ledger.current_block_events[0]["entity_id"] == "pending"
    assert restored.event_statistics["total_events"] == 2
    metadata = load_registry_snapshot(storage)
    assert metadata["_channel_ledger_version"] == 1
    assert "ledger" not in metadata["channels"][channel_id]
    assert restored.submit_event({"entity_id": "after-migration", "event": "created"}, org_id,
                                 submitter_user_id="admin")
    assert restored.finalize_block() is not None
    restarted = HierarchyManager("registry-main")
    try:
        channel = require_channel(restarted, channel_id)
        assert channel.ledger.height == 2
        assert not channel.ledger.current_block_events
        assert channel.event_statistics["total_events"] == 3
    finally:
        restarted.close()


def test_channel_refresh_fails_closed_on_missing_durable_suffix(
    managers: tuple[HierarchyManager, HierarchyManager], monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = managers
    org_id, channel_id = _name(), _name()
    first.create_organization(org_id, org_id, ["admin"])
    writer = first.create_channel(channel_id, [org_id])
    held = require_channel(second, channel_id)
    assert writer.submit_event({"entity_id": "durable", "event": "created"}, org_id, submitter_user_id="admin")
    def missing(*_args: object, **_kwargs: object) -> ChannelLedgerSuffix:
        return {"revision": 2, "records": []}
    monkeypatch.setattr(require_registry_storage(second), "load_channel_records", missing)
    with pytest.raises(RuntimeError, match="ledger suffix"):
        held.submit_event({"entity_id": "not-accepted", "event": "created"}, org_id, submitter_user_id="admin")
    assert held.event_statistics["total_events"] == 0
    assert not held.ledger.current_block_events


def test_invalid_signed_suffix_leaves_ledger_and_counters_unchanged(
    managers: tuple[HierarchyManager, HierarchyManager], monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = managers
    org_id, channel_id = _name(), _name()
    first.create_organization(org_id, org_id, ["admin"])
    writer = first.create_channel(channel_id, [org_id])
    held = require_channel(second, channel_id)
    assert writer.submit_event({"entity_id": "durable", "event": "created"}, org_id, submitter_user_id="admin")
    assert writer.finalize_block() is not None
    load = require_registry_storage(second).load_channel_records
    def tamper(channel_id: str, *, after_sequence: int = 0) -> ChannelLedgerSuffix:
        result = load(channel_id, after_sequence=after_sequence)
        record = result["records"][-1]
        assert isinstance(record, dict)
        data = record["data"]
        assert isinstance(data, dict)
        data["previous_hash"] = "altered"
        return result
    with monkeypatch.context() as patch:
        patch.setattr(require_registry_storage(second), "load_channel_records", tamper)
        with pytest.raises(RuntimeError, match="signed channel block history"):
            held.get_channel_info()
        assert held.ledger.height == 0
        assert not held.ledger.current_block_events
        assert held.event_statistics["total_events"] == 0
    held.get_channel_info()
    assert held.ledger.height == 1
    assert held.event_statistics["total_events"] == 1


@pytest.mark.parametrize("finalize", [False, True])
def test_same_channel_concurrent_writers_ack_only_one_durable_change(
    managers: tuple[HierarchyManager, HierarchyManager], monkeypatch: pytest.MonkeyPatch, finalize: bool,
) -> None:
    first, second = managers
    org_id, channel_id = _name(), _name()
    first.create_organization(org_id, org_id, ["admin"])
    channel = first.create_channel(channel_id, [org_id])
    if finalize:
        assert channel.submit_event({"entity_id": "pending", "event": "created"}, org_id,
                                    submitter_user_id="admin")
    channels = [channel, require_channel(second, channel_id)]
    barrier = threading.Barrier(2)
    accepted = []
    originals = []
    for manager in managers:
        append = require_registry_storage(manager).append_channel_record
        originals.append(append)
        monkeypatch.setattr(
            require_registry_storage(manager), "append_channel_record", synchronize_call(append, barrier)
        )
    def change(channel: Channel, entity_id: str) -> None:
        try:
            if finalize:
                accepted.append(channel.finalize_block() is not None)
            else:
                accepted.append(channel.submit_event({"entity_id": entity_id, "event": "created"}, org_id,
                                                      submitter_user_id="admin"))
        except RuntimeError:
            accepted.append(False)
    threads = [threading.Thread(target=change, args=(channel, str(index)))
               for index, channel in enumerate(channels)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert all(not thread.is_alive() for thread in threads)
    assert sorted(accepted) == [False, True]
    for manager, append in zip(managers, originals):
        monkeypatch.setattr(require_registry_storage(manager), "append_channel_record", append)
        recovered = require_channel(manager, channel_id)
        assert recovered.event_statistics["total_events"] == 1
        assert recovered.ledger.height == int(finalize)
        assert len(recovered.ledger.current_block_events) == int(not finalize)
