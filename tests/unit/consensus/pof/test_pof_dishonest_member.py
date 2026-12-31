import itertools
import random
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest

from hierachain.consensus.pof_votes import VoteCertificate
from hierachain.core.block import Block
from hierachain.core.block_verifier import sign_block
from hierachain.hierarchical.main_chain import MainChain
from tests.support.clock import ManualClock
from tests.support.federation_network import (
    ConsensusStore,
    FederationNetwork,
    configured_network,
)

HONEST = ("node-a", "node-b", "node-c")
TRAITOR = "node-d"

Build = Callable[[], FederationNetwork]


@pytest.fixture
def build(manual_clock: ManualClock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Build:
    return lambda: configured_network(manual_clock, tmp_path, monkeypatch, (*HONEST, TRAITOR))


def _vote_for_anything(
    network: FederationNetwork, instance: str, path: str, body: Mapping[str, object],
) -> Mapping[str, object] | None:
    if path != "vote":
        return None
    raw, view = body["block"], body.get("view")
    assert isinstance(raw, dict)
    certificate = VoteCertificate.from_dict(body.get("certificate"))
    if certificate is not None:
        view = certificate.view
    assert isinstance(view, int)
    signature = network.rounds(instance)._voter.sign(
        "prepare" if certificate is None else "commit", view, Block.from_verified_dict(raw),
    )
    return {"signature": signature}


def _forget_votes(network: FederationNetwork, instance: str) -> None:
    network.stores[instance] = ConsensusStore()
    network.restart(instance)


@pytest.mark.parametrize("seed", range(12))
def test_member_signing_contradictory_votes_never_splits_the_chain(build: Build, seed: int) -> None:
    chaos = random.Random(seed)
    network = build()
    twin = network.add_twin(TRAITOR)
    side: set[str] = set()
    network.sees_twin = lambda sender: sender in side
    network.order = lambda receivers: chaos.sample(receivers, len(receivers))
    loss = chaos.choice([0.0, 0.1, 0.25])
    network.loses = lambda _sender, _receiver, _path: chaos.random() < loss
    final: dict[int, str] = {}
    double_signed = 0

    def lie(instance: str, path: str, body: Mapping[str, object]) -> Mapping[str, object] | None:
        nonlocal double_signed
        if instance not in (TRAITOR, twin):
            return None
        reply = _vote_for_anything(network, instance, path, body)
        double_signed += reply is not None
        if path == "status" and chaos.random() < 0.5:
            height = body["height"]
            assert isinstance(height, int)
            return {**network.rounds(instance).status(height), "locked_block": None, "lock": None}
        return reply

    def check() -> None:
        for node_id in HONEST:
            for height, block_hash in enumerate(network.hashes(node_id)[1:], start=1):
                assert final.setdefault(height, block_hash) == block_hash

    network.tamper = lie
    for step in range(300):
        if chaos.random() < 0.3:
            side.clear()
            side.update(chaos.sample(HONEST, chaos.choice([1, 2])))
        if chaos.random() < 0.2:
            _forget_votes(network, chaos.choice([TRAITOR, twin]))
        if chaos.random() < 0.15:
            network.submit(chaos.choice([*HONEST, TRAITOR, twin]), f"item-{step}")
        network.tick(chaos.choice([0.5, 1.0, 3.0]))
        check()
    network.loses = lambda _sender, _receiver, _path: False
    for node_id in HONEST:
        network.submit(node_id, f"last-{node_id}")

    network.run(300)

    check()
    assert double_signed
    assert len({tuple(network.hashes(node_id)) for node_id in HONEST}) == 1
    assert {f"last-{node_id}" for node_id in HONEST} <= set(network.entities("node-a"))


def test_leader_cannot_replace_a_block_it_finalized_with_one_honest_member(build: Build) -> None:
    network = build()
    network.submit(TRAITOR, "original")
    reached = {TRAITOR, "node-a", "node-b"}
    network.loses = lambda sender, receiver, path: (
        sender != TRAITOR and receiver != TRAITOR
        or not {sender, receiver} <= reached
        or path == "append" and receiver != "node-a"
    )
    while len(network.hashes("node-a")) == 1:
        network.tick()
    original = network.hashes("node-a")[1]
    assert len(network.hashes("node-b")) == len(network.hashes("node-c")) == 1

    def lie(instance: str, path: str, body: Mapping[str, object]) -> Mapping[str, object] | None:
        if instance == TRAITOR:
            return _vote_for_anything(network, instance, path, body)
        if instance == "node-a" or path != "status":
            return None
        height = body["height"]
        assert isinstance(height, int)
        return {**network.rounds(instance).status(height), "locked_block": None, "lock": None}

    network.stores[TRAITOR] = ConsensusStore()
    network.chains[TRAITOR].chain[1:] = []
    network.restart(TRAITOR)
    network.submit(TRAITOR, "replacement")
    network.tamper = lie
    network.down = {"node-a"}
    network.loses = lambda sender, receiver, _path: TRAITOR not in (sender, receiver)
    network.run(120)
    assert all(len(network.hashes(node_id)) == 1 for node_id in ("node-b", "node-c", TRAITOR))

    network.tamper = lambda _instance, _path, _body: None
    network.down = {TRAITOR}
    network.loses = lambda _sender, _receiver, _path: False
    network.run(60)
    assert all(network.hashes(node_id)[1] == original for node_id in HONEST)


def test_ever_older_genesis_blocks_do_not_stall_the_first_block(build: Build) -> None:
    network = build()
    ages = itertools.count(1)

    def older_genesis() -> Mapping[str, object]:
        own = network.chains[TRAITOR].chain[0]
        genesis = Block(
            index=0, events=own.to_event_list(), timestamp=own.timestamp - 1000 * next(ages),
            previous_hash="0",
        )
        sign_block(genesis, TRAITOR, network.keys[TRAITOR])
        return genesis.to_dict()

    def lie(instance: str, path: str, body: Mapping[str, object]) -> Mapping[str, object] | None:
        if instance != TRAITOR or path != "status":
            return None
        return {"tip_index": 0, "blocks": [], "genesis": older_genesis()}

    network.tamper = lie
    network.order = lambda receivers: sorted(receivers, reverse=True)
    network.submit("node-a", "first")

    network.run(120)

    assert network.entities("node-a") == ["first"]
    assert len({tuple(network.hashes(node_id)) for node_id in HONEST}) == 1


def test_endless_fake_history_does_not_trap_a_node(build: Build) -> None:
    network = build()
    network.submit("node-a", "first")
    network.run(60)
    pages = 0

    def lie(instance: str, path: str, body: Mapping[str, object]) -> Mapping[str, object] | None:
        nonlocal pages
        if instance != TRAITOR or path != "status":
            return None
        pages += 1
        assert pages < 500
        height = body["height"]
        assert isinstance(height, int)
        parent = network.hashes("node-a")[-1]
        block = Block(
            index=height, events=[{"entity_id": "fake", "event": "check", "timestamp": 1.0}],
            timestamp=network.clock.now, previous_hash=parent,
        )
        sign_block(block, TRAITOR, network.keys[TRAITOR])
        return {"tip_index": 10**9, "blocks": [block.to_dict()]}

    network.tamper = lie
    network.order = lambda receivers: sorted(receivers, reverse=True)
    network.submit("node-b", "second")

    network.run(120)

    assert network.entities("node-b") == ["first", "second"]


def test_block_dated_in_the_future_is_not_endorsed(build: Build, monkeypatch: pytest.MonkeyPatch) -> None:
    network = build()
    create_block = MainChain.create_block

    def create_future_block(chain: MainChain, events: list[dict[str, object]]) -> Block:
        block = create_block(chain, events)
        if chain is not network.chains[TRAITOR]:
            return block
        return Block(
            index=block.index, events=block.to_event_list(), timestamp=network.clock.now + 290,
            previous_hash=block.previous_hash, nonce=block.nonce, creator_id=block.creator_id,
        )

    monkeypatch.setattr(MainChain, "create_block", create_future_block)
    network.submit(TRAITOR, "future")
    network.submit("node-a", "honest")

    network.run(120)

    assert network.entities("node-a") == ["honest"]
    assert all(block.timestamp <= network.clock.now for block in network.chains["node-a"].chain)
