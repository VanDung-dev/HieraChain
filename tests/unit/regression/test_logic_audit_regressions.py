from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import threading
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pyarrow.compute as pc
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from hierachain.adapters.database.postgres_adapter import PostgresAdapter
from hierachain.adapters.database.redis_adapter import RedisEventManager
from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter
from hierachain.api.storage import endpoint_helpers
from hierachain.api.websocket.handlers import ConnectionHealthHandler
from hierachain.api.websocket.manager import WebSocketManager
from hierachain.cli.backup import restore_backup, verify_backup
from hierachain.cluster import cross_level_sync as sync_module
from hierachain.cluster.cross_level_sync import CrossLevelSyncManager
from hierachain.cluster.cross_level_sync_types import ConflictResolutionStrategy
from hierachain.config.settings import settings
from hierachain.consensus.proof_of_federation import _signature_matches
from hierachain.core.block import Block
from hierachain.core.cryptographic import KeyPair
from hierachain.core.identity_loader import NodeIdentity
from hierachain.domains.chains.domain_chain import DomainChain
from hierachain.domains.chains.metrics import OperationMetricsTracker
from hierachain.domains.chains.tx_manager import TransactionManager
from hierachain.hierarchical.channel import Channel, Organization
from hierachain.hierarchical.channel.ledger import ChannelLedger
from hierachain.hierarchical.channel.policy import ChannelPolicy
from hierachain.hierarchical.channel.query import _check_event_match
from hierachain.hierarchical.endorsement import endorsement_satisfied
from hierachain.hierarchical.hierarchy_manager import HierarchyManager
from hierachain.hierarchical.main_chain.base import MainChain
from hierachain.hierarchical.private_data import PrivateCollection
from hierachain.hierarchical.sub_chain import base as sub_chain_base
from hierachain.hierarchical.sub_chain.base import SubChain
from hierachain.hierarchical.world_state import WorldState
from hierachain.journal import TransactionJournal
from hierachain.network import remote_anchor
from hierachain.security.auth_stores import SQLiteRevocationStore
from hierachain.security.key_records import build_key_record, key_is_expired


def _organization(org_id: str, user_id: str) -> Organization:
    member = {
        "identity": {"user_id": user_id, "org_id": org_id, "role": "admin"},
        "role": "admin",
    }
    return Organization(
        org_id=org_id,
        name=org_id,
        msp_id=f"{org_id}-MSP",
        endpoints=[],
        certificates={},
        roles={"admin"},
        member_registry={user_id: member},
    )


def _identity_and_keys() -> tuple[NodeIdentity, dict[str, bytes]]:
    keypair = KeyPair.generate()
    identity = NodeIdentity({
        "node_id": "node-a",
        "msp_id": "OrgA-MSP",
        "signing_key": keypair.private_key,
        "signing_public_key": keypair.public_key,
        "transport_secret_key": "",
        "transport_public_key": "",
    })
    public_key = Ed25519PublicKey.from_public_bytes(
        bytes.fromhex(keypair.public_key)
    ).public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return identity, {identity.node_id: public_key}


def test_integrity_report_includes_registered_sub_chain() -> None:
    main_chain = MainChain("audit-main")
    assert main_chain.register_sub_chain("orders", {"domain_type": "generic"})

    report = main_chain.get_hierarchical_integrity_report()

    assert report["main_chain"]["name"] == "audit-main"
    assert report["sub_chains"]["orders"]["registered"] is True
    assert report["registered_sub_chains"] == 1


def test_private_collection_add_data_rolls_back_state_and_statistics() -> None:
    collection = PrivateCollection(
        "records",
        {"org-a": object(), "org-b": object()},
        {"endorsement_policy": "ANY", "block_to_purge": 0},
    )
    persist = [True]
    collection.bind_persistence(lambda: persist[0])
    assert collection.add_data("k", {"v": 1}, {"endorsements": ["org-a"]}, "org-a")

    persist[0] = False
    assert not collection.add_data("k", {"v": 2}, {"endorsements": ["org-b"]}, "org-b")
    assert not collection.add_data("k2", {"v": 3}, {"endorsements": ["org-b"]}, "org-b")
    assert collection.get_data("k", "org-a") == {"v": 1}
    assert collection.get_data("k2", "org-b") is None
    assert collection.statistics["total_entries"] == 1
    assert collection.statistics["entries_by_org"] == {"org-a": 1, "org-b": 0}

    persist[0] = True
    assert collection.add_data("k2", {"v": 3}, {"endorsements": ["org-b"]}, "org-b")
    assert collection.statistics["total_entries"] == 2
    assert collection.statistics["entries_by_org"] == {"org-a": 1, "org-b": 1}


def test_private_collection_purge_persists_and_channel_block_hook_purges() -> None:
    collection = PrivateCollection(
        "records", {"org-a": object()},
        {"endorsement_policy": "ANY", "block_to_purge": 1},
    )
    persist_calls: list[int] = []
    collection.bind_persistence(lambda: not persist_calls.append(1))
    assert collection.add_data("k", {"v": 1}, {"endorsements": ["org-a"]}, "org-a")

    collection.update_block_height(1)

    assert collection.get_data("k", "org-a") is None
    assert collection.statistics["purged_entries"] == 1
    assert persist_calls

    identity, keys = _identity_and_keys()
    channel = Channel(
        "orders", [_organization("org-a", "admin-a")], {"write": "ADMIN"},
        node_identity=identity, trusted_public_keys=keys,
    )
    assert channel.create_private_collection(
        "private-records", ["org-a"], {"endorsement_policy": "ANY", "block_to_purge": 1},
    )
    private = channel.private_collections["private-records"]
    assert private.add_data("secret", {"v": 1}, {"endorsements": ["org-a"]}, "org-a")
    assert channel.submit_event(
        {"entity_id": "e1", "event": "created"}, "org-a", submitter_user_id="admin-a",
    )
    assert channel.finalize_block() is not None
    assert private.get_data("secret", "org-a") is None
    assert private.current_block_height == 1


def test_invalid_endorsement_policy_is_rejected_everywhere() -> None:
    with pytest.raises(ValueError):
        ChannelPolicy({"endorsement": "MAJORIT"})
    with pytest.raises(ValueError):
        endorsement_satisfied("SINGLE", ["org-a"], 2)
    with pytest.raises(ValueError):
        PrivateCollection("bad", {"org-a": object()}, {"endorsement_policy": "BOGUS"})
    assert endorsement_satisfied("MAJORITY", ["org-a", "org-b"], 3) is True


def test_domain_operation_pending_guard_and_none_result_metrics() -> None:
    chain = DomainChain.__new__(DomainChain)
    chain.name = "domain-test"
    chain.domain_type = "generic"
    chain.chain = []
    chain.pending_events = []
    chain.entity_registry = {"asset-1": {"status": "registered"}}
    chain.domain_rules = {}
    chain.event_handlers = {}
    chain._default_event_handler_methods = {}
    chain.lock = threading.RLock()
    chain.completed_operations = 0
    chain._domain_projection_healthy = True
    chain._domain_projection_errors = []
    chain._pending_operations = {}
    chain.ordering_service = Mock()
    chain.ordering_service.get_event_status.return_value = {"status": "pending"}
    chain._metrics = OperationMetricsTracker()
    chain._register_default_handlers()
    chain._setup_default_business_rules()
    chain.add_event = Mock(return_value="recorded")

    assert chain.start_domain_operation("asset-1", "inspection")
    assert not chain.start_domain_operation("asset-1", "approval")
    assert not chain.start_domain_operation("asset-1", "inspection")
    assert chain.complete_domain_operation("asset-1", "inspection", result=None)
    assert chain._metrics["total_operations"] == 1
    assert chain._metrics["successful_operations"] == 1
    assert chain._metrics["failed_operations"] == 0
    assert chain.start_domain_operation("asset-1", "inspection")


def test_postgres_proof_history_decodes_jsonb_metadata() -> None:
    cursor = Mock()
    cursor.fetchall.return_value = [
        {
            "main_chain_name": "main",
            "sub_chain_name": "sub",
            "proof_hash": "abc",
            "block_index": 1,
            "metadata": {"latest_merkle_root": "root"},
            "submitted_at": 1.0,
        },
        {
            "main_chain_name": "main",
            "sub_chain_name": "sub",
            "proof_hash": "def",
            "block_index": 2,
            "metadata": '{"latest_merkle_root": "root-2"}',
            "submitted_at": 2.0,
        },
    ]

    proofs = PostgresAdapter._execute_get_proof_history(cursor, "sub")

    assert proofs[0]["metadata"] == {"latest_merkle_root": "root"}
    assert proofs[1]["metadata"] == {"latest_merkle_root": "root-2"}


def test_postgres_update_state_encodes_json_values() -> None:
    conn = Mock()
    cursor = conn.cursor.return_value

    for value in ({"key": "value"}, [1, 2], None, "text"):
        assert PostgresAdapter._execute_update_state(conn, "k", value, "hash") is True
        encoded = cursor.execute.call_args.args[1][1]
        if isinstance(value, str):
            assert encoded == value
        else:
            assert json.loads(encoded) == value


def test_save_anchor_receipt_concurrent_writers_leave_no_temp_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    errors: list[Exception] = []
    receipt = {
        "main_chain_name": "main",
        "sub_chain": "orders",
        "device_id": "device-a",
        "block_index": 1,
        "proof_id": "proof-1",
        "proof_hash": "a" * 64,
        "status": "anchored",
    }

    def write() -> None:
        try:
            remote_anchor.save_anchor_receipt("orders", cast(remote_anchor.AnchorReceipt, receipt))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=write) for _ in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()

    assert errors == []
    assert remote_anchor.load_anchor_receipt("orders") == receipt
    receipt_dir = remote_anchor.anchor_receipt_path("orders").parent
    assert sorted(path.name for path in receipt_dir.iterdir()) == ["remote_anchor_receipt.json"]


def test_remote_anchor_receipt_failure_returns_false_without_state_update(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    block = SimpleNamespace(
        index=3, hash="b" * 64, merkle_root="root", creator_id="device-a", timestamp=1.0,
    )
    chain = object.__new__(SubChain)
    chain.name = "orders"
    chain.domain_type = "generic"
    chain.chain = [Block(0, [], previous_hash="0"), Block(1, [])]
    chain.completed_operations = 0
    chain.last_proof_submission = 10.0
    chain.last_proof_block_index = 1
    chain.node_identity = SimpleNamespace(block_signing_keypair=None)
    monkeypatch.setattr(SubChain, "get_latest_block", lambda _self: block)
    monkeypatch.setattr(remote_anchor, "load_anchor_receipt", lambda _name: None)
    monkeypatch.setattr(sub_chain_base, "load_anchor_receipt", lambda _name: None)
    monkeypatch.setattr(sub_chain_base, "build_anchor_envelope", lambda **_kwargs: {})
    monkeypatch.setattr(sub_chain_base, "save_anchor_receipt", lambda *_args: (_ for _ in ()).throw(OSError("disk")))
    monkeypatch.setattr(SubChain, "_generate_default_proof_metadata", lambda *_args: {})
    monkeypatch.setattr(SubChain, "_get_old_state_root", lambda *_args: "old-root")
    monkeypatch.setattr(SubChain, "_generate_zk_proof", lambda *_args: None)
    monkeypatch.setattr(settings, "ZK_PROOF_REQUIRED_FOR_MAINCHAIN", False)
    client = SimpleNamespace(submit_anchor=lambda _envelope: {
        "main_chain_name": "main",
        "sub_chain": "orders",
        "device_id": "device-a",
        "block_index": 3,
        "proof_id": "proof-1",
        "proof_hash": block.hash,
        "status": "anchored",
    })

    assert SubChain._submit_proof_to_remote_main(chain, client) is False
    assert chain.last_proof_submission == 10.0
    assert chain.last_proof_block_index == 1


def test_journal_replay_uses_snapshot_and_keeps_live_writer_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    journal = TransactionJournal(storage_dir="journal", active_log_name="events.arrow")
    try:
        assert journal.log_event({"entity_id": "e1", "event": "created", "timestamp": 1.0})
        replay = journal.replay()
        assert next(replay)["entity_id"] == "e1"
        assert journal.log_event({"entity_id": "e2", "event": "created", "timestamp": 2.0})
        assert list(replay) == []
        assert journal._journal_file is not None and not journal._journal_file.closed
        assert [row["entity_id"] for row in journal.replay()] == ["e1", "e2"]
    finally:
        journal.close()


def test_journal_codec_preserves_binary_empty_and_unknown_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    journal = TransactionJournal(storage_dir="journal", active_log_name="events.arrow")
    try:
        assert journal.log_event({
            "entity_id": "binary", "event": "created", "timestamp": 1.0,
            "data": {"payload": b"\xff\x00"},
        })
        assert journal.log_event({
            "entity_id": "empty", "event": "created", "timestamp": 2.0, "data": "",
        })
        assert journal.log_event({
            "entity_id": "raw", "event": "created", "timestamp": 3.0, "data": b"\xff\x00",
        })
        assert journal.log_event({
            "entity_id": "extra", "event": "created", "timestamp": 4.0,
            "tags": {2, 1}, "thing": SimpleNamespace(),
        })
        rows = list(journal.replay())
        assert rows[0]["data"] == {"payload": b"\xff\x00"}
        assert rows[1]["data"] == ""
        assert rows[2]["data"] == b"\xff\x00"
        assert rows[3]["tags"] == [1, 2]
        assert isinstance(rows[3]["thing"], str)
    finally:
        journal.close()


def test_details_filter_is_type_aware_and_rejects_unknown_operators() -> None:
    event = {"entity_id": "e", "event": "created", "details": {"count": 5, "ok": "true"}}

    assert _check_event_match(event, "details.count", 5) is True
    assert _check_event_match(event, "details.count", "5") is True
    assert _check_event_match(event, "details.ok", True) is True
    assert _check_event_match(event, "details.count", {"gte": 5}) is True
    assert _check_event_match(event, "details.count", {"bogus": 1}) is False
    assert _check_event_match(event, "details.count", {"gt": 5}) is False
    assert _check_event_match({"details": {"flag": True}}, "details.flag", {"gt": 0}) is False
    assert _check_event_match({"details": "bad"}, "details.count", 5) is False


def test_backup_rejects_traversal_and_symlink_manifest_paths(tmp_path: Path) -> None:
    backup = tmp_path / "backup"
    (backup / "files").mkdir(parents=True)
    data_file = backup / "files" / "inside.txt"
    data_file.write_text("data", encoding="utf-8")
    digest = hashlib.sha256(b"data").hexdigest()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    outside_digest = hashlib.sha256(b"outside").hexdigest()

    def write_manifest(entries: list[dict[str, object]]) -> None:
        (backup / "manifest.json").write_text(
            json.dumps({"version": 1, "files": entries}), encoding="utf-8",
        )

    write_manifest([{
        "stored": "../outside.txt", "origin": "data",
        "relative": "inside.txt", "sha256": outside_digest,
    }])
    with pytest.raises(ValueError):
        verify_backup(backup)

    write_manifest([
        {"stored": "files/inside.txt", "origin": "data", "relative": "inside.txt", "sha256": digest},
        {"stored": "files/inside.txt", "origin": "data", "relative": "../escaped.txt", "sha256": digest},
    ])
    destination = tmp_path / "restore"
    with pytest.raises(ValueError):
        restore_backup(backup, destination, verify=False)
    assert not (destination / "inside.txt").exists()
    assert not (tmp_path / "escaped.txt").exists()

    link = backup / "files" / "link.txt"
    link.symlink_to(outside)
    write_manifest([{
        "stored": "files/link.txt", "origin": "data",
        "relative": "link.txt", "sha256": outside_digest,
    }])
    with pytest.raises(ValueError):
        verify_backup(backup)


def test_websocket_event_type_filter_and_all_wildcard_delivery() -> None:
    class _Transport:
        def __init__(self) -> None:
            self.messages: list[dict[str, object]] = []

        async def send_text(self, data: str, /) -> None:
            self.messages.append(cast(dict[str, object], json.loads(data)))

        async def close(self) -> None:
            pass

    async def scenario() -> None:
        manager = WebSocketManager()
        filtered_transport = _Transport()
        open_transport = _Transport()
        wildcard_transport = _Transport()
        other_transport = _Transport()
        await manager.connect("filtered", filtered_transport, "orders")
        await manager.connect("open", open_transport, "orders")
        await manager.connect("wildcard", wildcard_transport, "all")
        await manager.connect("other", other_transport, "other")
        assert await manager.subscribe("filtered", "orders", ["created"])
        await manager.broadcast_event("orders", {"event_type": "created", "value": 1})
        await manager.broadcast_event("orders", {"event_type": "updated", "value": 2})
        await manager.broadcast_to_chain(
            "orders", {"type": "event", "chain_name": "orders", "data": {"value": 3}},
        )
        assert [message["data"]["value"] for message in filtered_transport.messages] == [1]
        assert [message["data"]["value"] for message in open_transport.messages] == [1, 2, 3]
        assert [message["data"]["value"] for message in wildcard_transport.messages] == [1, 2, 3]
        assert other_transport.messages == []

    asyncio.run(scenario())


def test_redis_event_queries_escape_glob_and_use_scan_iter() -> None:
    calls: list[tuple[str, str]] = []

    class _Client:
        def scan_iter(self, match: str) -> Iterator[str]:
            calls.append(("scan", match))
            return iter(())

        def keys(self, pattern: str) -> list[str]:
            raise AssertionError(f"KEYS must not be used: {pattern}")

    manager = RedisEventManager(SimpleNamespace(client=_Client()))
    assert manager.get_entity_events("*?[") == []
    assert manager.get_events_by_type("created") == []
    assert calls == [
        ("scan", "hierachain:event:entity:\\*\\?\\[:*"),
        ("scan", "hierachain:event:type:created:*"),
    ]


def test_cross_level_conflicts_dedupe_and_remove_resolved(monkeypatch: pytest.MonkeyPatch) -> None:
    sync = CrossLevelSyncManager("node", conflict_strategy=ConflictResolutionStrategy.MANUAL)
    sync._mainchain_ref = SimpleNamespace(name="main")
    existing = {
        "event": "proof_submission",
        "details": {"sub_chain_name": "orders", "proof_hash": "old"},
        "metadata": {"latest_merkle_root": "old-root", "latest_block_index": 1},
        "timestamp": 1.0,
    }
    monkeypatch.setattr(sync_module, "find_proof_at_index", lambda *_args: existing)
    latest = SimpleNamespace(index=1, hash="new", merkle_root="new-root", timestamp=2.0)

    first, _ = sync._prepare_sync("orders", latest, "new-root", time.time())
    second, _ = sync._prepare_sync("orders", latest, "new-root", time.time())
    assert first is not None and second is not None
    assert not first.success and not second.success
    pending = sync.get_pending_conflicts()
    assert len(pending) == 1
    assert pending[0].conflict_id == "orders:1:old"

    sync.conflict_strategy = ConflictResolutionStrategy.SUBCHAIN_WINS
    resolved, allow_replacement = sync._prepare_sync("orders", latest, "new-root", time.time())
    assert resolved is None and allow_replacement is True
    assert sync.get_pending_conflicts() == []


def test_channel_ledger_filter_includes_pending_events_and_removed_manager_api() -> None:
    identity, keys = _identity_and_keys()
    ledger = ChannelLedger(identity, keys, "orders")
    assert ledger.add_event({"entity_id": "e1", "event": "created", "timestamp": 1.0})
    assert ledger.add_event({"entity_id": "e2", "event": "updated", "timestamp": 2.0})

    events = ledger.get_events_by_filter(
        lambda event: event.get("event") == "created",
        pc.field("event") == "created",
    )

    assert [event["entity_id"] for event in events] == ["e1"]
    expression_events = ledger.get_events_by_filter(lambda _event: True, pc.field("entity_id") == "e2")
    assert [event["entity_id"] for event in expression_events] == ["e2"]
    assert not hasattr(HierarchyManager, "create_private_collection")
    assert not hasattr(HierarchyManager, "create_private_data_collection")
    assert not hasattr(HierarchyManager, "get_private_collection")


def test_sqlite_load_blocks_with_events_uses_one_joined_query(tmp_path: Path) -> None:
    adapter = SQLiteAdapter(str(tmp_path / "joined.db"))
    executed: list[str] = []

    class _Cursor:
        def __init__(self) -> None:
            self._rows = [
                {
                    "chain_name": "orders", "index": 0, "hash": "h0", "previous_hash": "0",
                    "timestamp": 1.0, "nonce": 0, "metadata_json": "{}",
                    "event_row_id": 1, "event_entity_id": "e1", "event_type": "created",
                    "event_timestamp": 1.0, "event_data": '{"value": 1}',
                },
                {
                    "chain_name": "orders", "index": 1, "hash": "h1", "previous_hash": "h0",
                    "timestamp": 2.0, "nonce": 0, "metadata_json": "{}",
                    "event_row_id": 2, "event_entity_id": "e2", "event_type": "updated",
                    "event_timestamp": 2.0, "event_data": '{"value": 2}',
                },
            ]

        def execute(self, query: str, params: object = None) -> None:
            executed.append(query)

        def __iter__(self) -> Iterator[dict[str, object]]:
            return iter(self._rows)

    blocks = adapter._execute_fetch_blocks_with_events(cast(object, _Cursor()), "orders")

    assert len(executed) == 1
    assert "LEFT JOIN events" in executed[0]
    assert [block["index"] for block in blocks] == [0, 1]
    assert blocks[0]["events"][0]["entity_id"] == "e1"
    assert blocks[1]["events"][0]["data"] == {"value": 2}


def test_sqlite_revocation_store_reuses_connection_under_concurrency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    connects: list[tuple[object, ...]] = []
    original_connect = sqlite3.connect

    def record_connect(*args: object, **kwargs: object) -> sqlite3.Connection:
        connects.append(args)
        return original_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", record_connect)
    store = SQLiteRevocationStore(str(tmp_path / "revocations.db"))
    try:
        store.revoke("key-1")
        errors: list[Exception] = []

        def reader() -> None:
            try:
                for _ in range(50):
                    assert store.is_revoked("key-1") is True
                    assert store.is_revoked("key-2") is False
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=reader) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            assert not thread.is_alive()
        assert errors == []
        assert len(connects) == 1
    finally:
        store.close()
    assert len(connects) == 1


def test_resolve_multiple_events_runs_concurrently_and_preserves_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    active = 0
    peak = 0

    async def resolve(event: dict[str, object], resolve: bool = False) -> dict[str, object]:
        nonlocal active, peak
        assert resolve is True
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.01)
            return {**event, "resolved": True}
        finally:
            active -= 1

    monkeypatch.setattr(endpoint_helpers, "is_ipfs_enabled", lambda: True)
    monkeypatch.setattr(endpoint_helpers, "resolve_event_details", resolve)
    events = [{"index": index} for index in range(12)]

    resolved = asyncio.run(endpoint_helpers.resolve_multiple_events(events, resolve=True))

    assert [event["index"] for event in resolved] == list(range(12))
    assert all(event["resolved"] is True for event in resolved)
    assert 1 < peak <= 8


def test_dead_connection_checks_run_concurrently() -> None:
    active = 0
    peak = 0
    all_active = asyncio.Event()

    class _Conn:
        is_closed = False

        async def send_text(self, _data: str) -> None:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            if active == 3:
                all_active.set()
            try:
                await asyncio.wait_for(all_active.wait(), timeout=0.2)
            finally:
                active -= 1

    async def disconnect(_connection_id: str) -> None:
        pass

    async def scenario() -> list[str]:
        handler = ConnectionHealthHandler(ping_interval=1, ping_timeout=0.3)
        connections = {f"c{index}": cast(object, _Conn()) for index in range(3)}
        return await handler.check_dead_connections(
            cast(Mapping[str, object], connections), disconnect,
        )

    assert asyncio.run(scenario()) == []
    assert peak == 3


def test_key_record_expires_in_zero_is_immediately_expired() -> None:
    record = build_key_record("user", [], {}, expires_in=0, now=100.0)
    assert record["expires_at"] == 100.0
    assert key_is_expired(record, now=100.001) is True
    assert build_key_record("user", [], {}, expires_in=None, now=100.0)["expires_at"] is None


def test_world_state_and_transaction_manager_bound_history(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(WorldState, "MAX_APPLIED_BLOCK_HISTORY", 2)
    world = WorldState()
    for index in range(4):
        block = SimpleNamespace(
            index=index, hash=f"h{index}",
            to_event_list=lambda index=index: [
                {"entity_id": "e", "event": "created", "timestamp": float(index)}
            ],
        )
        world.apply_block(block)
    assert len(world._applied_blocks) == 2
    assert (0, "h0") not in world._applied_blocks
    assert (3, "h3") in world._applied_blocks

    monkeypatch.setattr(TransactionManager, "MAX_COMMITTED_HISTORY", 2)
    manager = TransactionManager()
    for tx_id in ("tx1", "tx2", "tx3"):
        manager.mark_committed(tx_id)
    assert manager.committed_transactions == {"tx2", "tx3"}
    manager.committed_transactions.add("mutated")
    assert manager.is_committed("mutated") is False


def test_dead_sync_helpers_are_removed() -> None:
    for name in (
        "_RESOLUTION_MAP", "_get_chain_ref", "_sync_cursors",
        "_persist_proof_anchor", "_derive_sync_cursor",
    ):
        assert not hasattr(sync_module, name)
    sync = CrossLevelSyncManager("node")
    assert not hasattr(sync, "_sync_cursors")


def test_pof_legacy_signature_requires_enabled_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    keypair = KeyPair.generate()
    block_hash = "ab" * 32
    legacy_signature = keypair.sign(block_hash.encode("utf-8"))
    monkeypatch.setattr(settings, "POF_ALLOW_LEGACY_SIGNATURES", False)
    assert _signature_matches(keypair.public_key, block_hash, 3, legacy_signature) is False
    monkeypatch.setattr(settings, "POF_ALLOW_LEGACY_SIGNATURES", True)
    assert _signature_matches(keypair.public_key, block_hash, 3, legacy_signature) is True
