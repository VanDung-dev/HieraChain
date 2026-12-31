"""Remote main-chain anchoring: device sub-chains anchoring to a central main chain."""

import asyncio
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hierachain.api import internal
from hierachain.api.internal import anchor_router
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.config.settings import settings
from hierachain.core.block import Block
from hierachain.core.block_verifier import sign_block
from hierachain.core.cryptographic import KeyPair
from hierachain.hierarchical.hierarchy_manager import HierarchyManager
from hierachain.hierarchical.main_chain import MainChain
from hierachain.network.remote_anchor import (
    RemoteMainChainClient,
    anchor_signature_message,
    build_anchor_envelope,
    load_anchor_receipt,
    verify_anchor_signature,
)


def _pem(public_key_hex: str) -> bytes:
    return Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex)).public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )


def _signed_block(
    device_id: str,
    keypair: KeyPair,
    *,
    index: int = 1,
    previous_hash: str = "0" * 64,
    marker: str = "created",
) -> Block:
    timestamp = 1000.0 + index * 10.0
    block = Block(
        index=index,
        previous_hash=previous_hash,
        timestamp=timestamp,
        events=[{
            "event": "created",
            "entity_id": "asset-1",
            "timestamp": timestamp,
            "details": {"marker": marker},
        }],
    )
    sign_block(block, device_id, keypair)
    return block


def _envelope(
    device_id: str,
    keypair: KeyPair,
    block: Block,
    *,
    sub_chain: str = "orders",
    domain_type: str = "generic",
) -> dict[str, object]:
    return build_anchor_envelope(
        device_id=device_id,
        sub_chain=sub_chain,
        domain_type=domain_type,
        block=block,
        metadata={
            "domain_type": domain_type,
            "latest_block_index": block.index,
            "latest_merkle_root": block.merkle_root,
        },
        signing_keypair=keypair,
    )


@contextmanager
def _central_manager(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[HierarchyManager, dict[str, KeyPair]]]:
    central_dir = tmp_path / "central"
    central_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(central_dir)
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "sqlite")
    monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite:///{central_dir / 'data' / 'hierarchy.db'}")
    monkeypatch.setattr(settings, "CROSS_LEVEL_SYNC_ENABLED", False)
    keys: dict[str, KeyPair] = {
        "device-a": KeyPair.generate(),
        "device-b": KeyPair.generate(),
    }
    manager = HierarchyManager()
    try:
        for device_id, keypair in keys.items():
            manager.main_chain.trusted_public_keys[device_id] = _pem(keypair.public_key)
        yield manager, keys
    finally:
        manager.close()


def _app(manager: HierarchyManager) -> FastAPI:
    app = FastAPI()
    app.include_router(anchor_router)
    app.dependency_overrides[get_hierarchy_manager] = lambda: manager
    return app


def _body(response: httpx.Response) -> dict[str, object]:
    payload: object = response.json()
    assert isinstance(payload, dict)
    return {str(key): value for key, value in payload.items()}


def test_envelope_signature_roundtrip_and_tamper_detection() -> None:
    keypair = KeyPair.generate()
    block = _signed_block("device-a", keypair)
    envelope = _envelope("device-a", keypair, block)

    assert verify_anchor_signature(envelope, _pem(keypair.public_key)) is True

    tampered_hash = dict(envelope)
    tampered_hash["proof_hash"] = "f" * 64
    assert verify_anchor_signature(tampered_hash, _pem(keypair.public_key)) is False

    tampered_domain = dict(envelope)
    tampered_domain["domain_type"] = "other"
    assert verify_anchor_signature(tampered_domain, _pem(keypair.public_key)) is False


def test_remote_anchor_registers_device_and_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _central_manager(tmp_path, monkeypatch) as (manager, keys):
        client = TestClient(_app(manager))
        keypair_a = keys["device-a"]
        block_one = _signed_block("device-a", keypair_a, index=1)
        envelope = _envelope("device-a", keypair_a, block_one)

        response = client.post("/internal/mainchain/anchors", json=envelope)
        assert response.status_code == 200
        body = _body(response)
        assert body["status"] == "anchored"
        assert body["block_index"] == 1
        assert body["proof_hash"] == block_one.hash
        assert body["device_id"] == "device-a"
        proof_id = body["proof_id"]
        assert isinstance(proof_id, str) and proof_id.startswith("PROOF-")

        assert "orders" in manager.main_chain.registered_sub_chains
        registration = manager.main_chain.sub_chain_metadata["orders"]
        assert registration.get("device_id") == "device-a"

        repeated = client.post("/internal/mainchain/anchors", json=envelope)
        assert repeated.status_code == 200
        repeated_body = _body(repeated)
        assert repeated_body["status"] == "already_anchored"
        assert repeated_body["proof_id"] == proof_id

        latest_response = client.get("/internal/mainchain/anchors/orders/latest")
        assert latest_response.status_code == 200
        latest_body = _body(latest_response)
        assert latest_body["block_index"] == 1
        assert latest_body["proof_hash"] == block_one.hash

        missing = client.get("/internal/mainchain/anchors/unknown-chain/latest")
        assert missing.status_code == 404


def test_remote_anchor_rejects_fork_stale_and_wrong_device(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _central_manager(tmp_path, monkeypatch) as (manager, keys):
        client = TestClient(_app(manager))
        keypair_a = keys["device-a"]
        keypair_b = keys["device-b"]
        block_one = _signed_block("device-a", keypair_a, index=1)
        assert client.post(
            "/internal/mainchain/anchors", json=_envelope("device-a", keypair_a, block_one),
        ).status_code == 200

        fork = _signed_block("device-a", keypair_a, index=1, marker="forged")
        fork_response = client.post(
            "/internal/mainchain/anchors", json=_envelope("device-a", keypair_a, fork),
        )
        assert fork_response.status_code == 409

        block_two = _signed_block(
            "device-a", keypair_a, index=2, previous_hash=block_one.hash, marker="second",
        )
        assert client.post(
            "/internal/mainchain/anchors", json=_envelope("device-a", keypair_a, block_two),
        ).status_code == 200

        block_three = _signed_block(
            "device-a", keypair_a, index=3, previous_hash=block_two.hash, marker="third",
        )
        assert client.post(
            "/internal/mainchain/anchors", json=_envelope("device-a", keypair_a, block_three),
        ).status_code == 200

        stale_two = _signed_block(
            "device-a", keypair_a, index=2, previous_hash=block_one.hash, marker="stale",
        )
        stale_response = client.post(
            "/internal/mainchain/anchors", json=_envelope("device-a", keypair_a, stale_two),
        )
        assert stale_response.status_code == 409

        block_four_b = _signed_block(
            "device-b", keypair_b, index=4, previous_hash=block_three.hash, marker="intruder",
        )
        wrong_device = client.post(
            "/internal/mainchain/anchors", json=_envelope("device-b", keypair_b, block_four_b),
        )
        assert wrong_device.status_code == 409


def test_remote_anchor_runs_off_the_event_loop_and_checks_under_the_chain_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _central_manager(tmp_path, monkeypatch) as (manager, keys):
        on_event_loop: list[bool] = []
        lock_available: list[bool] = []
        latest_anchor_index = internal._latest_anchor_index

        def try_lock() -> None:
            acquired = manager.main_chain.lock.acquire(blocking=False)
            lock_available.append(acquired)
            if acquired:
                manager.main_chain.lock.release()

        def observed(main_chain: MainChain, sub_chain_name: str) -> int | None:
            try:
                asyncio.get_running_loop()
                on_event_loop.append(True)
            except RuntimeError:
                on_event_loop.append(False)
            contender = threading.Thread(target=try_lock)
            contender.start()
            contender.join(timeout=10)
            return latest_anchor_index(main_chain, sub_chain_name)

        monkeypatch.setattr(internal, "_latest_anchor_index", observed)
        client = TestClient(_app(manager))
        block = _signed_block("device-a", keys["device-a"])
        response = client.post(
            "/internal/mainchain/anchors", json=_envelope("device-a", keys["device-a"], block),
        )
        assert response.status_code == 200
        assert on_event_loop == [False]
        assert lock_available == [False]

        assert client.get("/internal/mainchain/anchors/orders/latest").status_code == 200
        assert on_event_loop == [False, False]


def test_remote_anchor_rejects_bad_signature_unknown_device_and_tampered_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _central_manager(tmp_path, monkeypatch) as (manager, keys):
        client = TestClient(_app(manager))
        keypair_a = keys["device-a"]
        keypair_b = keys["device-b"]
        block_one = _signed_block("device-a", keypair_a, index=1)

        unknown_keypair = KeyPair.generate()
        unknown_block = _signed_block("device-x", unknown_keypair, index=1)
        unknown_response = client.post(
            "/internal/mainchain/anchors",
            json=_envelope("device-x", unknown_keypair, unknown_block),
        )
        assert unknown_response.status_code == 403

        wrong_signer = build_anchor_envelope(
            device_id="device-a",
            sub_chain="orders",
            domain_type="generic",
            block=block_one,
            metadata={"latest_block_index": block_one.index},
            signing_keypair=keypair_b,
        )
        wrong_signer_response = client.post("/internal/mainchain/anchors", json=wrong_signer)
        assert wrong_signer_response.status_code == 401

        envelope = _envelope("device-a", keypair_a, block_one)
        header = envelope["block"]
        assert isinstance(header, dict)
        for field, forged in (("merkle_root", "f" * 64), ("timestamp", 1.0), ("signature", "00" * 64)):
            unsigned = {
                **{key: value for key, value in envelope.items() if key != "signature"},
                "block": {**header, field: forged},
            }
            tampered = {**unsigned, "signature": keypair_a.sign(anchor_signature_message(unsigned))}
            assert client.post("/internal/mainchain/anchors", json=tampered).status_code == 409
        assert client.get("/internal/mainchain/anchors/orders/latest").status_code == 404


def test_remote_anchor_rejects_block_rehashed_without_the_creator_signature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _central_manager(tmp_path, monkeypatch) as (manager, keys):
        client = TestClient(_app(manager))
        signer = keys["device-a"]
        block = _signed_block("device-a", signer)
        block.refresh_header(timestamp=1.0)
        response = client.post("/internal/mainchain/anchors", json=_envelope("device-a", signer, block))
        assert response.status_code == 409


def test_remote_anchor_accepts_envelopes_from_nodes_that_still_send_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _central_manager(tmp_path, monkeypatch) as (manager, keys):
        client = TestClient(_app(manager))
        signer = keys["device-a"]
        block = _signed_block("device-a", signer)
        unsigned: dict[str, object] = {
            key: value for key, value in _envelope("device-a", signer, block).items() if key != "signature"
        }
        unsigned["block"] = block.to_dict()
        legacy = {**unsigned, "signature": signer.sign(anchor_signature_message(unsigned))}
        assert client.post("/internal/mainchain/anchors", json=legacy).status_code == 200


@pytest.mark.parametrize(("proof_hex", "expected"), [(None, 200), ("00", 422)])
def test_remote_anchor_accepts_older_envelopes_only_without_a_zero_knowledge_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, proof_hex: str | None, expected: int,
) -> None:
    with _central_manager(tmp_path, monkeypatch) as (manager, keys):
        signer = keys["device-a"]
        envelope = _envelope("device-a", signer, _signed_block("device-a", signer))
        unsigned = {**{key: value for key, value in envelope.items() if key != "signature"}, "zk_proof_hex": proof_hex}
        older = {**unsigned, "signature": signer.sign(anchor_signature_message(unsigned))}
        assert TestClient(_app(manager)).post("/internal/mainchain/anchors", json=older).status_code == expected


@contextmanager
def _running_anchor_server(manager: HierarchyManager) -> Iterator[str]:
    config = uvicorn.Config(_app(manager), host="127.0.0.1", port=0, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(200):
            if server.started:
                break
            thread.join(timeout=0.05)
        sockets = server.servers[0].sockets if server.servers else []
        assert sockets, "uvicorn server did not bind a socket"
        yield f"http://127.0.0.1:{sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def test_remote_anchor_over_real_socket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _central_manager(tmp_path, monkeypatch) as (manager, keys):
        keypair_a = keys["device-a"]
        block_one = _signed_block("device-a", keypair_a, index=1)
        with _running_anchor_server(manager) as url:
            socket_client = RemoteMainChainClient(url)
            receipt = socket_client.submit_anchor(_envelope("device-a", keypair_a, block_one))
            assert receipt["status"] == "anchored"
            assert receipt["proof_hash"] == block_one.hash
            assert receipt["block_index"] == 1
            latest = socket_client.fetch_latest("orders")
            assert latest is not None
            assert latest["proof_id"] == receipt["proof_id"]


def test_device_subchain_anchors_to_remote_and_caches_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    device_dir = tmp_path / "device"
    device_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(device_dir)
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "sqlite")
    monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite:///{device_dir / 'data' / 'hierarchy.db'}")
    monkeypatch.setattr(settings, "CROSS_LEVEL_SYNC_ENABLED", False)

    manager = HierarchyManager()
    try:
        assert manager.create_sub_chain("orders", "generic")
        chain = manager.get_sub_chain("orders")
        assert chain is not None
        assert chain.register_entity("asset-1", {"name": "Thiet bi"})
        assert chain.flush_pending_and_finalize(timeout=10.0) is not None
        tip = chain.get_latest_block()
        assert isinstance(tip.creator_id, str) and tip.creator_id

        calls: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            payload: dict[str, object] = {
                "main_chain_name": "central-main",
                "sub_chain": "orders",
                "device_id": tip.creator_id,
                "block_index": tip.index,
                "proof_id": "PROOF-1",
                "proof_hash": tip.hash,
                "status": "anchored",
            }
            return httpx.Response(200, json=payload)

        client = RemoteMainChainClient(
            "http://central.invalid", transport=httpx.MockTransport(handler),
        )
        assert chain.submit_proof_to_remote_mainchain(client) is True
        assert len(calls) == 1
        assert tip.hash.encode() in calls[0].content
        assert b"asset-1" not in calls[0].content
        assert b"Thiet bi" not in calls[0].content

        saved = load_anchor_receipt("orders")
        assert saved is not None
        assert saved["proof_hash"] == tip.hash
        assert saved["block_index"] == tip.index
        assert saved["status"] == "anchored"
        assert chain.last_proof_block_index == tip.index

        assert chain.submit_proof_to_remote_mainchain(client) is True
        assert len(calls) == 1
    finally:
        manager.close()
