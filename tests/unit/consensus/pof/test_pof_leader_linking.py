"""Leader-to-leader linking through ProofOfFederation.

Each leader node runs its own single-node ledger signed under PoA-style
local authority; PoF links those leaders by rotating block authorship by
height and letting every peer verify the current leader's block.

Block validation collects trailing leader endorsements and requires a
quorum of distinct validators (2n/3 + 1 over the membership epoch for the
height) on top of the rotation schedule: the first endorsement must come
from the height's leader. ``verify_quorum_signatures`` remains the
standalone message-level helper with the same threshold rule.
"""

import copy

from hierachain.consensus.proof_of_federation import ProofOfFederation
from hierachain.core.block import Block
from hierachain.security.security_utils import KeyPair

LEADER_IDS = ("leader-a", "leader-b", "leader-c", "leader-d")


def _make_keys() -> dict[str, KeyPair]:
    return {leader_id: KeyPair.generate() for leader_id in LEADER_IDS}


def _make_node(own_id: str, keys: dict[str, KeyPair]) -> ProofOfFederation:
    node = ProofOfFederation(
        name=f"pof-{own_id}", signing_key_hex=keys[own_id].private_key
    )
    for leader_id in LEADER_IDS:
        assert node.add_validator(
            leader_id, {"public_key": keys[leader_id].public_key}
        )
    return node


def _genesis() -> Block:
    return Block(
        index=0,
        timestamp=1000.0,
        previous_hash="0" * 64,
        events=[{"event": "genesis", "entity_id": "genesis", "timestamp": 1000.0}],
    )


def _event_block(index: int, previous: Block, quantity: int = 5) -> Block:
    return Block(
        index=index,
        timestamp=previous.timestamp + 10.0,
        previous_hash=previous.hash,
        events=[
            {
                "event": "production_start",
                "entity_id": "LOT-001",
                "timestamp": previous.timestamp + 10.0,
                "details": {"quantity": quantity},
            }
        ],
    )


def test_rotation_assigns_each_height_to_expected_leader() -> None:
    keys = _make_keys()
    node = _make_node("leader-a", keys)
    for height in range(2 * len(LEADER_IDS)):
        assert node.get_current_leader(height) == LEADER_IDS[height % len(LEADER_IDS)]
    assert {node.get_current_leader(h) for h in range(len(LEADER_IDS))} == set(LEADER_IDS)


def test_leader_block_verifies_on_other_leader_nodes() -> None:
    keys = _make_keys()
    node_a = _make_node("leader-a", keys)
    node_b = _make_node("leader-b", keys)
    node_c = _make_node("leader-c", keys)

    genesis = _genesis()
    height_one_leader = node_a.get_current_leader(1)
    assert height_one_leader == "leader-b"

    block = _event_block(1, genesis)
    finalized = node_b.finalize_block(block, "leader-b")
    assert finalized.to_event_list()[-1]["event"] == "consensus_finalization"
    # The proposer's endorsement alone does not reach the 3-of-4 quorum.
    assert node_a.validate_block(finalized, genesis) is False

    endorsed_a = node_a.add_endorsement(block, "leader-a")
    endorsed_c = node_c.add_endorsement(block, "leader-c")
    quorum_block = node_b.assemble_quorum_block(block, finalized, endorsed_a, endorsed_c)
    endorsements = [
        e for e in quorum_block.to_event_list() if e["event"] == "consensus_finalization"
    ]
    assert len(endorsements) == 3

    assert node_b.validate_block(quorum_block, genesis) is True
    assert node_a.validate_block(quorum_block, genesis) is True
    assert node_c.validate_block(quorum_block, genesis) is True


def test_wrong_height_leader_block_rejected_by_peers() -> None:
    keys = _make_keys()
    node_a = _make_node("leader-a", keys)
    node_b = _make_node("leader-b", keys)

    genesis = _genesis()
    assert node_a.get_current_leader(1) == "leader-b"

    block = _event_block(1, genesis)
    misclaimed = node_a.finalize_block(block, "leader-a")
    # Rotation refusal: no endorsement is attached for the wrong height.
    assert [e["event"] for e in misclaimed.to_event_list()] == ["production_start"]
    assert node_b.validate_block(misclaimed, genesis) is False


def test_tampered_payload_invalidates_leader_signature() -> None:
    keys = _make_keys()
    node_a = _make_node("leader-a", keys)
    node_b = _make_node("leader-b", keys)

    genesis = _genesis()
    block = _event_block(1, genesis, quantity=5)
    finalized = node_b.finalize_block(block, "leader-b")
    endorsed_a = node_a.add_endorsement(block, "leader-a")
    node_c = _make_node("leader-c", keys)
    endorsed_c = node_c.add_endorsement(block, "leader-c")
    quorum_block = node_b.assemble_quorum_block(block, finalized, endorsed_a, endorsed_c)
    assert node_a.validate_block(quorum_block, genesis) is True

    events = copy.deepcopy(quorum_block.to_event_list())
    events[0]["details"] = {"quantity": 999}
    tampered = Block(
        index=finalized.index,
        previous_hash=finalized.previous_hash,
        timestamp=finalized.timestamp,
        events=events,
        nonce=finalized.nonce,
        creator_id=finalized.creator_id,
    )
    assert tampered.hash != finalized.hash
    assert node_a.validate_block(tampered, genesis) is False


def test_quorum_helper_requires_two_thirds_plus_one_distinct_leaders() -> None:
    keys = _make_keys()
    node = _make_node("leader-a", keys)
    message = b"proof-anchor:LOT-001:height-7"

    def entry(leader_id: str) -> dict[str, str]:
        return {"validator_id": leader_id, "signature": keys[leader_id].sign(message)}

    two = [entry("leader-a"), entry("leader-b")]
    assert node.verify_quorum_signatures(message, two) is False

    three = two + [entry("leader-c")]
    assert node.verify_quorum_signatures(message, three) is True

    duplicated = [entry("leader-a"), entry("leader-a"), entry("leader-b")]
    assert node.verify_quorum_signatures(message, duplicated) is False

    outsider = {
        "validator_id": "leader-x",
        "signature": KeyPair.generate().sign(message),
    }
    assert node.verify_quorum_signatures(message, two + [outsider]) is False
    assert node.verify_quorum_signatures(b"proof-anchor:other", three) is False


def test_no_validators_no_leader_no_quorum() -> None:
    empty = ProofOfFederation()
    assert empty.get_current_leader(0) is None
    assert empty.verify_quorum_signatures(b"anything", []) is False


def test_finalize_without_signing_key_cannot_produce_verifiable_block() -> None:
    keys = _make_keys()
    unsigned = ProofOfFederation(name="pof-unsigned")
    for leader_id in LEADER_IDS:
        assert unsigned.add_validator(
            leader_id, {"public_key": keys[leader_id].public_key}
        )
    verifier = _make_node("leader-a", keys)

    genesis = _genesis()
    block = _event_block(1, genesis)
    finalized = unsigned.finalize_block(block, "leader-b")

    assert [e["event"] for e in finalized.to_event_list()] == ["production_start"]
    assert verifier.validate_block(finalized, genesis) is False
