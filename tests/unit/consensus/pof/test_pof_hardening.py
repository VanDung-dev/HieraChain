import copy
import json

import pytest

from hierachain.config.settings import settings
from hierachain.consensus.proof_of_federation import (
    ProofOfFederation,
    _endorsement_event,
    _verify_block_quorum,
    endorsement_message,
    validators_from_env,
)
from hierachain.core.block import Block
from hierachain.core.cryptographic import KeyPair, verify_signature

LEADER_IDS = ("leader-a", "leader-b", "leader-c", "leader-d")


def _keys(*leader_ids: str) -> dict[str, KeyPair]:
    return {leader_id: KeyPair.generate() for leader_id in leader_ids}


def _make_node(
    own_id: str,
    keys: dict[str, KeyPair],
    leader_ids: tuple[str, ...] = LEADER_IDS,
) -> ProofOfFederation:
    node = ProofOfFederation(
        name=f"pof-{own_id}", signing_key_hex=keys[own_id].private_key
    )
    for leader_id in leader_ids:
        assert node.add_validator(
            leader_id, {"public_key": keys[leader_id].public_key}
        )
    return node


def _make_nodes(
    leader_ids: tuple[str, ...] = LEADER_IDS,
) -> tuple[dict[str, KeyPair], dict[str, ProofOfFederation]]:
    keys = _keys(*leader_ids)
    nodes = {
        leader_id: _make_node(leader_id, keys, leader_ids)
        for leader_id in leader_ids
    }
    return keys, nodes


def _genesis() -> Block:
    return Block(
        index=0,
        timestamp=1000.0,
        previous_hash="0" * 64,
        events=[{"event": "genesis", "entity_id": "genesis", "timestamp": 1000.0}],
    )


def _block(
    index: int,
    previous: Block,
    offset: float = 10.0,
    quantity: int = 5,
    creator_id: str | None = None,
) -> Block:
    return Block(
        index=index,
        timestamp=previous.timestamp + offset,
        previous_hash=previous.hash,
        creator_id=creator_id,
        events=[
            {
                "event": "production_start",
                "entity_id": "LOT-001",
                "timestamp": previous.timestamp + offset,
                "details": {"quantity": quantity},
            }
        ],
    )


def _quorum_block(
    block: Block,
    nodes: dict[str, ProofOfFederation],
    leader_id: str,
    peer_ids: tuple[str, ...],
) -> Block:
    finalized = nodes[leader_id].finalize_block(block, leader_id)
    peer_blocks = [
        nodes[peer_id].add_endorsement(block, peer_id) for peer_id in peer_ids
    ]
    return nodes[leader_id].assemble_quorum_block(block, finalized, *peer_blocks)


def _rebuild_with_events(block: Block, events: list[dict[str, object]]) -> Block:
    return Block(
        index=block.index,
        previous_hash=block.previous_hash,
        timestamp=block.timestamp,
        events=events,
        nonce=block.nonce,
        creator_id=block.creator_id,
    )


@pytest.mark.parametrize(
    "metadata",
    [
        None,
        {},
        {"public_key": ""},
        {"public_key": "zz" * 32},
        {"public_key": "aa" * 31},
        {"public_key": "aa" * 33},
        {"public_key": 123},
    ],
)
def test_add_validator_requires_valid_public_key(metadata: object) -> None:
    node = ProofOfFederation(name="pof-no-key")
    with pytest.raises(ValueError, match="public_key"):
        node.add_validator("leader-a", metadata)  # type: ignore[arg-type]
    assert node.validators == []
    assert node.validator_metadata == {}


def test_duplicate_public_key_rejected() -> None:
    key = KeyPair.generate()
    other_key = KeyPair.generate()
    node = ProofOfFederation(name="pof-duplicate")
    assert node.add_validator("leader-a", {"public_key": key.public_key}) is True
    assert node.add_validator("leader-b", {"public_key": key.public_key}) is False
    assert node.add_validator("leader-a", {"public_key": other_key.public_key}) is False
    assert node.validators == ["leader-a"]
    assert set(node.validator_metadata) == {"leader-a"}


def test_verify_quorum_signatures_deduplicates_by_public_key() -> None:
    key = KeyPair.generate()
    node = ProofOfFederation(name="pof-shared-key")
    node.validators = ["leader-a", "leader-b"]
    node.validator_metadata = {
        "leader-a": {"public_key": key.public_key},
        "leader-b": {"public_key": key.public_key},
    }
    message = b"proof-anchor:LOT-001:height-7"
    signature = key.sign(message)
    entries = [
        {"validator_id": "leader-a", "signature": signature},
        {"validator_id": "leader-b", "signature": signature},
    ]
    assert node.verify_quorum_signatures(message, entries, required_count=1) is True
    assert node.verify_quorum_signatures(message, entries, required_count=2) is False


def test_validators_from_env_validates_keys_and_transport_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key_a = KeyPair.generate()
    key_b = KeyPair.generate()
    monkeypatch.setenv(
        "HRC_POF_VALIDATORS",
        json.dumps(
            {
                "leader-a": {
                    "public_key": key_a.public_key,
                    "base_url": "http://leader-a:2661",
                    "transport_token": "token-a",
                },
                "leader-b": {"public_key": key_b.public_key},
            }
        ),
    )
    assert validators_from_env() == {
        "leader-a": {
            "public_key": key_a.public_key,
            "base_url": "http://leader-a:2661",
            "transport_token": "token-a",
        },
        "leader-b": {
            "public_key": key_b.public_key,
            "base_url": "",
            "transport_token": "",
        },
    }

    monkeypatch.setenv(
        "HRC_POF_VALIDATORS",
        json.dumps(
            {
                "leader-a": {"public_key": key_a.public_key},
                "leader-b": {"public_key": key_a.public_key},
            }
        ),
    )
    with pytest.raises(ValueError, match="duplicate public_key"):
        validators_from_env()

    monkeypatch.setenv(
        "HRC_POF_VALIDATORS",
        json.dumps({"leader-a": {"public_key": "aa" * 31}}),
    )
    with pytest.raises(ValueError, match="public_key"):
        validators_from_env()

    monkeypatch.setenv(
        "HRC_POF_VALIDATORS",
        json.dumps(
            {
                "leader-a": {
                    "public_key": key_a.public_key,
                    "transport_token": 7,
                }
            }
        ),
    )
    with pytest.raises(ValueError, match="transport_token"):
        validators_from_env()


def test_validate_block_rejects_wrong_previous_and_skipped_height() -> None:
    genesis = _genesis()

    _, nodes = _make_nodes()
    unsigned = _block(1, genesis)
    wrong_previous = Block(
        index=1,
        timestamp=unsigned.timestamp,
        previous_hash="ff" * 32,
        events=unsigned.to_event_list(),
    )
    wrong_block = _quorum_block(
        wrong_previous, nodes, "leader-b", ("leader-a", "leader-c")
    )
    assert nodes["leader-a"].validate_block(wrong_block, genesis) is False

    _, nodes = _make_nodes()
    skipped = _block(2, genesis)
    skipped_block = _quorum_block(
        skipped, nodes, "leader-c", ("leader-a", "leader-b")
    )
    assert nodes["leader-a"].validate_block(skipped_block, genesis) is False


def test_validate_block_rejects_far_future_timestamp() -> None:
    _, nodes = _make_nodes()
    genesis = _genesis()
    block = _block(1, genesis, offset=7200.0)
    quorum_block = _quorum_block(block, nodes, "leader-b", ("leader-a", "leader-c"))
    assert nodes["leader-a"].validate_block(quorum_block, genesis) is False


def test_min_validators_enforced_in_add_endorsement_and_validate() -> None:
    key = KeyPair.generate()
    node = ProofOfFederation(
        name="pof-single", signing_key_hex=key.private_key
    )
    assert node.add_validator("leader-a", {"public_key": key.public_key}) is True

    genesis = _genesis()
    block = _block(1, genesis)
    endorsed = node.add_endorsement(block, "leader-a")
    assert endorsed is block
    assert node.sign_endorsement(block.hash, "leader-a", 1) is None
    assert node.validate_block(block, genesis) is False
    with pytest.raises(RuntimeError, match="cannot create blocks"):
        node.finalize_block(block, "leader-a")


def test_validate_block_rejects_member_missing_metadata() -> None:
    leader_ids = ("leader-a", "leader-b", "leader-c")
    _, nodes = _make_nodes(leader_ids)
    genesis = _genesis()
    block = _block(1, genesis)
    quorum_block = _quorum_block(block, nodes, "leader-b", ("leader-a",))

    verifier = nodes["leader-a"]
    del verifier.validator_metadata["leader-c"]
    assert verifier.validate_block(quorum_block, genesis) is False


def test_verify_block_quorum_rejects_wrong_round() -> None:
    _, nodes = _make_nodes()
    genesis = _genesis()
    block = _block(1, genesis)
    quorum_block = _quorum_block(block, nodes, "leader-b", ("leader-a", "leader-c"))

    events = copy.deepcopy(quorum_block.to_event_list())
    for event in events:
        if event.get("event") == "consensus_finalization":
            details = event["details"]
            assert isinstance(details, dict)
            details["round"] = 999
            break
    tampered_round = _rebuild_with_events(quorum_block, events)
    assert _verify_block_quorum(tampered_round, nodes["leader-a"].validator_metadata) is False
    assert nodes["leader-a"].validate_block(tampered_round, genesis) is False


def test_verify_block_quorum_rejects_wrong_consensus_type() -> None:
    _, nodes = _make_nodes()
    genesis = _genesis()
    block = _block(1, genesis)
    quorum_block = _quorum_block(block, nodes, "leader-b", ("leader-a", "leader-c"))

    events = copy.deepcopy(quorum_block.to_event_list())
    for event in events:
        if event.get("event") == "consensus_finalization":
            details = event["details"]
            assert isinstance(details, dict)
            details["consensus_type"] = "proof_of_authority"
    tampered_type = _rebuild_with_events(quorum_block, events)
    assert _verify_block_quorum(
        tampered_type, nodes["leader-a"].validator_metadata, signer_id="leader-b"
    ) is False
    assert nodes["leader-a"].validate_block(tampered_type, genesis) is False
    assert nodes["leader-a"].verify_endorsement_proposal(tampered_type, genesis) is False


def test_quorum_tolerates_one_invalid_endorsement() -> None:
    _, nodes = _make_nodes()
    genesis = _genesis()
    block = _block(1, genesis)
    quorum_block = _quorum_block(
        block, nodes, "leader-b", ("leader-a", "leader-c", "leader-d")
    )

    events = copy.deepcopy(quorum_block.to_event_list())
    for event in events:
        if event.get("event") == "consensus_finalization":
            details = event["details"]
            assert isinstance(details, dict)
            if details.get("leader_id") == "leader-d":
                details["signature"] = "00" * 64
    corrupted = _rebuild_with_events(quorum_block, events)

    assert _verify_block_quorum(corrupted, nodes["leader-a"].validator_metadata) is True
    assert nodes["leader-a"].validate_block(corrupted, genesis) is True


def test_invalid_scheduled_leader_endorsement_rejects_block() -> None:
    _, nodes = _make_nodes()
    genesis = _genesis()
    block = _block(1, genesis)
    quorum_block = _quorum_block(
        block, nodes, "leader-b", ("leader-a", "leader-c", "leader-d")
    )

    events = copy.deepcopy(quorum_block.to_event_list())
    for event in events:
        if event.get("event") == "consensus_finalization":
            details = event["details"]
            assert isinstance(details, dict)
            if details.get("leader_id") == "leader-b":
                details["signature"] = "00" * 64
    corrupted = _rebuild_with_events(quorum_block, events)

    assert _verify_block_quorum(
        corrupted,
        nodes["leader-a"].validator_metadata,
        signer_id="leader-b",
    ) is False
    assert nodes["leader-a"].validate_block(corrupted, genesis) is False


def test_peer_cannot_double_sign_same_height() -> None:
    _, nodes = _make_nodes()
    genesis = _genesis()
    block = _block(1, genesis)
    other_block = _block(1, genesis, quantity=6)

    signer = nodes["leader-c"]
    first_hash = "aa" * 32
    assert signer.sign_endorsement(first_hash, "leader-c", 3) is not None
    assert signer.sign_endorsement("bb" * 32, "leader-c", 3) is None
    assert signer.sign_endorsement(first_hash, "leader-c", 3) is not None

    endorser = nodes["leader-a"]
    endorsed = endorser.add_endorsement(block, "leader-a")
    assert endorsed is not block
    assert endorser.add_endorsement(other_block, "leader-a") is other_block

    leader = nodes["leader-b"]
    assert leader.finalize_block(block, "leader-b") is not block
    with pytest.raises(RuntimeError, match="already endorsed"):
        leader.finalize_block(other_block, "leader-b")


def test_membership_survives_restart_without_rewriting_history() -> None:
    keys = _keys("leader-a", "leader-b", "leader-c", "leader-d", "leader-e")
    original = _make_node("leader-a", keys, ("leader-a", "leader-b", "leader-c"))
    assert original.get_current_leader(5) == "leader-c"
    assert original.add_validator(
        "leader-d", {"public_key": keys["leader-d"].public_key}
    )
    assert original.sign_endorsement("ab" * 32, "leader-a", 5) is not None

    state = json.loads(json.dumps(original.export_state()))

    fresh = ProofOfFederation(
        name="pof-restored", signing_key_hex=keys["leader-a"].private_key
    )
    for leader_id in LEADER_IDS:
        assert fresh.add_validator(
            leader_id, {"public_key": keys[leader_id].public_key}
        )
    fresh.import_state(state)

    assert fresh.export_state() == state
    assert fresh.get_current_leader(3) == "leader-a"
    assert fresh.sign_endorsement("cd" * 32, "leader-a", 5) is None
    assert fresh.sign_endorsement("ab" * 32, "leader-a", 5) is not None

    assert fresh.add_validator(
        "leader-e",
        {"public_key": keys["leader-e"].public_key},
        effective_height=10,
    )
    assert fresh.get_current_leader(3) == "leader-a"
    assert fresh.export_state()["membership_epochs"] == [
        [0, ["leader-a", "leader-b", "leader-c"]],
        [6, ["leader-a", "leader-b", "leader-c", "leader-d"]],
        [10, ["leader-a", "leader-b", "leader-c", "leader-d", "leader-e"]],
    ]


def test_import_state_rejects_malformed_input() -> None:
    node = ProofOfFederation(name="pof-import")
    valid_state: dict[str, object] = {
        "membership_epochs": [[0, ["leader-a"]]],
        "endorsed_hashes": {"1": "ab" * 32},
    }
    node.import_state(valid_state)
    assert node.export_state() == valid_state

    malformed_states: list[dict[str, object]] = [
        {},
        {"membership_epochs": "bad", "endorsed_hashes": {}},
        {"membership_epochs": [[0, ["leader-a"]]], "endorsed_hashes": {"x": "ab" * 32}},
        {"membership_epochs": [[0, ["leader-a"]]], "endorsed_hashes": {"1": 7}},
        {"membership_epochs": [["0", ["leader-a"]]], "endorsed_hashes": {}},
        {"membership_epochs": [[0, [7]]], "endorsed_hashes": {}},
    ]
    for malformed in malformed_states:
        with pytest.raises(ValueError):
            node.import_state(malformed)
    assert node.export_state() == valid_state


def test_finalize_block_fails_loudly_without_authority_or_as_non_validator() -> None:
    _, nodes = _make_nodes()
    genesis = _genesis()
    block = _block(1, genesis)
    leader = nodes["leader-b"]

    with pytest.raises(RuntimeError, match="authority_id is required"):
        leader.finalize_block(block)
    with pytest.raises(RuntimeError, match="authority_id is required"):
        leader.finalize_block(block, None)
    with pytest.raises(RuntimeError, match="cannot create blocks"):
        leader.finalize_block(block, "leader-x")


def test_sign_endorsement_uses_domain_separated_message() -> None:
    keys, nodes = _make_nodes()
    genesis = _genesis()
    block = _block(1, genesis)
    block_hash = block.hash

    details = nodes["leader-b"].sign_endorsement(block_hash, "leader-b", 1)
    assert details is not None
    signature = details["signature"]
    assert isinstance(signature, str)
    assert verify_signature(
        keys["leader-b"].public_key, endorsement_message(block_hash, 1), signature
    )
    assert not verify_signature(
        keys["leader-b"].public_key, block_hash.encode("utf-8"), signature
    )
    assert nodes["leader-a"].verify_endorsement_signature(details, block) is True


def test_legacy_format_signature_rejected_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "POF_ALLOW_LEGACY_SIGNATURES", False)
    keys, nodes = _make_nodes()
    genesis = _genesis()
    block = _block(1, genesis)
    block_hash = block.hash

    legacy_details: dict[str, object] = {
        "consensus_type": "proof_of_federation",
        "leader_id": "leader-b",
        "signature": keys["leader-b"].sign(block_hash.encode("utf-8")),
        "block_hash": block_hash,
        "validators_count": len(LEADER_IDS),
        "round": 1,
        "finalized_at": 1000.0,
    }
    assert nodes["leader-a"].verify_endorsement_signature(legacy_details, block) is False

    events = block.to_event_list()
    for leader_id in ("leader-b", "leader-a", "leader-c"):
        events.append(
            _endorsement_event(
                block,
                leader_id,
                keys[leader_id].sign(block_hash.encode("utf-8")),
                len(LEADER_IDS),
            )
        )
    legacy_block = _rebuild_with_events(block, events)
    assert nodes["leader-a"].validate_block(legacy_block, genesis) is False


def test_legacy_format_signature_verifies_when_explicitly_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "POF_ALLOW_LEGACY_SIGNATURES", True)
    keys, nodes = _make_nodes()
    genesis = _genesis()
    block = _block(1, genesis)
    block_hash = block.hash

    legacy_details: dict[str, object] = {
        "consensus_type": "proof_of_federation",
        "leader_id": "leader-b",
        "signature": keys["leader-b"].sign(block_hash.encode("utf-8")),
        "block_hash": block_hash,
        "validators_count": len(LEADER_IDS),
        "round": 1,
        "finalized_at": 1000.0,
    }
    assert nodes["leader-a"].verify_endorsement_signature(legacy_details, block) is True

    events = block.to_event_list()
    for leader_id in ("leader-b", "leader-a", "leader-c"):
        events.append(
            _endorsement_event(
                block,
                leader_id,
                keys[leader_id].sign(block_hash.encode("utf-8")),
                len(LEADER_IDS),
            )
        )
    legacy_block = _rebuild_with_events(block, events)
    assert nodes["leader-a"].validate_block(legacy_block, genesis) is True


def test_verify_endorsement_signature_rejects_malformed_details() -> None:
    keys, nodes = _make_nodes()
    genesis = _genesis()
    block = _block(1, genesis)
    signature = keys["leader-b"].sign(endorsement_message(block.hash, 1))
    valid_details: dict[str, object] = {
        "leader_id": "leader-b",
        "block_hash": block.hash,
        "round": 1,
        "signature": signature,
    }
    verifier = nodes["leader-a"]
    assert verifier.verify_endorsement_signature(valid_details, block) is True
    assert verifier.verify_endorsement_signature({}, block) is False
    assert (
        verifier.verify_endorsement_signature(
            {**valid_details, "leader_id": "leader-x"}, block
        )
        is False
    )
    assert (
        verifier.verify_endorsement_signature({**valid_details, "round": 2}, block)
        is False
    )
    assert (
        verifier.verify_endorsement_signature(
            {**valid_details, "block_hash": "ff" * 32}, block
        )
        is False
    )
    assert (
        verifier.verify_endorsement_signature({**valid_details, "signature": ""}, block)
        is False
    )
    assert (
        verifier.verify_endorsement_signature({**valid_details, "signature": 7}, block)
        is False
    )


def test_block_with_non_leader_creator_can_be_endorsed_by_leader() -> None:
    _, nodes = _make_nodes()
    genesis = _genesis()
    block = _block(1, genesis, creator_id="leader-a")

    assert nodes["leader-a"].get_current_leader(1) == "leader-b"
    assert block.creator_id == "leader-a"

    finalized = nodes["leader-b"].finalize_block(block, "leader-b")
    assert finalized.creator_id == "leader-a"
    assert nodes["leader-c"].verify_endorsement_proposal(finalized, genesis) is True

    quorum_block = _quorum_block(block, nodes, "leader-b", ("leader-a", "leader-c"))
    assert quorum_block.creator_id == "leader-a"
    endorsements = [
        event["details"]
        for event in quorum_block.to_event_list()
        if event["event"] == "consensus_finalization"
    ]
    assert endorsements[0]["leader_id"] == "leader-b"
    assert nodes["leader-a"].validate_block(quorum_block, genesis) is True


def test_rebuild_endorsed_hashes_restores_double_sign_guard_after_restart() -> None:
    keys, nodes = _make_nodes()
    genesis = _genesis()
    block = _block(1, genesis)
    quorum_block = _quorum_block(block, nodes, "leader-b", ("leader-a", "leader-c"))

    restarted = _make_node("leader-a", keys)
    restarted.rebuild_endorsed_hashes([genesis, quorum_block])

    assert restarted.export_state()["endorsed_hashes"] == {"1": block.hash}
    conflicting = _block(1, genesis, quantity=999)
    assert restarted.sign_endorsement(conflicting.hash, "leader-a", 1) is None
    assert restarted.sign_endorsement(block.hash, "leader-a", 1) is not None


def test_rebuild_endorsed_hashes_ignores_forged_endorsement() -> None:
    keys, nodes = _make_nodes()
    genesis = _genesis()
    block = _block(1, genesis)
    forged = Block(
        index=block.index,
        previous_hash=block.previous_hash,
        timestamp=block.timestamp,
        events=[
            *block.to_event_list(),
            {
                "event": "consensus_finalization",
                "timestamp": block.timestamp,
                "details": {
                    "leader_id": "leader-a",
                    "signature": "00" * 64,
                    "block_hash": block.hash,
                    "round": 1,
                },
            },
        ],
    )

    restarted = _make_node("leader-a", keys)
    restarted.rebuild_endorsed_hashes([forged])

    assert restarted.export_state()["endorsed_hashes"] == {}


def _production_validators(
    keys: dict[str, KeyPair],
    leader_ids: tuple[str, ...],
    scheme: str = "https",
) -> dict[str, dict[str, str]]:
    return {
        leader_id: {
            "public_key": keys[leader_id].public_key,
            "base_url": f"{scheme}://{leader_id}.example:2661",
        }
        for leader_id in leader_ids
    }


def test_production_pof_requires_at_least_min_validators(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hierachain.consensus.proof_of_federation import build_configured_pof

    monkeypatch.setenv("HRC_ENV", "production")
    monkeypatch.delenv("HRC_POF_VALIDATORS", raising=False)
    with pytest.raises(RuntimeError, match="at least 3 configured validators"):
        build_configured_pof("pof-prod")


def test_production_pof_requires_own_identity_in_validator_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hierachain.consensus.proof_of_federation import build_configured_pof

    leader_ids = LEADER_IDS[:3]
    keys = _keys(*leader_ids)
    outsider = KeyPair.generate()
    monkeypatch.setenv("HRC_ENV", "production")
    monkeypatch.setenv(
        "HRC_POF_VALIDATORS",
        json.dumps(_production_validators(keys, leader_ids)),
    )
    with pytest.raises(RuntimeError, match="match a configured validator"):
        build_configured_pof("pof-prod", signing_key_hex=outsider.private_key)


def test_production_pof_requires_transport_credential_and_secure_peer_urls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hierachain.config.settings import get_settings
    from hierachain.consensus.proof_of_federation import build_configured_pof

    leader_ids = LEADER_IDS[:3]
    keys = _keys(*leader_ids)
    monkeypatch.setenv("HRC_ENV", "production")
    monkeypatch.setenv("HRC_AUTH_ENABLED", "true")
    monkeypatch.setattr(get_settings(), "POF_TRANSPORT_TOKEN", "")
    monkeypatch.delenv("HRC_POF_TRANSPORT_TOKEN", raising=False)
    monkeypatch.setenv(
        "HRC_POF_VALIDATORS",
        json.dumps(_production_validators(keys, leader_ids)),
    )
    with pytest.raises(RuntimeError, match="requires a transport credential"):
        build_configured_pof("pof-prod", signing_key_hex=keys["leader-a"].private_key)

    monkeypatch.setattr(get_settings(), "POF_TRANSPORT_TOKEN", "test-token")
    monkeypatch.setenv(
        "HRC_POF_VALIDATORS",
        json.dumps(_production_validators(keys, leader_ids, scheme="http")),
    )
    with pytest.raises(RuntimeError, match="requires HTTPS or a loopback base_url"):
        build_configured_pof("pof-prod", signing_key_hex=keys["leader-a"].private_key)


def test_production_pof_builds_when_fully_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hierachain.config.settings import get_settings
    from hierachain.consensus.proof_of_federation import build_configured_pof

    leader_ids = LEADER_IDS[:3]
    keys = _keys(*leader_ids)
    monkeypatch.setenv("HRC_ENV", "production")
    monkeypatch.setenv("HRC_AUTH_ENABLED", "true")
    monkeypatch.setattr(get_settings(), "POF_TRANSPORT_TOKEN", "test-token")
    monkeypatch.setenv(
        "HRC_POF_VALIDATORS",
        json.dumps(_production_validators(keys, leader_ids)),
    )
    node = build_configured_pof(
        "pof-prod", signing_key_hex=keys["leader-a"].private_key
    )
    assert node.own_leader_id() == "leader-a"
    assert node.get_validator_count() == 3


def test_nonproduction_pof_builds_without_validators(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hierachain.consensus.proof_of_federation import build_configured_pof

    monkeypatch.setenv("HRC_ENV", "test")
    monkeypatch.delenv("HRC_POF_VALIDATORS", raising=False)
    node = build_configured_pof("pof-dev")
    assert node.get_validator_count() == 0
    assert node.own_leader_id() is None


def test_membership_epochs_persist_in_storage_and_survive_restart(tmp_path) -> None:
    from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter

    db_path = tmp_path / "pof-membership.db"
    keys = _keys("leader-a", "leader-b", "leader-c", "leader-d", "leader-e")
    storage = SQLiteAdapter(database_path=str(db_path))
    try:
        original = ProofOfFederation(
            name="pof-persisted", signing_key_hex=keys["leader-a"].private_key
        )
        for leader_id in ("leader-a", "leader-b", "leader-c"):
            assert original.add_validator(
                leader_id,
                {"public_key": keys[leader_id].public_key},
                effective_height=0,
            )
        original.bind_consensus_storage(storage, "persisted-main")
        assert original.add_validator(
            "leader-d",
            {"public_key": keys["leader-d"].public_key},
            effective_height=6,
        )
    finally:
        storage.close()

    reopened = SQLiteAdapter(database_path=str(db_path))
    try:
        restored = ProofOfFederation(
            name="pof-restored", signing_key_hex=keys["leader-a"].private_key
        )
        restored.bind_consensus_storage(reopened, "persisted-main")
        assert restored.get_current_leader(3) == "leader-a"
        assert restored.get_current_leader(5) == "leader-c"
        assert restored.get_current_leader(7) == "leader-d"
        assert restored.export_state() == original.export_state()

        assert restored.add_validator(
            "leader-e",
            {"public_key": keys["leader-e"].public_key},
            effective_height=20,
        )
        assert restored.get_current_leader(3) == "leader-a"
        assert restored.get_current_leader(5) == "leader-c"
        assert restored.export_state()["membership_epochs"] == [
            [0, ["leader-a", "leader-b", "leader-c"]],
            [6, ["leader-a", "leader-b", "leader-c", "leader-d"]],
            [20, ["leader-a", "leader-b", "leader-c", "leader-d", "leader-e"]],
        ]
    finally:
        reopened.close()

    final_storage = SQLiteAdapter(database_path=str(db_path))
    try:
        reloaded = ProofOfFederation(
            name="pof-reloaded", signing_key_hex=keys["leader-a"].private_key
        )
        reloaded.bind_consensus_storage(final_storage, "persisted-main")
        assert reloaded.get_current_leader(3) == "leader-a"
        assert reloaded.get_current_leader(5) == "leader-c"
    finally:
        final_storage.close()


def test_double_sign_state_persists_across_restart(tmp_path) -> None:
    from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter

    db_path = tmp_path / "pof-double-sign.db"
    keys = _keys("leader-a", "leader-b", "leader-c")
    storage = SQLiteAdapter(database_path=str(db_path))
    try:
        node = ProofOfFederation(
            name="pof-signer", signing_key_hex=keys["leader-a"].private_key
        )
        for leader_id in ("leader-a", "leader-b", "leader-c"):
            assert node.add_validator(
                leader_id,
                {"public_key": keys[leader_id].public_key},
                effective_height=0,
            )
        node.bind_consensus_storage(storage, "durable-sign")
        assert node.sign_endorsement("aa" * 32, "leader-a", 5) is not None
    finally:
        storage.close()

    reopened = SQLiteAdapter(database_path=str(db_path))
    try:
        restarted = ProofOfFederation(
            name="pof-signer", signing_key_hex=keys["leader-a"].private_key
        )
        restarted.bind_consensus_storage(reopened, "durable-sign")
        assert restarted.sign_endorsement("bb" * 32, "leader-a", 5) is None
        assert restarted.sign_endorsement("aa" * 32, "leader-a", 5) is not None
    finally:
        reopened.close()


def test_failed_consensus_state_persistence_is_fail_closed() -> None:
    class FailureStorage:
        def __init__(self) -> None:
            self.state: dict[str, object] | None = None
            self.fail = False

        def load_consensus_state(self, chain_name: str) -> dict[str, object] | None:
            del chain_name
            return copy.deepcopy(self.state)

        def save_consensus_state(
            self, chain_name: str, state: dict[str, object]
        ) -> bool:
            del chain_name
            if self.fail:
                return False
            self.state = copy.deepcopy(dict(state))
            return True

    storage = FailureStorage()
    keys = _keys("leader-a", "leader-b", "leader-c", "leader-d")
    node = ProofOfFederation(
        name="pof-fail", signing_key_hex=keys["leader-a"].private_key
    )
    for leader_id in ("leader-a", "leader-b", "leader-c"):
        assert node.add_validator(
            leader_id,
            {"public_key": keys[leader_id].public_key},
            effective_height=0,
        )
    node.bind_consensus_storage(storage, "fail-main")
    storage.fail = True

    assert node.sign_endorsement("aa" * 32, "leader-a", 1) is None
    assert node.export_state()["endorsed_hashes"] == {}
    with pytest.raises(RuntimeError, match="could not be persisted"):
        node.add_validator(
            "leader-d",
            {"public_key": keys["leader-d"].public_key},
            effective_height=2,
        )
    assert "leader-d" not in node.validators
    assert node.export_state()["membership_epochs"] == [
        [0, ["leader-a", "leader-b", "leader-c"]]
    ]
    genesis = _genesis()
    block = _block(1, genesis)
    assert node.add_endorsement(block, "leader-a") is block
    assert node.export_state()["endorsed_hashes"] == {}

    storage.fail = False
    leader = ProofOfFederation(
        name="pof-leader-fail", signing_key_hex=keys["leader-b"].private_key
    )
    for leader_id in ("leader-a", "leader-b", "leader-c"):
        assert leader.add_validator(
            leader_id,
            {"public_key": keys[leader_id].public_key},
            effective_height=0,
        )
    leader.bind_consensus_storage(storage, "fail-finalize")
    storage.fail = True
    with pytest.raises(RuntimeError, match="could not be persisted"):
        leader.finalize_block(block, "leader-b")
    assert leader.export_state()["endorsed_hashes"] == {}


def test_dead_validate_block_proposer_api_is_removed() -> None:
    assert not hasattr(ProofOfFederation, "validate_block_proposer")


def test_assemble_quorum_block_drops_forged_endorsements() -> None:
    _, nodes = _make_nodes()
    genesis = _genesis()
    block = _block(1, genesis)
    finalized = nodes["leader-b"].finalize_block(block, "leader-b")
    endorsed_a = nodes["leader-a"].add_endorsement(block, "leader-a")
    endorsed_c = nodes["leader-c"].add_endorsement(block, "leader-c")
    forged_details = {
        "consensus_type": "proof_of_federation",
        "leader_id": "leader-d",
        "signature": "00" * 64,
        "block_hash": block.hash,
        "validators_count": 4,
        "round": 1,
        "finalized_at": 1000.0,
    }
    forged = _rebuild_with_events(
        block,
        [
            *block.to_event_list(),
            {
                "event": "consensus_finalization",
                "timestamp": 1000.0,
                "details": forged_details,
            },
        ],
    )

    assembled = nodes["leader-b"].assemble_quorum_block(
        block, finalized, endorsed_a, endorsed_c, forged
    )

    assert nodes["leader-a"].validate_block(assembled, genesis) is True
    leaders = [
        event["details"]["leader_id"]
        for event in assembled.to_event_list()
        if event.get("event") == "consensus_finalization"
    ]
    assert leaders.count("leader-d") == 0
    assert set(leaders) == {"leader-a", "leader-b", "leader-c"}


def test_verify_quorum_signatures_uses_membership_at_height() -> None:
    leader_ids = ("leader-a", "leader-b", "leader-c", "leader-d", "leader-e")
    keys = _keys(*leader_ids)
    node = ProofOfFederation(
        name="pof-epoch-quorum", signing_key_hex=keys["leader-a"].private_key
    )
    for leader_id in ("leader-a", "leader-b", "leader-c"):
        assert node.add_validator(
            leader_id, {"public_key": keys[leader_id].public_key}, effective_height=0
        )
    for leader_id in ("leader-d", "leader-e"):
        assert node.add_validator(
            leader_id, {"public_key": keys[leader_id].public_key}, effective_height=10
        )

    message = b"proof-anchor:LOT-001:height-check"

    def entry(leader_id: str) -> dict[str, str]:
        return {"validator_id": leader_id, "signature": keys[leader_id].sign(message)}

    old_members = [entry("leader-a"), entry("leader-b"), entry("leader-c")]
    assert node.verify_quorum_signatures(message, old_members, block_index=3) is True
    assert node.verify_quorum_signatures(message, old_members, block_index=11) is False
    assert (
        node.verify_quorum_signatures(
            message,
            [entry("leader-a"), entry("leader-b"), entry("leader-d")],
            block_index=3,
        )
        is False
    )
    assert (
        node.verify_quorum_signatures(
            message,
            [entry("leader-a"), entry("leader-b"), entry("leader-c"), entry("leader-d")],
            block_index=11,
        )
        is True
    )
    with pytest.raises(ValueError, match="block_index"):
        node.verify_quorum_signatures(message, old_members, block_index=-1)


def test_removed_validator_metadata_is_kept_for_historical_membership(tmp_path) -> None:
    from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter

    db_path = tmp_path / "pof-removed-membership.db"
    keys = _keys("leader-a", "leader-b", "leader-c")
    storage = SQLiteAdapter(database_path=str(db_path))
    try:
        node = ProofOfFederation(
            name="pof-remove", signing_key_hex=keys["leader-a"].private_key
        )
        for leader_id in ("leader-a", "leader-b", "leader-c"):
            assert node.add_validator(
                leader_id, {"public_key": keys[leader_id].public_key}, effective_height=0
            )
        node.bind_consensus_storage(storage, "removed-main")
        assert node.remove_validator("leader-c", effective_height=6) is True
        assert "leader-c" in node.validator_metadata
        assert node.export_state()["validator_public_keys"]["leader-c"] == keys["leader-c"].public_key
    finally:
        storage.close()

    reopened = SQLiteAdapter(database_path=str(db_path))
    try:
        restored = ProofOfFederation(
            name="pof-remove-restored", signing_key_hex=keys["leader-a"].private_key
        )
        restored.bind_consensus_storage(reopened, "removed-main")
        assert restored.validators == ["leader-a", "leader-b"]
        assert restored.get_current_leader(5) == "leader-c"
        assert restored.get_current_leader(6) == "leader-a"
        message = b"proof-anchor:LOT-REMOVED:height-3"
        entries = [
            {"validator_id": leader_id, "signature": keys[leader_id].sign(message)}
            for leader_id in ("leader-a", "leader-b", "leader-c")
        ]
        assert restored.verify_quorum_signatures(message, entries, block_index=3) is True
    finally:
        reopened.close()


def test_historical_pof_block_requires_legacy_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys, nodes = _make_nodes()
    genesis = _genesis()
    block = _block(1, genesis)
    legacy_message = block.hash.encode("utf-8")
    events = block.to_event_list()
    for leader_id in ("leader-b", "leader-a", "leader-c"):
        events.append(
            {
                "event": "consensus_finalization",
                "timestamp": 1000.0,
                "details": {
                    "consensus_type": "proof_of_federation",
                    "leader_id": leader_id,
                    "signature": keys[leader_id].sign(legacy_message),
                    "block_hash": block.hash,
                    "validators_count": len(LEADER_IDS),
                    "round": 1,
                    "finalized_at": 1000.0,
                },
            }
        )
    legacy_block = _rebuild_with_events(block, events)
    monkeypatch.setattr(settings, "POF_ALLOW_LEGACY_SIGNATURES", False)
    assert nodes["leader-a"].validate_block(legacy_block, genesis) is False
    monkeypatch.setattr(settings, "POF_ALLOW_LEGACY_SIGNATURES", True)
    assert nodes["leader-a"].validate_block(legacy_block, genesis) is True
