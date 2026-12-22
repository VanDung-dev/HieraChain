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
from hierachain.consensus import proof_of_federation as _proof_of_federation_module
from hierachain.consensus.pof_client import collect_endorsements, finalize_with_quorum
from hierachain.consensus.proof_of_federation import (
    ProofOfFederation,
    _strip_endorsements,
    build_configured_pof,
    validators_from_env,
)
from hierachain.core.block import Block
from hierachain.core.cryptographic import KeyPair, verify_signature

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


def _signed_message(block_hash: str, round_index: int) -> bytes:
    message_fn = getattr(_proof_of_federation_module, "endorsement_message", None)
    if callable(message_fn):
        return cast(bytes, message_fn(block_hash, round_index))
    return block_hash.encode("utf-8")


def _endorsement_leader_order(block: Block) -> list[str]:
    leaders: list[str] = []
    for event in block.to_event_list():
        if event.get("event") != "consensus_finalization":
            continue
        details = event.get("details")
        if isinstance(details, dict):
            leaders.append(str(details.get("leader_id")))
    return leaders


def test_validators_from_env_parses_and_rejects_malformed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "HRC_POF_VALIDATORS",
        json.dumps({"leader-a": {"public_key": "aa" * 32, "base_url": "http://a:2661"}}),
    )
    assert validators_from_env() == {
        "leader-a": {
            "public_key": "aa" * 32,
            "base_url": "http://a:2661",
            "transport_token": "",
        }
    }

    monkeypatch.setenv(
        "HRC_POF_VALIDATORS",
        json.dumps(
            {
                "leader-a": {
                    "public_key": "aa" * 32,
                    "base_url": "https://a:2661",
                    "transport_token": "peer-token-a",
                }
            }
        ),
    )
    assert validators_from_env() == {
        "leader-a": {
            "public_key": "aa" * 32,
            "base_url": "https://a:2661",
            "transport_token": "peer-token-a",
        }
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
        _signed_message(block_hash, 7),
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
        url: str, json: dict[str, object], headers: dict[str, str], timeout: float,
        verify: object = True,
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
    urls = {"leader-a": "https://leader-a:2661", "leader-c": "https://leader-c:2661"}
    assembled = collect_endorsements(
        node_b, finalized, "orders", urls, token="secret-token"
    )

    assert node_a.validate_block(assembled, genesis) is True
    assert sorted(call[0] for call in calls) == [
        "https://leader-a:2661/internal/pof/endorse",
        "https://leader-c:2661/internal/pof/endorse",
    ]
    assert all(call[2]["X-PoF-Token"] == "secret-token" for call in calls)
    assert all(call[1]["chain_name"] == "orders" for call in calls)
    assert _endorsement_leader_order(assembled)[0] == "leader-b"
    assert set(_endorsement_leader_order(assembled)) == {
        "leader-a", "leader-b", "leader-c"
    }


def test_finalize_with_quorum_uses_env_validators(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _keys()
    node_a = _node("leader-a", keys)
    node_b = _node("leader-b", keys)
    node_c = _node("leader-c", keys)
    monkeypatch.setattr(get_settings(), "POF_TRANSPORT_TOKEN", "global-token")
    monkeypatch.setenv(
        "HRC_POF_VALIDATORS",
        json.dumps(
            {
                vid: {
                    "public_key": kp.public_key,
                    "base_url": f"https://{vid}:2661" if vid != "leader-b" else "",
                    "transport_token": "" if vid == "leader-d" else f"peer-token-{vid}",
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
    seen_tokens: dict[str, str] = {}

    def fake_post(
        url: str, json: dict[str, object], headers: dict[str, str], timeout: float,
        verify: object = True,
    ) -> httpx.Response:
        leader_id = url.split("//")[1].split("/")[0].split(":")[0]
        seen_tokens[leader_id] = headers["X-PoF-Token"]
        details = _peer_endorsement(nodes[leader_id], json, leader_id, genesis)
        assert details is not None
        return httpx.Response(200, json=details)

    monkeypatch.setattr(pof_client.httpx, "post", fake_post)

    genesis = _genesis()
    block = _block(1, genesis)
    finalized = finalize_with_quorum(node_b, block, "orders")

    assert node_a.validate_block(finalized, genesis) is True
    assert seen_tokens == {
        "leader-a": "peer-token-leader-a",
        "leader-c": "peer-token-leader-c",
        "leader-d": "global-token",
    }
    assert _endorsement_leader_order(finalized)[0] == "leader-b"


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

    monkeypatch.delenv("HRC_POF_VALIDATORS", raising=False)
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
        _signed_message(unsigned.hash, unsigned.index),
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
            "block": _node("leader-b", keys).finalize_block(
                wrong_previous, "leader-b"
            ).to_dict(),
        },
        headers=headers,
    )
    assert refused.status_code == 409

    not_leader = client.post(
        "/internal/pof/endorse",
        json={
            "chain_name": "MainChain",
            "block": node_a.add_endorsement(unsigned, "leader-a").to_dict(),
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
        cast(Mapping[str, str], {"leader-a": "https://leader-a:2661"}),
        token="secret-token",
    )

    # Only the proposer's own endorsement is present: below the 3-of-4 quorum.
    assert node_b.validate_block(assembled, genesis) is False


def test_collect_endorsements_drops_bad_signature_peer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _keys()
    node_a = _node("leader-a", keys)
    node_b = _node("leader-b", keys)
    nodes = {
        "leader-a": node_a,
        "leader-c": _node("leader-c", keys),
        "leader-d": _node("leader-d", keys),
    }

    def fake_post(
        url: str, json: dict[str, object], headers: dict[str, str], timeout: float,
        verify: object = True,
    ) -> httpx.Response:
        leader_id = url.split("//")[1].split("/")[0].split(":")[0]
        details = _peer_endorsement(nodes[leader_id], json, leader_id, genesis)
        assert details is not None
        if leader_id == "leader-c":
            signature = cast(str, details["signature"])
            forged = ("0" if signature[0] != "0" else "1") + signature[1:]
            details = {**details, "signature": forged}
        return httpx.Response(200, json=details)

    monkeypatch.setattr(pof_client.httpx, "post", fake_post)

    genesis = _genesis()
    finalized = node_b.finalize_block(_block(1, genesis), "leader-b")
    urls = {
        "leader-a": "https://leader-a:2661",
        "leader-c": "https://leader-c:2661",
        "leader-d": "https://leader-d:2661",
    }
    assembled = collect_endorsements(
        node_b, finalized, "orders", urls, token="secret-token"
    )

    assert node_a.validate_block(assembled, genesis) is True
    assert _endorsement_leader_order(assembled)[0] == "leader-b"
    assert set(_endorsement_leader_order(assembled)) == {
        "leader-a", "leader-b", "leader-d"
    }


def test_collect_endorsements_drops_wrong_leader_peer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _keys()
    node_a = _node("leader-a", keys)
    node_b = _node("leader-b", keys)
    nodes = {
        "leader-a": node_a,
        "leader-c": _node("leader-c", keys),
        "leader-d": _node("leader-d", keys),
    }

    def fake_post(
        url: str, json: dict[str, object], headers: dict[str, str], timeout: float,
        verify: object = True,
    ) -> httpx.Response:
        leader_id = url.split("//")[1].split("/")[0].split(":")[0]
        details = _peer_endorsement(nodes[leader_id], json, leader_id, genesis)
        assert details is not None
        if leader_id == "leader-d":
            details = {**details, "leader_id": "leader-c"}
        return httpx.Response(200, json=details)

    monkeypatch.setattr(pof_client.httpx, "post", fake_post)

    genesis = _genesis()
    finalized = node_b.finalize_block(_block(1, genesis), "leader-b")
    urls = {
        "leader-a": "https://leader-a:2661",
        "leader-c": "https://leader-c:2661",
        "leader-d": "https://leader-d:2661",
    }
    assembled = collect_endorsements(
        node_b, finalized, "orders", urls, token="secret-token"
    )

    assert node_a.validate_block(assembled, genesis) is True
    assert _endorsement_leader_order(assembled)[0] == "leader-b"
    assert set(_endorsement_leader_order(assembled)) == {
        "leader-a", "leader-b", "leader-c"
    }


def test_collect_endorsements_uses_per_leader_token_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _keys()
    node_a = _node("leader-a", keys)
    node_b = _node("leader-b", keys)
    nodes = {"leader-a": node_a, "leader-c": _node("leader-c", keys)}
    seen_tokens: dict[str, str] = {}

    def fake_post(
        url: str, json: dict[str, object], headers: dict[str, str], timeout: float,
        verify: object = True,
    ) -> httpx.Response:
        leader_id = url.split("//")[1].split("/")[0].split(":")[0]
        seen_tokens[leader_id] = headers["X-PoF-Token"]
        details = _peer_endorsement(nodes[leader_id], json, leader_id, genesis)
        assert details is not None
        return httpx.Response(200, json=details)

    monkeypatch.setattr(pof_client.httpx, "post", fake_post)

    genesis = _genesis()
    finalized = node_b.finalize_block(_block(1, genesis), "leader-b")
    urls = {"leader-a": "https://leader-a:2661", "leader-c": "https://leader-c:2661"}
    assembled = collect_endorsements(
        node_b, finalized, "orders", urls, token={"leader-a": "token-a"}
    )

    assert node_a.validate_block(assembled, genesis) is True
    assert seen_tokens == {"leader-a": "token-a", "leader-c": ""}


def test_collect_endorsements_skips_http_non_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _keys()
    node_a = _node("leader-a", keys)
    node_b = _node("leader-b", keys)
    nodes = {
        "leader-a": node_a,
        "leader-c": _node("leader-c", keys),
        "leader-d": _node("leader-d", keys),
    }
    calls: list[str] = []

    def fake_post(
        url: str, json: dict[str, object], headers: dict[str, str], timeout: float,
        verify: object = True,
    ) -> httpx.Response:
        calls.append(url)
        leader_id = url.split("//")[1].split("/")[0].split(":")[0]
        details = _peer_endorsement(nodes[leader_id], json, leader_id, genesis)
        assert details is not None
        return httpx.Response(200, json=details)

    monkeypatch.setattr(pof_client.httpx, "post", fake_post)

    genesis = _genesis()
    finalized = node_b.finalize_block(_block(1, genesis), "leader-b")
    urls = {
        "leader-a": "http://leader-a:2661",
        "leader-c": "https://leader-c:2661",
        "leader-d": "https://leader-d:2661",
    }
    assembled = collect_endorsements(
        node_b, finalized, "orders", urls, token="secret-token"
    )

    assert "http://leader-a:2661/internal/pof/endorse" not in calls
    assert node_a.validate_block(assembled, genesis) is True
    assert set(_endorsement_leader_order(assembled)) == {
        "leader-b", "leader-c", "leader-d"
    }


def test_finalize_with_quorum_reraises_only_for_rotation_leader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _keys()
    node_a = _node("leader-a", keys)
    node_b = _node("leader-b", keys)
    monkeypatch.setenv("HRC_POF_VALIDATORS", "")
    monkeypatch.setattr(get_settings(), "POF_TRANSPORT_TOKEN", "global-token")

    def raising_finalize(
        self: ProofOfFederation, block: Block, authority_id: str | None = None
    ) -> Block:
        raise RuntimeError("finalize refused")

    monkeypatch.setattr(ProofOfFederation, "finalize_block", raising_finalize)
    collected: list[Block] = []

    def fake_collect(
        consensus: ProofOfFederation,
        block: Block,
        chain_name: str,
        peer_urls: Mapping[str, str],
        token: object,
        timeout: float = 2.0,
        previous_block: Block | None = None,
    ) -> Block:
        collected.append(block)
        return block

    monkeypatch.setattr(pof_client, "collect_endorsements", fake_collect)

    genesis = _genesis()
    block = _block(1, genesis)
    with pytest.raises(RuntimeError, match="finalize refused"):
        finalize_with_quorum(node_b, block, "orders")
    assert collected == []

    assert finalize_with_quorum(node_a, block, "orders") is block
    assert collected == [block]


def test_internal_endorse_endpoint_accepts_per_peer_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _keys()
    node_b = _node("leader-b", keys)
    genesis = _genesis()
    unsigned = _block(1, genesis)
    finalized = node_b.finalize_block(unsigned, "leader-b")
    client = TestClient(_internal_app(node_b, genesis))
    body = {"chain_name": "MainChain", "block": finalized.to_dict()}

    monkeypatch.setattr(get_settings(), "POF_TRANSPORT_TOKEN", "")
    monkeypatch.delenv("HRC_POF_VALIDATORS", raising=False)
    assert client.post("/internal/pof/endorse", json=body).status_code == 503

    monkeypatch.setenv(
        "HRC_POF_VALIDATORS",
        json.dumps(
            {
                "leader-b": {
                    "public_key": keys["leader-b"].public_key,
                    "base_url": "https://leader-b:2661",
                    "transport_token": "peer-token-b",
                }
            }
        ),
    )
    assert client.post("/internal/pof/endorse", json=body).status_code == 401
    assert client.post(
        "/internal/pof/endorse", json=body, headers={"X-PoF-Token": "wrong-token"}
    ).status_code == 401

    response = client.post(
        "/internal/pof/endorse", json=body, headers={"X-PoF-Token": "peer-token-b"}
    )
    assert response.status_code == 200, response.text
    details = response.json()
    assert details["leader_id"] == "leader-b"
    assert verify_signature(
        keys["leader-b"].public_key,
        _signed_message(unsigned.hash, unsigned.index),
        details["signature"],
    )


def _pem_public_key(public_key_hex: str) -> bytes:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    return Ed25519PublicKey.from_public_bytes(
        bytes.fromhex(public_key_hex)
    ).public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )


class _StubChain:
    def __init__(
        self,
        consensus: ProofOfFederation,
        genesis: Block,
        trusted_public_keys: dict[str, bytes] | None = None,
    ) -> None:
        import threading

        self.name = "MainChain"
        self.consensus = consensus
        self.chain: list[Block] = [genesis]
        self.trusted_public_keys = trusted_public_keys or {}
        self.lock = threading.RLock()

    def _rebuild_event_indexes(self) -> None:
        return None

    def add_block(self, block: Block) -> bool:
        previous = self.chain[-1]
        if not self.consensus.validate_block(block, previous):
            return False
        self.chain.append(block)
        return True


def _stub_internal_app(chain: _StubChain) -> FastAPI:
    app = FastAPI()
    app.include_router(internal_router)
    fake_manager = SimpleNamespace(
        main_chain=chain,
        get_sub_chain=lambda name: None,
    )
    app.dependency_overrides[get_hierarchy_manager] = lambda: fake_manager
    return app


def _signed_genesis(creator: str, keypair: KeyPair, timestamp: float = 1000.0) -> Block:
    from hierachain.core.block_verifier import sign_block

    genesis = Block(
        index=0,
        timestamp=timestamp,
        previous_hash="0" * 64,
        events=[{"event": "genesis", "entity_id": "genesis", "timestamp": timestamp}],
    )
    sign_block(genesis, creator, keypair)
    return genesis


def test_endorse_adopts_leader_genesis_when_local_chain_is_genesis_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _keys()
    node_b = _node("leader-b", keys)
    leader_genesis = _signed_genesis("leader-b", keys["leader-b"])
    unsigned = _block(1, leader_genesis)
    finalized = node_b.finalize_block(unsigned, "leader-b")
    voter_genesis = _genesis()
    voter_chain = _StubChain(
        _node("leader-a", keys),
        voter_genesis,
        trusted_public_keys={"leader-b": _pem_public_key(keys["leader-b"].public_key)},
    )
    monkeypatch.setattr(get_settings(), "POF_TRANSPORT_TOKEN", "secret-token")
    client = TestClient(_stub_internal_app(voter_chain))
    response = client.post(
        "/internal/pof/endorse",
        json={
            "chain_name": "MainChain",
            "block": finalized.to_dict(),
            "previous_block": leader_genesis.to_dict(),
        },
        headers={"X-PoF-Token": "secret-token"},
    )
    assert response.status_code == 200, response.text
    assert voter_chain.chain[0].hash == leader_genesis.hash

    forged_genesis = _signed_genesis("leader-b", keys["leader-b"], timestamp=2000.0)
    forged_block = _block(1, forged_genesis)
    forged_finalized = _node("leader-b", keys).finalize_block(forged_block, "leader-b")
    tampered_genesis = json.loads(json.dumps(forged_genesis.to_dict()))
    tampered_genesis["events"][0]["timestamp"] = 3000.0
    voter_chain.chain = [_genesis()]
    refused = client.post(
        "/internal/pof/endorse",
        json={
            "chain_name": "MainChain",
            "block": forged_finalized.to_dict(),
            "previous_block": tampered_genesis,
        },
        headers={"X-PoF-Token": "secret-token"},
    )
    assert refused.status_code == 409
    assert voter_chain.chain[0].hash != forged_genesis.hash


def test_append_endpoint_appends_quorum_block_and_is_idempotent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _keys()
    nodes = {leader_id: _node(leader_id, keys) for leader_id in LEADER_IDS}
    genesis = _genesis()
    unsigned = _block(1, genesis)
    leader_copy = nodes["leader-b"].finalize_block(unsigned, "leader-b")
    endorsed_a = nodes["leader-a"].add_endorsement(unsigned, "leader-a")
    endorsed_c = nodes["leader-c"].add_endorsement(unsigned, "leader-c")
    quorum_block = nodes["leader-b"].assemble_quorum_block(
        unsigned, leader_copy, endorsed_a, endorsed_c
    )
    chain = _StubChain(nodes["leader-a"], genesis)
    monkeypatch.setattr(get_settings(), "POF_TRANSPORT_TOKEN", "secret-token")
    client = TestClient(_stub_internal_app(chain))
    headers = {"X-PoF-Token": "secret-token"}
    body = {"chain_name": "MainChain", "block": quorum_block.to_dict()}

    first = client.post("/internal/pof/append", json=body, headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "appended"
    assert first.json()["tip_index"] == 1
    assert chain.chain[-1].hash == quorum_block.hash

    second = client.post("/internal/pof/append", json=body, headers=headers)
    assert second.status_code == 200
    assert second.json()["status"] == "exists"
    assert len(chain.chain) == 2

    conflicting = _block(1, genesis)
    conflict_body = {
        "chain_name": "MainChain",
        "block": _node("leader-b", keys).finalize_block(
            conflicting, "leader-b"
        ).to_dict(),
    }
    conflict = client.post("/internal/pof/append", json=conflict_body, headers=headers)
    assert conflict.status_code == 409
    assert conflict.json()["tip_index"] == 1


def test_push_finalized_block_catches_peer_up_and_uses_configured_ca(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hierachain.consensus.pof_client import push_finalized_block

    keys = _keys()
    node_b = _node("leader-b", keys)
    genesis = _genesis()
    block1 = _block(1, genesis)
    block2 = Block(
        index=2,
        timestamp=block1.timestamp + 10.0,
        previous_hash=block1.hash,
        events=block1.to_event_list(),
    )
    calls: list[int] = []
    verify_values: list[object] = []
    peer_tip = 0

    def fake_post(
        url: str, json: dict[str, object], headers: dict[str, str],
        timeout: float, verify: object,
    ) -> httpx.Response:
        nonlocal peer_tip
        verify_values.append(verify)
        index = cast(int, cast(dict[str, object], json["block"])["index"])
        calls.append(index)
        if index == peer_tip + 1:
            peer_tip = index
            return httpx.Response(200, json={"status": "appended", "tip_index": peer_tip})
        return httpx.Response(
            409, json={"detail": "does not extend tip", "tip_index": peer_tip}
        )

    monkeypatch.setenv("HRC_POF_TLS_CA_FILE", "/tmp/test-ca.pem")
    monkeypatch.setattr(pof_client.httpx, "post", fake_post)
    push_finalized_block(
        node_b,
        [genesis, block1, block2],
        block2,
        "MainChain",
        cast(Mapping[str, str], {"leader-a": "https://leader-a:2661"}),
        token="secret-token",
    )
    assert calls == [2, 1, 2]
    assert verify_values and all(value == "/tmp/test-ca.pem" for value in verify_values)


def test_collect_endorsements_drops_wrong_consensus_type_peer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _keys()
    node_a = _node("leader-a", keys)
    node_b = _node("leader-b", keys)
    nodes = {
        "leader-a": node_a,
        "leader-c": _node("leader-c", keys),
        "leader-d": _node("leader-d", keys),
    }

    def fake_post(
        url: str, json: dict[str, object], headers: dict[str, str], timeout: float,
        verify: object = True,
    ) -> httpx.Response:
        leader_id = url.split("//")[1].split("/")[0].split(":")[0]
        details = _peer_endorsement(nodes[leader_id], json, leader_id, genesis)
        assert details is not None
        if leader_id == "leader-c":
            details = {**details, "consensus_type": "proof_of_authority"}
        return httpx.Response(200, json=details)

    monkeypatch.setattr(pof_client.httpx, "post", fake_post)

    genesis = _genesis()
    finalized = node_b.finalize_block(_block(1, genesis), "leader-b")
    urls = {
        "leader-a": "https://leader-a:2661",
        "leader-c": "https://leader-c:2661",
        "leader-d": "https://leader-d:2661",
    }
    assembled = collect_endorsements(
        node_b, finalized, "orders", urls, token="secret-token"
    )

    assert node_a.validate_block(assembled, genesis) is True
    assert set(_endorsement_leader_order(assembled)) == {
        "leader-a", "leader-b", "leader-d"
    }


def test_internal_endorse_endpoint_binds_per_peer_token_to_leader_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _keys()
    node_b = _node("leader-b", keys)
    genesis = _genesis()
    unsigned = _block(1, genesis)
    finalized = node_b.finalize_block(unsigned, "leader-b")
    client = TestClient(_internal_app(node_b, genesis))
    body = {"chain_name": "MainChain", "block": finalized.to_dict()}

    monkeypatch.setattr(get_settings(), "POF_TRANSPORT_TOKEN", "")
    monkeypatch.setenv(
        "HRC_POF_VALIDATORS",
        json.dumps(
            {
                "leader-a": {
                    "public_key": keys["leader-a"].public_key,
                    "base_url": "https://leader-a:2661",
                    "transport_token": "peer-token-a",
                },
                "leader-b": {
                    "public_key": keys["leader-b"].public_key,
                    "base_url": "https://leader-b:2661",
                    "transport_token": "peer-token-b",
                },
                "leader-c": {
                    "public_key": keys["leader-c"].public_key,
                    "base_url": "https://leader-c:2661",
                    "transport_token": "peer-token-c",
                },
            }
        ),
    )
    assert client.post(
        "/internal/pof/endorse", json=body, headers={"X-PoF-Token": "peer-token-a"}
    ).status_code == 401
    assert client.post(
        "/internal/pof/endorse", json=body, headers={"X-PoF-Token": "peer-token-c"}
    ).status_code == 401
    response = client.post(
        "/internal/pof/endorse", json=body, headers={"X-PoF-Token": "peer-token-b"}
    )
    assert response.status_code == 200, response.text


def test_main_chain_pof_finalization_releases_chain_lock_during_collection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    import time

    from hierachain.consensus.proof_of_federation import ProofOfFederation
    from hierachain.hierarchical.main_chain import base as main_chain_base
    from hierachain.hierarchical.main_chain.base import MainChain

    monkeypatch.setenv("HRC_ENV", "test")
    monkeypatch.delenv("HRC_POF_VALIDATORS", raising=False)
    main_chain = MainChain(name="LockReleasePoF", consensus_type="proof_of_authority")
    main_chain.consensus = ProofOfFederation("LockReleasePoF_consensus")
    started = threading.Event()
    release = threading.Event()

    def fake_finalize(consensus: object, block: object, chain_name: str, **kwargs: object) -> object:
        del consensus, chain_name, kwargs
        started.set()
        assert release.wait(timeout=5)
        return block

    def fake_push(*args: object, **kwargs: object) -> None:
        del args, kwargs

    monkeypatch.setattr(main_chain_base, "finalize_with_quorum", fake_finalize)
    monkeypatch.setattr(main_chain_base, "push_finalized_block_from_env", fake_push)
    monkeypatch.setattr(
        MainChain, "is_valid_new_block", lambda self, block, public_key=None: True
    )
    assert main_chain.add_event(
        {
            "entity_id": "LOT-LOCK",
            "event": "production_start",
            "timestamp": time.time(),
            "details": {"quantity": 1},
        }
    )

    result: list[object] = []
    worker = threading.Thread(
        target=lambda: result.append(main_chain.finalize_block()), daemon=True
    )
    worker.start()
    try:
        assert started.wait(timeout=5)
        acquired = main_chain.lock.acquire(timeout=1.0)
        if acquired:
            main_chain.lock.release()
        assert acquired is True
    finally:
        release.set()
        worker.join(timeout=5)
    assert worker.is_alive() is False
    assert result and result[0] is not None
    assert len(main_chain.chain) == 2


def test_collect_endorsements_ignores_forged_peer_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _keys()
    node_a = _node("leader-a", keys)
    node_b = _node("leader-b", keys)
    nodes = {
        "leader-a": node_a,
        "leader-c": _node("leader-c", keys),
        "leader-d": _node("leader-d", keys),
    }

    def fake_post(
        url: str, json: dict[str, object], headers: dict[str, str], timeout: float,
        verify: object = True,
    ) -> httpx.Response:
        leader_id = url.split("//")[1].split("/")[0].split(":")[0]
        details = _peer_endorsement(nodes[leader_id], json, leader_id, genesis)
        assert details is not None
        if leader_id == "leader-c":
            details = {
                **details,
                "block_hash": "ff" * 32,
                "round": 99,
                "signature": "00" * 64,
            }
        return httpx.Response(200, json=details)

    monkeypatch.setattr(pof_client.httpx, "post", fake_post)

    genesis = _genesis()
    finalized = node_b.finalize_block(_block(1, genesis), "leader-b")
    urls = {
        "leader-a": "https://leader-a:2661",
        "leader-c": "https://leader-c:2661",
        "leader-d": "https://leader-d:2661",
    }
    assembled = collect_endorsements(
        node_b, finalized, "orders", urls, token="secret-token"
    )

    assert node_a.validate_block(assembled, genesis) is True
    assert set(_endorsement_leader_order(assembled)) == {
        "leader-a", "leader-b", "leader-d"
    }


def test_internal_append_endpoint_binds_per_peer_token_to_leader_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _keys()
    nodes = {leader_id: _node(leader_id, keys) for leader_id in LEADER_IDS}
    genesis = _genesis()
    unsigned = _block(1, genesis)
    leader_copy = nodes["leader-b"].finalize_block(unsigned, "leader-b")
    endorsed_a = nodes["leader-a"].add_endorsement(unsigned, "leader-a")
    endorsed_c = nodes["leader-c"].add_endorsement(unsigned, "leader-c")
    quorum_block = nodes["leader-b"].assemble_quorum_block(
        unsigned, leader_copy, endorsed_a, endorsed_c
    )
    chain = _StubChain(nodes["leader-a"], genesis)
    client = TestClient(_stub_internal_app(chain))
    body = {"chain_name": "MainChain", "block": quorum_block.to_dict()}

    monkeypatch.setattr(get_settings(), "POF_TRANSPORT_TOKEN", "")
    monkeypatch.setenv(
        "HRC_POF_VALIDATORS",
        json.dumps(
            {
                "leader-a": {
                    "public_key": keys["leader-a"].public_key,
                    "base_url": "https://leader-a:2661",
                    "transport_token": "peer-token-a",
                },
                "leader-b": {
                    "public_key": keys["leader-b"].public_key,
                    "base_url": "https://leader-b:2661",
                    "transport_token": "peer-token-b",
                },
                "leader-c": {
                    "public_key": keys["leader-c"].public_key,
                    "base_url": "https://leader-c:2661",
                    "transport_token": "peer-token-c",
                },
            }
        ),
    )
    assert client.post(
        "/internal/pof/append", json=body, headers={"X-PoF-Token": "peer-token-c"}
    ).status_code == 401
    response = client.post(
        "/internal/pof/append", json=body, headers={"X-PoF-Token": "peer-token-a"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "appended"
