"""PoF validator configuration, endorsement signing, collection, and endpoint."""

import json
from collections.abc import Mapping
from types import SimpleNamespace
from typing import cast

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hierachain.api.internal import router as internal_router
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.config.settings import get_settings
from hierachain.consensus import pof_client
from hierachain.consensus.pof_client import collect_endorsements, finalize_with_quorum
from hierachain.consensus.proof_of_federation import (
    ProofOfFederation,
    _strip_endorsements,
    build_configured_pof,
    validators_from_env,
)
from hierachain.core.block import Block
from hierachain.security.security_utils import KeyPair, verify_signature

LEADER_IDS = ("leader-a", "leader-b", "leader-c", "leader-d")


def _keys() -> dict[str, KeyPair]:
    return {leader_id: KeyPair.generate() for leader_id in LEADER_IDS}


def _node(own_id: str, keys: dict[str, KeyPair]) -> ProofOfFederation:
    node = ProofOfFederation(
        name=f"pof-{own_id}", signing_key_hex=keys[own_id].private_key
    )
    node.configure_validators(
        {vid: {"public_key": kp.public_key} for vid, kp in keys.items()}
    )
    return node


def _genesis() -> Block:
    return Block(
        index=0,
        timestamp=1000.0,
        previous_hash="0" * 64,
        events=[{"event": "genesis", "entity_id": "genesis", "timestamp": 1000.0}],
    )


def _peer_endorsement(
    node: ProofOfFederation, payload: Mapping[str, object], leader_id: str, genesis: Block,
) -> dict[str, object] | None:
    proposal = Block.from_dict(cast(Mapping[str, object], payload["block"]))
    previous = genesis if proposal.index > 0 else None
    if not node.verify_endorsement_proposal(proposal, previous):
        return None
    unsigned = _strip_endorsements(proposal)
    return node.sign_endorsement(unsigned.hash, leader_id, unsigned.index)


def _block(index: int, previous: Block) -> Block:
    return Block(
        index=index,
        timestamp=previous.timestamp + 10.0,
        previous_hash=previous.hash,
        events=[
            {
                "event": "production_start",
                "entity_id": "LOT-001",
                "timestamp": previous.timestamp + 10.0,
                "details": {"quantity": 5},
            }
        ],
    )


def test_validators_from_env_parses_and_rejects_malformed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "HRC_POF_VALIDATORS",
        json.dumps({"leader-a": {"public_key": "aa" * 32, "base_url": "http://a:2661"}}),
    )
    assert validators_from_env() == {
        "leader-a": {"public_key": "aa" * 32, "base_url": "http://a:2661"}
    }

    monkeypatch.setenv("HRC_POF_VALIDATORS", json.dumps({"leader-a": {}}))
    with pytest.raises(ValueError, match="public_key"):
        validators_from_env()

    monkeypatch.setenv("HRC_POF_VALIDATORS", "[1, 2]")
    with pytest.raises(ValueError, match="JSON object"):
        validators_from_env()


def test_build_configured_pof_registers_validators_and_own_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _keys()
    monkeypatch.setenv(
        "HRC_POF_VALIDATORS",
        json.dumps(
            {vid: {"public_key": kp.public_key} for vid, kp in keys.items()}
        ),
    )
    node = build_configured_pof("pof-test", signing_key_hex=keys["leader-c"].private_key)

    assert node.validators == sorted(LEADER_IDS)
    assert node.own_leader_id() == "leader-c"
    assert ProofOfFederation("pof-empty").own_leader_id() is None


def test_sign_endorsement_only_for_own_identity() -> None:
    keys = _keys()
    node_b = _node("leader-b", keys)
    block_hash = "ab" * 32

    details = node_b.sign_endorsement(block_hash, "leader-b", 7)
    assert details is not None
    assert details["leader_id"] == "leader-b"
    assert details["round"] == 7
    assert verify_signature(
        keys["leader-b"].public_key,
        block_hash.encode("utf-8"),
        cast(str, details["signature"]),
    )

    assert node_b.sign_endorsement(block_hash, "leader-a", 7) is None
    assert ProofOfFederation("pof-unsigned").sign_endorsement(
        block_hash, "leader-b", 7
    ) is None


def test_collect_endorsements_reaches_quorum(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _keys()
    node_a = _node("leader-a", keys)
    node_b = _node("leader-b", keys)
    node_c = _node("leader-c", keys)
    nodes = {"leader-a": node_a, "leader-b": node_b, "leader-c": node_c}
    calls: list[tuple[str, dict[str, object], dict[str, str]]] = []

    def fake_post(
        url: str, json: dict[str, object], headers: dict[str, str], timeout: float
    ) -> httpx.Response:
        calls.append((url, json, headers))
        leader_id = url.split("//")[1].split("/")[0].split(":")[0]
        details = _peer_endorsement(nodes[leader_id], json, leader_id, genesis)
        assert details is not None
        return httpx.Response(200, json=details)

    monkeypatch.setattr(pof_client.httpx, "post", fake_post)

    genesis = _genesis()
    block = _block(1, genesis)
    finalized = node_b.finalize_block(block, "leader-b")
    urls = {"leader-a": "http://leader-a:2661", "leader-c": "http://leader-c:2661"}
    assembled = collect_endorsements(
        node_b, finalized, "orders", urls, token="secret-token"
    )

    assert node_a.validate_block(assembled, genesis) is True
    assert [call[0] for call in calls] == [
        "http://leader-a:2661/internal/pof/endorse",
        "http://leader-c:2661/internal/pof/endorse",
    ]
    assert all(call[2]["X-PoF-Token"] == "secret-token" for call in calls)
    assert all(call[1]["chain_name"] == "orders" for call in calls)


def test_finalize_with_quorum_uses_env_validators(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _keys()
    node_a = _node("leader-a", keys)
    node_b = _node("leader-b", keys)
    node_c = _node("leader-c", keys)
    monkeypatch.setattr(get_settings(), "POF_TRANSPORT_TOKEN", "secret-token")
    monkeypatch.setenv(
        "HRC_POF_VALIDATORS",
        json.dumps(
            {
                vid: {
                    "public_key": kp.public_key,
                    "base_url": f"http://{vid}:2661" if vid != "leader-b" else "",
                }
                for vid, kp in keys.items()
            }
        ),
    )
    nodes = {
        "leader-a": node_a,
        "leader-c": node_c,
        "leader-d": _node("leader-d", keys),
    }

    def fake_post(
        url: str, json: dict[str, object], headers: dict[str, str], timeout: float
    ) -> httpx.Response:
        leader_id = url.split("//")[1].split("/")[0].split(":")[0]
        details = _peer_endorsement(nodes[leader_id], json, leader_id, genesis)
        assert details is not None
        return httpx.Response(200, json=details)

    monkeypatch.setattr(pof_client.httpx, "post", fake_post)

    genesis = _genesis()
    block = _block(1, genesis)
    finalized = finalize_with_quorum(node_b, block, "orders")

    assert node_a.validate_block(finalized, genesis) is True


def _internal_app(node: ProofOfFederation, genesis: Block) -> FastAPI:
    app = FastAPI()
    app.include_router(internal_router)
    fake_manager = SimpleNamespace(
        main_chain=SimpleNamespace(name="MainChain", consensus=node, chain=[genesis]),
        get_sub_chain=lambda name: None,
    )
    app.dependency_overrides[get_hierarchy_manager] = lambda: fake_manager
    return app


def test_internal_endorse_endpoint_requires_token_and_signs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _keys()
    node_a = _node("leader-a", keys)
    node_b = _node("leader-b", keys)
    genesis = _genesis()
    unsigned = _block(1, genesis)
    finalized = node_b.finalize_block(unsigned, "leader-b")
    app = _internal_app(node_b, genesis)
    client = TestClient(app)
    headers = {"X-PoF-Token": "secret-token"}
    body = {"chain_name": "MainChain", "block": finalized.to_dict()}

    monkeypatch.setattr(get_settings(), "POF_TRANSPORT_TOKEN", "")
    assert client.post("/internal/pof/endorse", json=body).status_code == 503

    monkeypatch.setattr(get_settings(), "POF_TRANSPORT_TOKEN", "secret-token")
    assert client.post("/internal/pof/endorse", json=body).status_code == 401

    response = client.post("/internal/pof/endorse", json=body, headers=headers)
    assert response.status_code == 200, response.text
    details = response.json()
    assert details["leader_id"] == "leader-b"
    assert verify_signature(
        keys["leader-b"].public_key,
        unsigned.hash.encode("utf-8"),
        details["signature"],
    )

    tampered = json.loads(json.dumps(finalized.to_dict()))
    tampered["events"][0]["details"] = json.dumps({"quantity": 999})
    bad = client.post(
        "/internal/pof/endorse",
        json={"chain_name": "MainChain", "block": tampered},
        headers=headers,
    )
    assert bad.status_code == 409

    malformed = client.post(
        "/internal/pof/endorse",
        json={"chain_name": "MainChain", "block": {"index": "one"}},
        headers=headers,
    )
    assert malformed.status_code == 422

    wrong_previous = Block(
        index=1,
        timestamp=genesis.timestamp + 10.0,
        previous_hash="ff" * 32,
        events=unsigned.to_event_list(),
    )
    refused = client.post(
        "/internal/pof/endorse",
        json={
            "chain_name": "MainChain",
            "block": node_b.finalize_block(wrong_previous, "leader-b").to_dict(),
        },
        headers=headers,
    )
    assert refused.status_code == 409

    not_leader = client.post(
        "/internal/pof/endorse",
        json={
            "chain_name": "MainChain",
            "block": node_a.finalize_block(unsigned, "leader-a").to_dict(),
        },
        headers=headers,
    )
    assert not_leader.status_code == 409


def test_collect_endorsements_skips_failing_peers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _keys()
    node_b = _node("leader-b", keys)

    def failing_post(url: str, **_kwargs: object) -> httpx.Response:
        raise httpx.ConnectError("down", request=httpx.Request("POST", url))

    monkeypatch.setattr(pof_client.httpx, "post", failing_post)

    genesis = _genesis()
    finalized = node_b.finalize_block(_block(1, genesis), "leader-b")
    assembled = collect_endorsements(
        node_b,
        finalized,
        "orders",
        cast(Mapping[str, str], {"leader-a": "http://leader-a:2661"}),
        token="secret-token",
    )

    # Only the proposer's own endorsement is present: below the 3-of-4 quorum.
    assert node_b.validate_block(assembled, genesis) is False
