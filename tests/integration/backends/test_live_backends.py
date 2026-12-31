"""P2 acceptance paths against isolated PostgreSQL 16 and Redis 7."""

import asyncio
import json
import os
import secrets
import subprocess
import sys
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event
from types import SimpleNamespace
from typing import cast
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
import redis
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import sql

from hierachain.adapters.database.auth_state import (
    RedisApiStateStore,
    RedisLockoutStore,
    RedisRevocationStore,
    SQLiteRevocationStore,
)
from hierachain.adapters.database.postgres_adapter import PostgresAdapter
from hierachain.adapters.database.redis_ledger import RedisLedgerAdapter
from hierachain.adapters.database.sql_types import SQLConnection
from hierachain.api import server
from hierachain.api.middleware import add_rate_limit
from hierachain.config.settings import BruteForceConfig, Settings
from hierachain.config.settings import settings as runtime_settings
from hierachain.consensus.ordering.service import OrderingService
from hierachain.consensus.ordering.types import JOURNAL_ADMITTED_AT, OrderingStatus
from hierachain.core.block import Block, BlockSnapshot
from hierachain.core.block_verifier import sign_block
from hierachain.core.identity_loader import load_node_identity
from hierachain.hierarchical.hierarchy_manager.base import HierarchyManager
from hierachain.hierarchical.main_chain.base import MainChain
from hierachain.hierarchical.sub_chain.base import SubChain
from hierachain.security.brute_force_protector import BruteForceProtector
from hierachain.security.key_manager import KeyManager
from tests.support.clock import FIXED_NOW, TickingClock
from tests.support.infra import require_event_status

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _deterministic_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    monkeypatch.setattr(time, "time", TickingClock(step=0.01))


@pytest.fixture
def redis_url() -> str:
    url = os.getenv("HRC_P2_TEST_REDIS_URL")
    if not url:
        pytest.skip("Set HRC_P2_TEST_REDIS_URL for the isolated Redis backend")
    redis.from_url(url).ping()
    return url


@pytest.fixture
def postgres_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    base_url = os.getenv("HRC_P2_TEST_POSTGRES_URL")
    if not base_url:
        pytest.skip("Set HRC_P2_TEST_POSTGRES_URL for the isolated PostgreSQL backend")
    parsed = urlsplit(base_url)
    admin_url = urlunsplit(parsed._replace(path="/postgres"))
    db_name = f"p2_accept_{secrets.token_hex(6)}"
    db_url = urlunsplit(parsed._replace(path=f"/{db_name}"))
    with psycopg.connect(admin_url, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))
    monkeypatch.setattr(runtime_settings, "DATABASE_URL", db_url)
    try:
        yield db_url
    finally:
        with psycopg.connect(admin_url, autocommit=True) as connection:
            connection.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(db_name)))


def test_revocation_and_lockout_survive_new_processes(redis_url: str, tmp_path: Path) -> None:
    key = secrets.token_urlsafe(32)
    ip = "192.0.2.123"

    for store_type, location in (
        (SQLiteRevocationStore, str(tmp_path / "revoked.db")),
        (RedisRevocationStore, redis_url),
    ):
        first: BruteForceProtector | RedisRevocationStore | SQLiteRevocationStore = store_type(location)
        second = store_type(location)
        first.revoke(key)
        assert second.is_revoked(key)
        assert store_type(location).is_revoked(key)
        subprocess.run(
            [sys.executable, "-c",
             "import sys; from hierachain.adapters.database import auth_state; "
             "assert getattr(auth_state, sys.argv[1])(sys.argv[2]).is_revoked(sys.argv[3])",
             store_type.__name__, location, key],
            check=True, timeout=10,
        )

    for backend, location in (("sqlite", str(tmp_path / "lockouts.db")), ("redis", redis_url)):
        config: BruteForceConfig = {"storage_backend": backend, "storage_path": location,
                  "redis_url": redis_url, "max_failures": 1, "lockout_duration": 60}
        first = BruteForceProtector(config)
        assert first.record_failure(ip)
        assert BruteForceProtector(config).is_locked_out(ip)
        subprocess.run(
            [sys.executable, "-c",
             "import json, sys, time; "
             "time.time = lambda: float(sys.argv[3]); "
             "from hierachain.security.brute_force_protector import BruteForceProtector; "
             "assert BruteForceProtector(json.loads(sys.argv[1])).is_locked_out(sys.argv[2])",
             json.dumps(config), ip, str(FIXED_NOW)],
            check=True, timeout=10,
        )
        if backend == "redis":
            ttl = redis.from_url(redis_url).ttl(RedisLockoutStore._key(ip))
            assert 0 < ttl <= 60
        first.reset(ip)


def test_redis_nonce_release_is_limited_to_its_reservation(redis_url: str) -> None:
    first = RedisApiStateStore(redis_url)
    second = RedisApiStateStore(redis_url)
    nonce = secrets.token_hex(16)
    previous = first.reserve_nonce(nonce, FIXED_NOW, 30)
    assert previous is not None
    assert second.reserve_nonce(nonce, FIXED_NOW, 30) is None
    first.release_nonce(nonce, previous)
    current = second.reserve_nonce(nonce, FIXED_NOW, 30)
    assert current is not None
    try:
        first.release_nonce(nonce, previous)
        assert first.reserve_nonce(nonce, FIXED_NOW, 30) is None
    finally:
        second.release_nonce(nonce, current)


def test_postgres_ordering_replays_pending_events_once_before_active(
    postgres_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    config = {
        "db_url": postgres_url,
        "chain_name": "ordering-replay",
        "storage_dir": "journal",
        "block_size": 2,
        "batch_size": 2,
        "batch_timeout": 0.1,
    }
    event_ids = ["durable-first", "durable-second"]
    rejected_id = "durably-rejected"
    pending_timestamp = FIXED_NOW
    # Leave acknowledged events only in the journal, without a running processor.
    with monkeypatch.context() as patch:
        patch.setattr(OrderingService, "_start_processing_thread", lambda self: None)
        initial = OrderingService(dict(config))
        try:
            initial.status = OrderingStatus.ACTIVE
            for event_id in event_ids:
                initial.receive_event(
                    {"event_id": event_id, "entity_id": event_id,
                     "event": "created", "timestamp": pending_timestamp},
                    "ordering-replay", "org",
                )
                assert initial.storage_handler.storage.get_event_by_id(event_id) is None
            initial.receive_event(
                {"event_id": rejected_id, "entity_id": rejected_id, "event": "created", "timestamp": 1.0},
                "ordering-replay", "org",
            )
            asyncio.run(initial.processor.process_single_event(initial.pending_events[rejected_id]))
            assert require_event_status(initial, rejected_id)["status"] == "rejected"
        finally:
            initial.shutdown()

    expected_blocks: list[tuple[int, str, str]] | None = None
    lookups: list[str] = []
    get_event_by_id = PostgresAdapter.get_event_by_id

    def record_lookup(
        adapter: PostgresAdapter, event_id: str, *, chain_name: str | None = None
    ) -> dict[str, object] | None:
        lookups.append(event_id)
        return get_event_by_id(adapter, event_id, chain_name=chain_name)

    monkeypatch.setattr(PostgresAdapter, "get_event_by_id", record_lookup)
    for _ in range(2):
        restarted = OrderingService(dict(config))
        try:
            assert restarted.wait_for_active(timeout=5.0)
            assert require_event_status(restarted, rejected_id)["status"] == "rejected"
            blocks = restarted.storage_handler.get_blocks_from_db(0)
            assert len(blocks) == 1
            events = blocks[0].to_event_list()
            assert [event["event_id"] for event in events] == event_ids
            assert all(event["timestamp"] == pending_timestamp for event in events)
            fingerprints = [(block.index, block.hash, block.merkle_root) for block in blocks]
            if expected_blocks is None:
                expected_blocks = fingerprints
            else:
                assert fingerprints == expected_blocks
            with psycopg.connect(postgres_url) as connection:
                rows = connection.execute(
                    "SELECT event_id FROM events WHERE chain_name = %s ORDER BY event_id",
                    (config["chain_name"],),
                ).fetchall()
            assert [row[0] for row in rows] == sorted(event_ids)
        finally:
            restarted.shutdown()
    assert lookups == event_ids


def test_postgres_scopes_event_identity_and_recovers_legacy_storage_rejection(
    postgres_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    base = {"db_url": postgres_url, "block_size": 1, "batch_timeout": 0.1}
    chain_names = ("east", "west")
    configs: list[dict[str, object]] = [{**base, "storage_dir": name, "chain_name": name} for name in chain_names]
    records = [
        {"event_id": "shared", "entity_id": str(config["chain_name"]), "event": "created", "timestamp": FIXED_NOW}
        for config in configs
    ]
    invalid = {**records[0], "event_id": "unrepresentable", "event": "x" * 101}

    for chain_name, config, record in zip(chain_names, configs, records, strict=True):
        service: OrderingService = OrderingService(config.copy())
        try:
            assert service.wait_for_active()
            assert service.receive_event_result(record, chain_name, "org").newly_journaled
            committed = service.get_next_block(timeout=5)
            assert committed is not None and committed.to_event_list() == [record]
            assert require_event_status(service, "shared")["status"] == "ordered"
            assert not service.receive_event_result(record, chain_name, "org").newly_journaled
            if chain_name == "east":
                with pytest.raises(ValueError, match="event_type"):
                    service.receive_event_result(invalid, "east", "org")
                assert not any(row.get("event_id") == invalid["event_id"] for row in service.journal.replay())
                assert service.journal.log_event({
                    **invalid, "channel_id": "east", JOURNAL_ADMITTED_AT: FIXED_NOW,
                })
                assert service.journal.log_event({
                    **record, "event_id": "legacy-valid", "channel_id": "east", JOURNAL_ADMITTED_AT: FIXED_NOW,
                })
        finally:
            service.shutdown()

    for chain_name, config in zip(chain_names, configs, strict=True):
        service = OrderingService(config.copy())
        try:
            assert service.wait_for_active()
            assert require_event_status(service, "shared")["status"] == "ordered"
            stored = service.storage_handler.storage.get_event_by_id("shared", chain_name=chain_name)
            assert stored is not None
            data = stored["data"]
            assert isinstance(data, dict) and data["entity_id"] == chain_name
            if chain_name == "east":
                rejected = service.get_event_status("unrepresentable", require_durable_rejection=True)
                assert rejected is not None and rejected["status"] == "rejected"
                assert require_event_status(service, "legacy-valid")["status"] == "ordered"
        finally:
            service.shutdown()


class _SignedBlockData(BlockSnapshot):
    chain_name: str
    metadata: dict[str, object]


def test_postgres_conflicting_writers_cannot_replace_a_block(postgres_url: str) -> None:
    identity = load_node_identity()
    assert identity is not None
    chain = "append-race"
    first = PostgresAdapter(postgres_url)
    second = PostgresAdapter(postgres_url)

    def data(index: int, previous_hash: str, label: str) -> _SignedBlockData:
        block = Block(index, [{"entity_id": label, "event": "created", "timestamp": 1.0}], previous_hash=previous_hash)
        sign_block(block, identity.node_id, identity.signing_keypair)
        return {**block.to_dict(), "chain_name": chain, "metadata": {
            "creator_id": block.creator_id, "merkle_root": block.merkle_root, "signature": block.signature,
        }}

    try:
        genesis = data(0, "0", "genesis")
        assert first.save_block(genesis)
        choices = [data(1, genesis["hash"], "a"), data(1, genesis["hash"], "b")]
        ready = Barrier(2)

        def save(adapter: PostgresAdapter, block: Mapping[str, object]) -> bool:
            ready.wait(timeout=5)
            return adapter.save_block(block)

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [
                pool.submit(save, adapter, block)
                for adapter, block in zip((first, second), choices, strict=True)
            ]
            results = [attempt.result(timeout=10) for attempt in attempts]
        assert sorted(results) == [False, True]
        winner = choices[results.index(True)]
        assert second.save_block(winner)
        assert not first.save_block(data(3, winner["hash"], "gap"))
        assert not second.save_block(data(2, genesis["hash"], "wrong-parent"))
        stored = first.get_blocks_from_index(0, chain)
        assert [block["hash"] for block in stored] == [genesis["hash"], winner["hash"]]
        assert stored[1]["events"] == winner["events"]
    finally:
        first.close()
        second.close()


def test_postgres_watchdog_recovers_block_after_commit_confirmation_is_lost(
    postgres_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    chain_name = "ordering-unconfirmed"
    service = OrderingService({
        "db_url": postgres_url, "chain_name": chain_name,
        "block_size": 1, "batch_size": 1, "batch_timeout": 0.1,
    })
    try:
        assert service.wait_for_active()
        adapter = service.storage_handler.storage
        assert isinstance(adapter, PostgresAdapter)
        execute_save = adapter._execute_save_block
        attempts: list[dict[str, object]] = []

        def save_without_first_confirmation(conn: SQLConnection, block: dict[str, object]) -> bool:
            attempts.append(block)
            if len(attempts) > 1:
                return execute_save(conn, block)

            def commit() -> None:
                conn.commit()
                raise psycopg.OperationalError("Simulated loss of commit confirmation")

            wrapped = SimpleNamespace(cursor=conn.cursor, commit=commit, rollback=conn.rollback)
            return execute_save(cast(SQLConnection, wrapped), block)

        monkeypatch.setattr(adapter, "_execute_save_block", save_without_first_confirmation)
        event = {"entity_id": "first", "event": "created", "timestamp": FIXED_NOW}
        first_id = service.receive_event(event, chain_name, "org")
        first = service.get_next_block(timeout=10)
        assert first is not None
        assert attempts[0] == attempts[1]
        assert first.to_event_list() == [{**event, "event_id": first_id}]
        assert service.wait_for_active()

        second_id = service.receive_event({**event, "entity_id": "second"}, chain_name, "org")
        second = service.get_next_block(timeout=5)
        assert second is not None and second.index == first.index + 1 and second.previous_hash == first.hash
        assert second.to_event_list()[0]["event_id"] == second_id
        assert [block.hash for block in service.storage_handler.get_blocks_from_db(0)] == [first.hash, second.hash]
    finally:
        service.shutdown()


def test_postgres_ordering_reopens_after_shutdown_during_block_spacing(
    postgres_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    chain_name = "ordering-reopen"
    service = OrderingService({
        "db_url": postgres_url, "chain_name": chain_name,
        "block_size": 1, "batch_size": 1, "batch_timeout": 0.1, "block_spacing": 30,
    })
    try:
        assert service.wait_for_active()
        event = {"entity_id": "first", "event": "created", "timestamp": FIXED_NOW}
        first_id = service.receive_event(event, chain_name, "org")
        first = service.get_next_block(timeout=5)
        assert first is not None
        waiting = Event()
        wait = service.processor.block_manager._wait_for_block_spacing

        async def observed_wait() -> None:
            waiting.set()
            await wait()

        monkeypatch.setattr(service.processor.block_manager, "_wait_for_block_spacing", observed_wait)
        second_id = service.receive_event({**event, "entity_id": "second"}, chain_name, "org")
        assert waiting.wait(5)
        closed_adapter = service.storage_handler.storage
        assert isinstance(closed_adapter, PostgresAdapter)
        assert not closed_adapter.cleanup_old_data(0)
        service.shutdown()
        assert service.status == OrderingStatus.SHUTDOWN
        assert closed_adapter._pool is None

        service.config["block_spacing"] = 0
        service.start()
        assert service.wait_for_active()
        assert service.storage_handler.storage is not closed_adapter
        assert service.receive_event(event, chain_name, "org") == first_id
        assert service.event_pool.empty()
        second = service.get_next_block(timeout=5)
        assert second is not None and second.index == first.index + 1 and second.previous_hash == first.hash
        assert second.to_event_list()[0]["event_id"] == second_id
        assert [block.hash for block in service.storage_handler.get_blocks_from_db(0)] == [first.hash, second.hash]
    finally:
        service.shutdown()


def test_postgres_mainchain_maintenance_persists_signed_history(postgres_url: str) -> None:
    chain = MainChain("maintenance-main")
    chain.consensus.config["block_interval"] = 0
    manager = HierarchyManager.__new__(HierarchyManager)
    manager.main_chain = chain
    storage = PostgresAdapter(postgres_url)
    try:
        assert storage.store_chain(chain)
        chain.proof_storage = storage
        assert chain.register_sub_chain("orders", {"domain_type": "generic"})
        block = manager.finalize_main_chain_block()
        assert block is not None
        assert not chain.pending_events

        restored = HierarchyManager.__new__(HierarchyManager)
        restored.main_chain = MainChain(chain.name)
        restored.main_chain.proof_storage = storage
        restored.storage = storage
        restored._restore_main_chain()
        assert restored.main_chain.get_latest_block().hash == block.hash
        assert restored.main_chain.get_latest_block().signature == block.signature
        assert restored.main_chain.registered_sub_chains == {"orders"}
    finally:
        storage.close()


def test_postgres_subchain_anchors_when_idle(
    postgres_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "postgres")
    monkeypatch.setattr(runtime_settings, "AUTO_PROOF_SUBMISSION", False)
    applied = Event()
    anchored = Event()
    acknowledged = Event()
    event_id = "idle-proof-event"
    add_block = SubChain.add_block
    submit_proof = SubChain.submit_proof_to_main

    def observe_block(chain: SubChain, block: Block) -> bool:
        added = add_block(chain, block)
        if added:
            events = block.to_event_list()
            if any(event.get("event_id") == event_id for event in events):
                applied.set()
            if any(event.get("event") == "proof_submitted" for event in events):
                acknowledged.set()
        return added

    def observe_submission(chain: SubChain, main_chain: MainChain) -> bool:
        succeeded = submit_proof(chain, main_chain)
        if succeeded:
            anchored.set()
        return succeeded

    monkeypatch.setattr(SubChain, "add_block", observe_block)
    monkeypatch.setattr(SubChain, "submit_proof_to_main", observe_submission)
    manager = HierarchyManager("idle-proof-main")
    try:
        assert manager.create_sub_chain("orders", "generic")
        chain = manager.get_sub_chain("orders")
        assert chain is not None
        assert chain.add_event({"event_id": event_id, "entity_id": "order-1", "event": "created"}) == event_id
        assert applied.wait(8)
        tip = chain.get_latest_block()
        assert any(event.get("event_id") == event_id for event in tip.to_event_list())
        chain.last_proof_submission = FIXED_NOW

        manager.configure_auto_proof_submission(True, 1)

        assert anchored.wait(8)
        assert manager.main_chain.verify_proof(tip.hash, chain.name)
        assert manager.main_chain.latest_proofs[chain.name]["latest_block_index"] == tip.index
        assert acknowledged.wait(8)
        report = manager.validate_cross_chain_consistency()["proof_consistency"][chain.name]
        assert report["consistent"] and not report["tip_anchored"]
        assert manager.main_chain.verify_proof(tip.hash, chain.name)
    finally:
        manager.close()


def test_redis_deduplicates_generated_ids_without_scanning_for_new_events(
    redis_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    endpoint = urlsplit(redis_url)
    monkeypatch.setattr(runtime_settings, "REDIS_HOST", endpoint.hostname)
    monkeypatch.setattr(runtime_settings, "REDIS_PORT", endpoint.port)
    monkeypatch.setattr(runtime_settings, "REDIS_DB", int(endpoint.path.removeprefix("/") or "0"))
    chain_name = "redis-generated-ids"
    service = OrderingService({
        "storage_backend": "redis", "chain_name": chain_name,
        "block_size": 1, "batch_size": 1, "batch_timeout": 0.1,
    })
    lookups: list[str] = []
    lookup = RedisLedgerAdapter.get_event_by_id

    def observe_lookup(
        adapter: RedisLedgerAdapter, event_id: str, *, chain_name: str | None = None,
    ) -> dict[str, object] | None:
        lookups.append(event_id)
        return lookup(adapter, event_id, chain_name=chain_name)

    monkeypatch.setattr(RedisLedgerAdapter, "get_event_by_id", observe_lookup)
    try:
        assert service.wait_for_active()
        event = {"entity_id": "first", "event": "created", "timestamp": FIXED_NOW}
        first_id = service.receive_event(event, chain_name, "org")
        first = service.get_next_block(timeout=5)
        assert first is not None
        assert not lookups

        service.shutdown()
        service.start()
        assert service.wait_for_active()
        assert service.receive_event(event, chain_name, "org") == first_id
        second_id = service.receive_event({**event, "entity_id": "second"}, chain_name, "org")
        second = service.get_next_block(timeout=5)
        assert second is not None and second.index == first.index + 1
        assert second.to_event_list()[0]["event_id"] == second_id
        assert lookups == [first_id]
    finally:
        service.shutdown()


def test_redis_rate_limiter_enforces_quota_and_fails_closed(redis_url: str) -> None:
    parsed = redis.from_url(redis_url).connection_pool.connection_kwargs
    settings = Settings()
    settings.RATE_LIMIT_ENABLED = True
    settings.RATE_LIMIT_BACKEND = "redis"
    settings.RATE_LIMIT_REQUESTS_PER_MINUTE = 2
    settings.REDIS_HOST = parsed["host"]
    settings.REDIS_PORT = parsed["port"]
    settings.REDIS_DB = parsed["db"]
    settings.TRUSTED_PROXIES = "testclient"
    app = FastAPI()
    add_rate_limit(app, settings, set())

    @app.get("/probe")
    def probe() -> dict[str, bool]:
        return {"ok": True}

    headers = {"x-forwarded-for": f"198.51.100.{secrets.randbelow(254) + 1}"}
    with TestClient(app) as client:
        assert client.get("/probe", headers=headers).status_code == 200
        assert client.get("/probe", headers=headers).status_code == 200
        assert client.get("/probe", headers=headers).status_code == 429

    # A separate app points at a closed port to exercise the chosen 503 policy.
    settings.REDIS_PORT = 1
    unavailable_app = FastAPI()
    add_rate_limit(unavailable_app, settings, set())

    @unavailable_app.get("/probe")
    def unavailable_probe() -> dict[str, bool]:
        return {"ok": True}

    with TestClient(unavailable_app) as client:
        assert client.get("/probe").status_code == 503


def test_http_lockout_is_shared_across_workers(
    redis_url: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = server.get_settings()
    monkeypatch.setattr(settings, "AUTH_ENABLED", True)
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    monkeypatch.setattr(settings, "get_auth_config", lambda: {
        "enabled": True,
        "brute_force": {"storage_backend": "redis", "redis_url": redis_url,
                        "max_failures": 1, "lockout_duration": 7},
    })
    monkeypatch.setattr(server, "get_settings", lambda: settings)
    apps = [server.create_app(), server.create_app()]
    valid_key = apps[1].state.auth_verifier.key_manager.create_key("p2-tester", ["all"])
    lockouts = RedisLockoutStore(redis_url)
    lockouts.delete("testclient")
    try:
        with TestClient(apps[0]) as first, TestClient(apps[1]) as second:
            assert first.get("/api/ledger/chains", headers={"x-api-key": "invalid"}).status_code == 401
            assert second.get("/api/ledger/chains", headers={"x-api-key": valid_key}).status_code == 429
    finally:
        lockouts.delete("testclient")


def test_authenticated_http_event_and_cross_worker_revocation(
    redis_url: str, postgres_url: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = server.get_settings()
    monkeypatch.setattr(settings, "AUTH_ENABLED", True)
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", False)
    monkeypatch.setattr(settings, "get_auth_config", lambda: {"enabled": True})
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "postgres")
    monkeypatch.setattr(server, "get_settings", lambda: settings)
    key = secrets.token_urlsafe(32)
    records = {key: {"user_id": "p2-tester", "permissions": ["all"],
                     "app_details": {"name": "P2 test"}, "created_at": FIXED_NOW}}
    apps = [server.create_app(), server.create_app()]
    for app in apps:
        app.state.auth_verifier.key_manager = KeyManager(
            storage_backend=records, revocation_store=RedisRevocationStore(redis_url),
        )
    chain_name = f"p2_{secrets.token_hex(4)}"
    headers = {"x-api-key": key}

    from hierachain.api.ledger.depds import close_hierarchy_manager, get_hierarchy_manager

    chain: SubChain | None = None
    close_hierarchy_manager()
    try:
        try:
            get_hierarchy_manager()
        except Exception as exc:
            raise exc.__cause__ or exc

        with TestClient(apps[0]) as first, TestClient(apps[1]) as second:
            assert first.get("/api/ledger/chains").status_code == 401
            created = first.post(f"/api/ledger/chains/{chain_name}/create", headers=headers)
            assert created.status_code == 201, created.text

            chain = get_hierarchy_manager().get_sub_chain(chain_name)
            assert chain is not None
            pending_before = len(chain.pending_events)
            invalid = first.post(f"/api/ledger/chains/{chain_name}/events", headers=headers,
                                 json={"entity_id": "item-1", "event_type": "transaction"})
            assert invalid.status_code == 422, invalid.text
            assert len(chain.pending_events) == pending_before

            valid = first.post(f"/api/ledger/chains/{chain_name}/events", headers=headers,
                               json={"entity_id": "item-1", "event_type": "created",
                                     "details": {"batch": "A"}})
            assert valid.status_code == 200, valid.text
            assert valid.json()["event_id"]
            chain.flush_pending_and_finalize(timeout=5.0)
            with psycopg.connect(postgres_url) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT event_type FROM events WHERE chain_name = %s AND entity_id = %s",
                        (chain_name, "item-1"),
                    )
                    event_types = [row[0] for row in cursor.fetchall()]
            assert event_types == ["created"]
            assert second.get("/api/ledger/chains", headers=headers).status_code == 200

            apps[0].state.auth_verifier.key_manager.revoke_key(key)
            assert second.get("/api/ledger/chains", headers=headers).status_code == 401
            restarted = KeyManager(storage_backend=records, revocation_store=RedisRevocationStore(redis_url))
            assert restarted.is_revoked(key)
    finally:
        if chain is not None:
            chain.stop()
        close_hierarchy_manager()
