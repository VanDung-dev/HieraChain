"""Contracts of the modules that MainChain and SubChain delegate to."""

from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from typing import cast

import pytest

from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter
from hierachain.consensus.proof_of_authority import ProofOfAuthority
from hierachain.core.block import Block
from hierachain.core.cryptographic import KeyPair
from hierachain.hierarchical.main_chain.base import MainChain
from hierachain.hierarchical.main_chain.registrations import restore_sub_chain_authority, signed_registrations
from hierachain.hierarchical.main_chain.shared_journal import acquire_journal, release_journal
from hierachain.hierarchical.sub_chain import rehydration
from hierachain.hierarchical.sub_chain.snapshot import sign_snapshot
from tests.support.bare_chains import bare_main_chain, bare_sub_chain


def _linked_blocks(count: int) -> list[Block]:
    blocks = [Block(index=0, events=[], previous_hash="0")]
    for index in range(1, count):
        blocks.append(Block(index=index, events=[], previous_hash=blocks[-1].hash))
    return blocks


def test_journal_stays_open_until_its_last_user_releases_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    key, first = acquire_journal("main")
    same_key, second = acquire_journal("main")
    assert (same_key, second) == (key, first)

    release_journal(key)
    assert second.log_event({"entity_id": "e", "event": "created", "timestamp": 1.0})
    release_journal(key)

    _, reopened = acquire_journal("main")
    try:
        assert reopened is not first
        assert [row["entity_id"] for row in reopened.replay()] == ["e"]
    finally:
        release_journal(key)


def _registration_block(domain_type: str) -> Block:
    return cast(Block, SimpleNamespace(to_event_list=lambda: [{
        "event": "sub_chain_registration", "entity_id": "orders", "timestamp": 5.0,
        "details": {"sub_chain_name": "orders", "metadata": {"domain_type": domain_type}},
    }]))


def test_signed_registrations_reject_a_changed_domain() -> None:
    same = signed_registrations([_registration_block("finance"), _registration_block("finance")])
    assert same == {"orders": ({"domain_type": "finance"}, 5.0)}

    with pytest.raises(RuntimeError, match="Conflicting signed domain types"):
        signed_registrations([_registration_block("finance"), _registration_block("legal")])


def test_known_authority_regains_missing_metadata() -> None:
    consensus = ProofOfAuthority("poa")
    consensus.authorities.add("orders")

    restore_sub_chain_authority(consensus, "orders", {"public_key": "ab"}, 5.0)

    assert consensus.authority_metadata["orders"]["public_key"] == "ab"


def test_startup_queue_keeps_new_blocks_and_rejects_conflicting_ones() -> None:
    blocks = _linked_blocks(3)
    queue: Queue[Block] = Queue()
    for block in blocks:
        queue.put(block)
    rehydration.drop_applied_blocks(queue, blocks[:2])
    assert [queue.get_nowait() for _ in range(queue.qsize())] == [blocks[2]]

    queue.put(Block(index=1, events=[], previous_hash="other"))
    with pytest.raises(ValueError, match="conflict with rehydrated blocks"):
        rehydration.drop_applied_blocks(queue, blocks)


def test_signed_snapshot_of_another_tip_is_not_trusted(monkeypatch: pytest.MonkeyPatch) -> None:
    keypair = KeyPair.generate()
    blocks = _linked_blocks(2)

    def snapshot(tip_hash: str) -> dict[str, object]:
        return sign_snapshot({
            "version": 1, "chain_name": "orders", "tip_index": 1, "tip_hash": tip_hash, "world_state": {},
        }, keypair)

    monkeypatch.setattr(rehydration, "read_snapshot", lambda _name: snapshot(blocks[1].hash))
    assert rehydration.trusted_snapshot("orders", blocks, keypair.public_key) == (blocks[1].hash, 1, {})
    monkeypatch.setattr(rehydration, "read_snapshot", lambda _name: snapshot("f" * 64))
    assert rehydration.trusted_snapshot("orders", blocks, keypair.public_key) is None


@pytest.mark.parametrize("became_durable", [True, False])
def test_failed_connection_append_counts_only_when_it_became_durable(became_durable: bool) -> None:
    journal: list[dict[str, object]] = []

    def add_event(event: dict[str, object], **_kwargs: object) -> str:
        if became_durable:
            journal.append(event)
        raise OSError("disk")

    child = bare_sub_chain(
        add_event=add_event, ordering_service=SimpleNamespace(recorded_events=lambda _name: iter(journal)),
    )
    main = bare_main_chain(registered_sub_chains={"orders"}, sub_chain_metadata={"orders": {}})

    assert child.connect_to_main_chain(main) is became_durable
    assert child.main_chain_connection is (main if became_durable else None)


def test_receipt_of_another_block_does_not_date_the_acknowledged_one() -> None:
    events: list[dict[str, object]] = []
    child = bare_sub_chain(
        add_event=lambda event, **_kwargs: events.append(event),
        ordering_service=SimpleNamespace(get_event_status=lambda *_args, **_kwargs: None),
    )
    main = bare_main_chain(latest_proofs={
        "orders": {"proof_hash": "other", "timestamp": 1.0},
    })

    child.acknowledge_durable_proof(main, _linked_blocks(2)[1])

    assert child.last_proof_submission > 1.0
    assert cast(dict[str, object], events[0]["details"])["proof_hash"] != "other"


def test_proof_missing_from_storage_is_not_verified(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    storage = SQLiteAdapter(database_path=str(tmp_path / "main.db"))
    empty = SQLiteAdapter(database_path=str(tmp_path / "empty.db"))
    chain = MainChain("main")
    try:
        chain.bind_proof_storage(storage)
        assert storage.store_chain(chain)
        assert chain.register_sub_chain("orders", {"domain_type": "generic"})
        assert chain.add_proof("orders", "a" * 64, {"latest_block_index": 1, "latest_merkle_root": "b" * 64})
        assert chain.persist_proof_anchor(storage, "orders", "b" * 64, "a" * 64)
        assert chain.verify_proof("a" * 64, "orders")

        chain.proof_storage = empty
        assert not chain.verify_proof("a" * 64, "orders")
    finally:
        chain._close_journal()
        storage.close()
        empty.close()
