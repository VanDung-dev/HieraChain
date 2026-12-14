"""Focused regressions for channel ledger acceptance and registry rollback."""

import threading
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from hierachain.hierarchical.channel import Channel, Organization
from hierachain.hierarchical.channel.types import ChannelEventResult, ChannelStatus
from hierachain.hierarchical.private_data import PrivateCollection
from hierachain.security.identity_loader import NodeIdentity
from hierachain.security.security_utils import KeyPair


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


def test_submit_event_fails_when_ledger_rejects_and_keeps_statistics_unchanged() -> None:
    channel = Channel("orders", [_organization("org-a", "admin-a")], {"write": "ADMIN"})

    accepted = channel.submit_event(
        {"event": "created"}, "org-a", submitter_user_id="admin-a"
    )

    assert not accepted
    assert channel.ledger.current_block_events == []
    assert channel.event_statistics["total_events"] == 0
    assert channel.event_statistics["events_by_org"]["org-a"] == 0


def test_registry_mutation_rolls_back_when_persistence_fails() -> None:
    channel = Channel(
        "orders",
        [_organization("org-a", "admin-a"), _organization("org-b", "admin-b")],
        {"endorsement": "MAJORITY"},
    )
    old_policy = channel.policy
    channel._persist_registry = lambda: False

    assert not channel.suspend_channel("maintenance", ["org-a", "org-b"])
    assert channel.status is ChannelStatus.ACTIVE
    assert not channel.update_channel_policy({"write": "MEMBER"}, ["org-a", "org-b"])
    assert channel.policy is old_policy


def test_submit_event_auto_finalizes_block_when_block_size_reached() -> None:
    identity, keys = _identity_and_keys()
    channel = Channel(
        "orders",
        [_organization("org-a", "admin-a")],
        {"write": "ADMIN", "block_size": 2},
        node_identity=identity,
        trusted_public_keys=keys,
    )

    assert channel.submit_event(
        {"entity_id": "e1", "event": "created"}, "org-a", submitter_user_id="admin-a"
    )
    assert channel.ledger.current_block_events

    assert channel.submit_event(
        {"entity_id": "e2", "event": "created"}, "org-a", submitter_user_id="admin-a"
    )
    assert channel.ledger.height == 1
    assert channel.ledger.current_block_events == []
    assert len(channel.ledger.blocks) == 1


def test_private_collection_snapshot_round_trips_entries() -> None:
    org = _organization("org-a", "admin-a")
    collection = PrivateCollection(
        "records",
        {"org-a": org},
        {"endorsement_policy": "ANY", "block_to_purge": 0},
    )
    assert collection.add_data(
        "record-1", {"value": 42}, {"endorsements": ["org-a"]}, "org-a"
    )

    restored = PrivateCollection.restore("records", {"org-a": org}, collection.snapshot())

    assert restored.get_data("record-1", "org-a") == {"value": 42}
    assert restored.get_data_hash("record-1", "org-a") == collection.get_data_hash(
        "record-1", "org-a"
    )


def test_channel_restores_private_collections_from_registry_state() -> None:
    channel = Channel(
        "orders",
        [_organization("org-a", "admin-a")],
        {"write": "ADMIN"},
    )
    assert channel.create_private_collection(
        "records", ["org-a"], {"endorsement_policy": "ANY", "block_to_purge": 0}
    )
    collection = channel.private_collections["records"]
    assert collection.add_data(
        "record-1", {"value": 42}, {"endorsements": ["org-a"]}, "org-a"
    )

    restored = Channel(
        "orders",
        [_organization("org-a", "admin-a")],
        {"write": "ADMIN"},
    )
    restored.restore_private_collections(
        {"records": collection.snapshot()}
    )

    assert restored.private_collections["records"].get_data("record-1", "org-a") == {
        "value": 42
    }


def test_private_collection_rejects_outsider_even_with_valid_quorum() -> None:
    collection = PrivateCollection(
        "records",
        {org_id: object() for org_id in ("org-a", "org-b", "org-c")},
        {"endorsement_policy": "MAJORITY"},
    )

    assert collection._verify_endorsements(["org-a", "org-b"])
    assert not collection._verify_endorsements(["org-a", "org-a"])
    assert not collection._verify_endorsements(["org-a", "org-b", "outsider"])


def test_channels_have_independent_locks() -> None:
    identity, keys = _identity_and_keys()
    first = Channel(
        "orders-a", [_organization("org-a", "admin-a")], {"write": "ADMIN"},
        node_identity=identity, trusted_public_keys=keys,
    )
    second = Channel(
        "orders-b", [_organization("org-a", "admin-a")], {"write": "ADMIN"},
        node_identity=identity, trusted_public_keys=keys,
    )

    assert first._lock is not second._lock
    assert first.ledger._lock is first._lock
    assert second.ledger._lock is second._lock


def test_concurrent_submits_to_different_channels_both_accepted() -> None:
    identity, keys = _identity_and_keys()
    channels = [
        Channel(
            name, [_organization("org-a", "admin-a")],
            {"write": "ADMIN", "block_size": 500},
            node_identity=identity, trusted_public_keys=keys,
        )
        for name in ("orders-a", "orders-b")
    ]
    failures: list[Exception] = []

    def submit(channel: Channel, prefix: str) -> None:
        try:
            for index in range(20):
                assert channel.submit_event(
                    {"entity_id": f"{prefix}-{index}", "event": "created"},
                    "org-a", submitter_user_id="admin-a",
                )
        except Exception as exc:
            failures.append(exc)

    threads = [
        threading.Thread(target=submit, args=(channel, channel.channel_id))
        for channel in channels
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()

    assert failures == []
    assert all(len(channel.ledger.current_block_events) == 20 for channel in channels)


def test_registry_operation_blocks_on_channel_lock() -> None:
    identity, keys = _identity_and_keys()
    channel = Channel(
        "orders",
        [_organization("org-a", "admin-a"), _organization("org-b", "admin-b")],
        {"endorsement": "MAJORITY"},
        node_identity=identity, trusted_public_keys=keys,
    )
    entered = threading.Event()
    finished = threading.Event()

    def persist() -> bool:
        entered.set()
        return True

    def suspend() -> None:
        channel.suspend_channel("maintenance", ["org-a", "org-b"])
        finished.set()

    channel._persist_registry = persist
    channel._lock.acquire()
    try:
        worker = threading.Thread(target=suspend)
        worker.start()
        assert not entered.wait(timeout=0.3)
    finally:
        channel._lock.release()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert entered.is_set()
    assert finished.is_set()
    assert channel.status is ChannelStatus.SUSPENDED


@pytest.mark.parametrize("durable", [True, False])
def test_no_event_accepted_after_suspension_persisted(
    durable: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter
    from hierachain.hierarchical.hierarchy_manager import HierarchyManager

    monkeypatch.chdir(tmp_path)
    if durable:
        monkeypatch.setattr(
            HierarchyManager, "_create_storage",
            staticmethod(lambda: SQLiteAdapter(str(tmp_path / "race.db"))),
        )
    else:
        monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(lambda: None))

    manager = HierarchyManager()
    try:
        manager.create_organization("org-a", "Organization A", ["admin-a"])
        channel = manager.create_channel("shared", ["org-a"], {"write": "ADMIN"})
        assert channel.submit_event(
            {"entity_id": "before", "event": "created"}, "org-a", submitter_user_id="admin-a"
        )

        persisted = threading.Event()
        release = threading.Event()
        original_persist = channel._persist_registry

        def gated_persist() -> bool:
            persisted.set()
            assert release.wait(timeout=10)
            return original_persist() if original_persist is not None else True

        channel._persist_registry = gated_persist
        suspend_result: list[bool] = []
        suspender = threading.Thread(
            target=lambda: suspend_result.append(
                channel.suspend_channel("maintenance", ["org-a"])
            )
        )
        suspender.start()
        assert persisted.wait(timeout=10)

        submit_result: list[object] = []
        submitter = threading.Thread(
            target=lambda: submit_result.append(
                channel.submit_event_result(
                    {"entity_id": "after", "event": "created"}, "org-a",
                    submitter_user_id="admin-a",
                )
            )
        )
        submitter.start()
        release.set()
        suspender.join(timeout=10)
        submitter.join(timeout=10)

        assert suspend_result == [True]
        assert submit_result and submit_result[0] is not ChannelEventResult.ACCEPTED
        accepted_ids = {
            event.get("entity_id")
            for block in channel.ledger.blocks
            for event in block.to_event_list()
        }
        accepted_ids.update(
            event.get("entity_id") for event in channel.ledger.current_block_events
        )
        assert "after" not in accepted_ids
    finally:
        manager.close()
