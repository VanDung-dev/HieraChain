import json
import random
from collections.abc import Callable
from pathlib import Path

import pytest

from hierachain.consensus.endorsements import endorsement_view, trailing_endorsements
from hierachain.consensus.pof_votes import RoundState, VoteCertificate
from hierachain.consensus.proof_of_federation import ProofOfFederation
from hierachain.core.block import Block
from hierachain.core.cryptographic import KeyPair
from tests.support.clock import ManualClock
from tests.support.federation_network import FederationNetwork, configured_network

NODE_IDS = ("node-a", "node-b", "node-c", "node-d")

Build = Callable[[], FederationNetwork]


@pytest.fixture
def build(manual_clock: ManualClock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Build:
    return lambda: configured_network(manual_clock, tmp_path, monkeypatch, NODE_IDS)


def _assert_same_chain(network: FederationNetwork, nodes: tuple[str, ...] = NODE_IDS) -> None:
    assert len({tuple(network.hashes(node_id)) for node_id in nodes}) == 1


def _views(network: FederationNetwork, node_id: str) -> list[int | None]:
    return [endorsement_view(trailing_endorsements(block)[0]) for block in network.chains[node_id].chain[1:]]


def _locked_hash(network: FederationNetwork, node_id: str) -> str | None:
    lock = network.rounds(node_id)._voter.lock_at(1)
    return None if lock is None else lock.block.hash


def test_every_node_commits_its_own_events_into_one_chain(build: Build) -> None:
    network = build()
    for node_id in NODE_IDS:
        network.submit(node_id, f"item-{node_id}")

    network.run(120)

    _assert_same_chain(network)
    assert sorted(map(str, network.entities("node-a"))) == [f"item-{node_id}" for node_id in NODE_IDS]
    assert all(not chain.pending_events for chain in network.chains.values())


def test_next_leader_takes_over_when_the_scheduled_leader_is_down(build: Build) -> None:
    network = build()
    network.submit("node-a", "first")
    network.run(60)
    height = len(network.hashes("node-a"))
    network.down = {network.leader()}
    alive = tuple(node_id for node_id in NODE_IDS if node_id not in network.down)
    for node_id in alive:
        network.submit(node_id, f"after-{node_id}")

    network.run(120)

    _assert_same_chain(network, alive)
    assert len(network.hashes(alive[0])) > height
    assert {f"after-{node_id}" for node_id in alive} <= set(network.entities(alive[0]))
    assert any(view != 0 for view in _views(network, alive[0]))

    returned = network.down.pop()
    network.run(60)
    _assert_same_chain(network)
    assert returned not in network.down


def test_no_block_is_final_without_a_quorum(build: Build) -> None:
    network = build()
    network.submit("node-a", "waiting")
    network.down = {"node-c", "node-d"}

    network.run(120)
    assert len(network.hashes("node-a")) == 1

    network.down = {"node-d"}
    network.run(60)
    assert network.entities("node-a") == ["waiting"]
    _assert_same_chain(network, ("node-a", "node-b", "node-c"))


@pytest.mark.parametrize("restart", [False, True])
def test_block_locked_by_a_failed_leader_is_finished_unchanged(build: Build, restart: bool) -> None:
    network = build()
    for node_id in NODE_IDS:
        network.submit(node_id, f"item-{node_id}")
    crashed: list[str] = []

    def crash_after_the_first_foreign_lock(sender: str, receiver: str, _path: str) -> bool:
        leader = network.leader()
        if not crashed and any(_locked_hash(network, node_id) for node_id in NODE_IDS if node_id != leader):
            crashed.append(leader)
        return bool({sender, receiver} & set(crashed))

    network.loses = crash_after_the_first_foreign_lock
    while not crashed:
        network.tick()
    failed = crashed[0]
    locks = [locked for node_id in NODE_IDS if (locked := _locked_hash(network, node_id)) is not None]
    assert len(locks) == 2 and len(set(locks)) == 1
    assert all(len(chain.chain) == 1 for chain in network.chains.values())

    network.loses = lambda _sender, _receiver, _path: False
    network.down = {failed}
    alive = tuple(node_id for node_id in NODE_IDS if node_id != failed)
    if restart:
        for node_id in alive:
            network.restart(node_id)
    network.run(60)

    _assert_same_chain(network, alive)
    assert network.hashes(alive[0])[1] in locks


def test_locked_node_votes_for_another_block_only_with_a_newer_certificate() -> None:
    locked, other = (
        Block(
            index=1, events=[{"entity_id": name, "event": "check", "timestamp": 1.0}], timestamp=1.0, previous_hash="0"
        )
        for name in ("locked", "other")
    )
    state = RoundState(height=1).commit(locked, VoteCertificate("prepare", 1, 2, locked.hash, {}))
    assert state is not None

    assert state.prepare(2, other.hash, 2) is None
    assert state.prepare(3, other.hash, None) is None
    assert state.prepare(3, other.hash, 1) is None
    assert state.prepare(3, other.hash, 3) is None
    assert state.prepare(1, locked.hash, None) is None
    assert state.prepare(3, locked.hash, None) is not None
    assert state.prepare(3, other.hash, 2) is not None
    assert state.commit(other, VoteCertificate("prepare", 1, 1, other.hash, {})) is None
    assert RoundState.from_dict(json.loads(json.dumps(state.to_dict()))).to_dict() == state.to_dict()


def test_node_that_was_away_catches_up_past_one_status_page(
    build: Build, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("hierachain.hierarchical.main_chain.federation._BLOCKS_PER_STATUS", 2)
    network = build()
    network.down = {"node-d"}
    for number in range(6):
        network.submit("node-a", f"item-{number}")
        network.run(60)
    assert len(network.hashes("node-a")) == 7
    assert len(network.hashes("node-d")) == 1

    network.down = set()
    network.run(60)

    _assert_same_chain(network)


def test_voter_refuses_when_its_vote_cannot_be_stored(build: Build) -> None:
    network = build()
    network.submit("node-a", "item")
    for node_id in ("node-b", "node-c"):
        network.stores[node_id].fail = True

    network.run(80)

    assert all(len(chain.chain) == 1 for chain in network.chains.values())


def test_append_requires_a_commit_certificate_from_the_quorum(build: Build) -> None:
    network = build()
    network.submit("node-a", "item")
    federation = network.rounds("node-d")
    network.down = {"node-d"}
    network.run(60)
    source = network.chains["node-a"]
    block = source.chain[1]
    certificate = network.rounds("node-a")._voter.finality_of(block)
    assert certificate is not None
    genesis = source.chain[0].to_dict()

    signatures = dict(certificate.signatures)
    signatures.pop(next(iter(signatures)))
    forged: list[VoteCertificate] = [
        VoteCertificate("commit", 1, certificate.view, block.hash, signatures),
        VoteCertificate("prepare", 1, certificate.view, block.hash, certificate.signatures),
        VoteCertificate("commit", 1, certificate.view + 1, block.hash, certificate.signatures),
    ]
    assert not any(federation.append(block, candidate, genesis) for candidate in forged)
    assert federation.append(block, certificate, genesis)
    assert network.hashes("node-d") == network.hashes("node-a")


def test_endorsement_guard_allows_a_later_view_only(build: Build) -> None:
    network = build()
    consensus = network.chains["node-a"].consensus
    assert isinstance(consensus, ProofOfFederation)

    assert consensus.sign_endorsement("a" * 64, "node-a", 1, 2) is not None
    assert consensus.sign_endorsement("a" * 64, "node-a", 1, 2) is not None
    assert consensus.sign_endorsement("b" * 64, "node-a", 1, 2) is None
    assert consensus.sign_endorsement("b" * 64, "node-a", 1, 1) is None
    assert consensus.sign_endorsement("b" * 64, "node-a", 1, 3) is not None

    network.restart("node-a")
    restarted = network.chains["node-a"].consensus
    assert isinstance(restarted, ProofOfFederation)
    assert restarted.sign_endorsement("c" * 64, "node-a", 1, 3) is None


def test_sub_chain_registration_never_changes_the_federation_members(build: Build) -> None:
    network = build()
    chain = network.chains["node-a"]
    assert chain.register_sub_chain("orders", {
        "domain_type": "generic", "sub_chain_name": "orders", "public_key": KeyPair.generate().public_key,
    })

    network.run(80)

    assert all(peer.is_sub_chain_registered("orders") for peer in network.chains.values())
    for peer in network.chains.values():
        assert isinstance(peer.consensus, ProofOfFederation)
        assert tuple(peer.consensus.validators) == NODE_IDS


def test_conflicting_registration_loses_and_does_not_block_the_chain(build: Build) -> None:
    network = build()
    for node_id, domain in (("node-a", "generic"), ("node-b", "logistics")):
        network.chains[node_id].register_sub_chain("orders", {"domain_type": domain, "sub_chain_name": "orders"})
        network.submit(node_id, f"item-{node_id}")

    network.run(120)

    _assert_same_chain(network)
    assert sorted(map(str, network.entities("node-c"))) == ["item-node-a", "item-node-b"]
    domains = {
        str((chain.sub_chain_registration("orders") or {}).get("domain_type")) for chain in network.chains.values()
    }
    assert len(domains) == 1


@pytest.mark.parametrize("seed", range(6))
def test_random_failures_never_split_the_chain(build: Build, seed: int) -> None:
    chaos = random.Random(seed)
    network = build()
    network.order = lambda receivers: chaos.sample(receivers, len(receivers))
    loss = chaos.choice([0.05, 0.15, 0.3])
    network.loses = lambda _sender, _receiver, _path: chaos.random() < loss
    final: dict[int, str] = {}

    def check() -> None:
        for node_id in NODE_IDS:
            for height, block_hash in enumerate(network.hashes(node_id)[1:], start=1):
                assert final.setdefault(height, block_hash) == block_hash

    for step in range(300):
        if chaos.random() < 0.05:
            network.down = set(chaos.sample(NODE_IDS, chaos.choice([0, 0, 1, 1, 2])))
        if chaos.random() < 0.05:
            network.restart(chaos.choice(NODE_IDS))
        if chaos.random() < 0.1:
            node_id = chaos.choice(NODE_IDS)
            network.submit(node_id, f"item-{step}")
        network.tick(chaos.choice([0.5, 1.0, 3.0]))
        check()
    network.loses = lambda _sender, _receiver, _path: False
    network.down = set()
    submitted = {
        str(event["entity_id"]) for chain in network.chains.values() for event in chain.pending_events
    }

    network.run(250)

    check()
    _assert_same_chain(network)
    assert len(final) > 1
    assert submitted <= set(map(str, network.entities("node-a")))
