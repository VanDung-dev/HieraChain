import shutil
import sqlite3
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hierachain.api.admin.endpoints import router as admin_router
from hierachain.api.internal import anchor_router
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.config.settings import settings
from hierachain.core.block import Block
from hierachain.core.block_verifier import sign_block
from hierachain.hierarchical.hierarchy_manager import HierarchyManager, reconciliation
from hierachain.hierarchical.hierarchy_manager import base as manager_base
from hierachain.hierarchical.hierarchy_manager.reconciliation import SubChainReconciliation
from hierachain.hierarchical.sub_chain import SubChain
from hierachain.network.remote_anchor import (
    RemoteAnchorError,
    RemoteMainChainClient,
    anchor_receipt_path,
    load_anchor_receipt,
)
from hierachain.security.verify.api_key_verifier import _get_active_verifier


class WitnessTransport(httpx.BaseTransport):
    def __init__(self, manager: HierarchyManager) -> None:
        app = FastAPI()
        app.include_router(anchor_router)
        app.dependency_overrides[get_hierarchy_manager] = lambda: manager
        self._client: TestClient = TestClient(app)
        self.submissions: int = 0
        self.reachable: bool = True

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if not self.reachable:
            raise httpx.ConnectError("connection refused", request=request)
        self.submissions += request.method == "POST"
        response = self._client.request(request.method, request.url.path, content=request.read())
        return httpx.Response(response.status_code, content=response.content)


@dataclass
class Network:
    witness: HierarchyManager
    transport: WitnessTransport
    device: HierarchyManager

    def restart_device(self) -> None:
        self.device.close()
        self.device = HierarchyManager()

    def reconcile(self) -> SubChainReconciliation:
        return self.device.reconcile_ledger()["sub_chains"]["orders"]

    def orders(self) -> SubChain:
        chain = self.device.get_sub_chain("orders")
        assert chain is not None
        return chain


def _commit(chain: SubChain, entity_id: str) -> Block:
    chain.add_event({"entity_id": entity_id, "event": "created"})
    assert chain.flush_pending_and_finalize(timeout=10.0) is not None
    return chain.get_latest_block()


def _use_directory(directory: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(directory)
    monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite:///{directory / 'data' / 'hierarchy.db'}")


@pytest.fixture
def network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Network]:
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "sqlite")
    monkeypatch.setattr(settings, "CROSS_LEVEL_SYNC_ENABLED", False)
    monkeypatch.setattr(settings, "AUTO_PROOF_SUBMISSION", False)
    _use_directory(tmp_path / "witness", monkeypatch)
    monkeypatch.setattr(reconciliation, "_FIRST_RUN_DELAY_SECONDS", 3600.0)
    witness = HierarchyManager("WitnessChain")
    created = Network(witness, WitnessTransport(witness), witness)
    try:
        _use_directory(tmp_path / "device", monkeypatch)
        client = RemoteMainChainClient("http://witness.invalid", transport=created.transport)
        monkeypatch.setattr(manager_base, "_configured_witness", lambda: client)
        created.device = HierarchyManager()
        assert created.device.create_sub_chain("orders", "generic")
        identity = created.device.node_identity
        creator = _commit(created.orders(), "asset-1").creator_id
        assert creator is not None
        witness.main_chain.trusted_public_keys[creator] = Ed25519PublicKey.from_public_bytes(
            bytes.fromhex(identity.block_signing_keypair.public_key)
        ).public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        yield created
    finally:
        created.device.close()
        witness.close()


def test_witness_anchor_runs_alongside_local_anchoring_and_settles(network: Network) -> None:
    chain = network.orders()
    first = network.reconcile()
    assert first["witness"] == {"status": "matched", "detail": None}
    assert first["main_chain"]["status"] == "pending"
    assert chain.last_proof_block_index != chain.get_latest_block().index

    network.device.configure_auto_proof_submission(True, 1)
    _commit(chain, "asset-2")
    chain.last_proof_submission = 0.0
    chain.auto_submit_proof_if_needed()
    chain.flush_pending_and_finalize(timeout=10.0)
    settled: SubChainReconciliation = network.reconcile()
    assert settled["main_chain"]["status"] == "matched"
    submissions = network.transport.submissions
    proof_index = chain.last_proof_block_index

    chain.last_proof_submission = 0.0
    for _ in range(3):
        chain.flush_pending_and_finalize(timeout=10.0)
        assert not chain.auto_submit_proof_if_needed()
        settled = network.reconcile()
        assert settled["witness"] == {"status": "matched", "detail": None}
        assert settled["main_chain"]["status"] == "matched"
    assert network.transport.submissions == submissions
    assert chain.last_proof_block_index == proof_index


def test_witness_seals_received_proofs_and_keeps_serving_the_latest(network: Network) -> None:
    network.reconcile()
    _commit(network.orders(), "asset-2")
    network.reconcile()
    assert network.witness.main_chain.pending_events

    report = network.witness.reconcile_ledger()

    assert report["main_chain_blocks"]["status"] == "matched"
    assert not network.witness.main_chain.pending_events
    tip = network.orders().get_latest_block()
    latest = RemoteMainChainClient("http://witness.invalid", transport=network.transport).fetch_latest("orders")
    assert latest is not None
    assert (latest["block_index"], latest["proof_hash"]) == (tip.index, tip.hash)


def test_witness_exposes_history_rewritten_by_the_key_holder(
    network: Network, caplog: pytest.LogCaptureFixture,
) -> None:
    network.reconcile()
    anchored = load_anchor_receipt("orders")
    assert anchored is not None

    network.device.close()
    shutil.rmtree("data")
    network.device = HierarchyManager()
    assert network.device.create_sub_chain("orders", "generic")
    for entity_id in ("forged-1", "forged-2", "forged-3"):
        _commit(network.orders(), entity_id)
    assert network.device.submit_proof_to_main_chain("orders")
    submissions = network.transport.submissions

    report = network.device.reconcile_ledger()

    checks = report["sub_chains"]["orders"]
    assert checks["stored_blocks"]["status"] == "matched"
    assert checks["main_chain"]["status"] != "mismatch"
    assert checks["witness"] is not None and checks["witness"]["status"] == "mismatch"
    assert report["status"] == "mismatch"
    assert network.transport.submissions == submissions
    assert "Ledger reconciliation mismatch on orders" in caplog.text


def test_witness_that_lost_a_proof_is_reported(network: Network) -> None:
    network.reconcile()
    network.witness.main_chain.pending_events.clear()

    result = network.reconcile()["witness"]

    assert result is not None and result["status"] == "mismatch"
    assert anchor_receipt_path("orders").exists()


def test_unreachable_witness_is_unverified_then_recovers(network: Network) -> None:
    network.transport.reachable = False
    unreachable = network.reconcile()["witness"]
    assert unreachable is not None and unreachable["status"] == "unverified"
    assert load_anchor_receipt("orders") is None

    network.transport.reachable = True
    assert network.reconcile()["witness"] == {"status": "matched", "detail": None}


def test_events_are_admitted_while_the_witness_is_answering(
    network: Network, monkeypatch: pytest.MonkeyPatch,
) -> None:
    chain = network.orders()
    admitted: list[bool] = []
    forward = network.transport.handle_request

    def slow_witness(request: httpx.Request) -> httpx.Response:
        def try_lock() -> None:
            acquired = chain.lock.acquire(timeout=2.0)
            admitted.append(acquired)
            if acquired:
                chain.lock.release()

        worker = threading.Thread(target=try_lock)
        worker.start()
        worker.join()
        return forward(request)

    monkeypatch.setattr(network.transport, "handle_request", slow_witness)
    network.reconcile()
    assert admitted == [True, True]


def test_stored_block_edited_while_running_is_reported_and_pauses_anchoring(network: Network) -> None:
    tip = network.orders().get_latest_block()
    with sqlite3.connect(Path("data") / "orders" / "hierachain.db") as connection:
        updated = connection.execute(
            "UPDATE events SET data = replace(data, 'asset-1', 'asset-9') WHERE block_hash = ?", (tip.hash,),
        ).rowcount
    connection.close()
    assert updated

    for _ in range(2):
        checks = network.reconcile()
        assert checks["stored_blocks"]["status"] == "mismatch"
        assert str(tip.index) in str(checks["stored_blocks"]["detail"])
        assert checks["witness"] is not None and checks["witness"]["status"] == "pending"
    assert network.transport.submissions == 0


def test_stored_blocks_are_checked_in_bounded_batches(
    network: Network, monkeypatch: pytest.MonkeyPatch,
) -> None:
    chain = network.orders()
    monkeypatch.setattr(reconciliation, "_STORED_BLOCKS_PER_RUN", 1)
    read: list[int] = []
    storage = chain.ordering_service.storage_handler.storage
    original = storage.get_block_by_index

    def recording(index: int, chain_name: str | None = None) -> object:
        read.append(index)
        return original(index, chain_name)

    monkeypatch.setattr(storage, "get_block_by_index", recording)
    blocks = len(chain.chain)
    for _ in range(blocks + 1):
        assert network.reconcile()["stored_blocks"]["status"] == "matched"
    assert read == [*range(blocks), 0]


def test_older_local_proof_still_exposes_a_rewritten_block(network: Network) -> None:
    chain = network.orders()
    original = chain.get_latest_block()
    assert network.device.submit_proof_to_main_chain("orders")
    _commit(chain, "asset-2")
    assert network.device.submit_proof_to_main_chain("orders")
    forged = Block(original.index, [], previous_hash=original.previous_hash)
    sign_block(forged, str(original.creator_id), network.device.node_identity.block_signing_keypair)
    chain.chain[original.index] = forged

    for _ in range(2):
        result = network.reconcile()["main_chain"]
        assert result["status"] == "mismatch"
        assert f"Block {original.index} " in str(result["detail"])


def test_restarted_device_keeps_matching_its_witness(network: Network) -> None:
    network.reconcile()
    submissions = network.transport.submissions
    network.restart_device()
    assert network.reconcile()["witness"] == {"status": "matched", "detail": None}
    assert network.transport.submissions == submissions


def test_configured_witness_is_used_by_the_background_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "sqlite")
    _use_directory(tmp_path / "device", monkeypatch)
    monkeypatch.setattr(settings, "REMOTE_MAINCHAIN_URL", "http://witness.invalid")
    monkeypatch.setenv("HRC_PROOF_SUBMISSION_INTERVAL", "1")
    monkeypatch.setattr(reconciliation, "_FIRST_RUN_DELAY_SECONDS", 0.0)
    asked = threading.Event()

    def unavailable(_self: RemoteMainChainClient, _sub_chain: str) -> None:
        asked.set()
        raise RemoteAnchorError("Remote main chain unreachable")

    monkeypatch.setattr(RemoteMainChainClient, "fetch_latest", unavailable)
    manager = HierarchyManager()
    try:
        manager.configure_auto_proof_submission(True, 1)
        assert manager.create_sub_chain("orders", "generic")
        assert asked.wait(timeout=30.0)
    finally:
        manager.close()
    report = manager.latest_reconciliation()
    assert report["timestamp"] is not None
    assert report["status"] == "unverified"
    thread = manager._reconciler._thread
    assert thread is not None and not thread.is_alive()


def test_admin_api_returns_the_latest_report(network: Network) -> None:
    app = FastAPI()
    app.include_router(admin_router)
    app.dependency_overrides[get_hierarchy_manager] = lambda: network.device
    client = TestClient(app)

    before = client.get("/api/admin/reconciliation")
    assert before.status_code == 200
    assert before.json()["timestamp"] is None and before.json()["status"] == "pending"

    network.reconcile()
    after = client.get("/api/admin/reconciliation").json()
    assert after == network.device.latest_reconciliation()
    assert after["sub_chains"]["orders"]["witness"]["status"] == "matched"


def test_reconciliation_report_requires_admin_permission(network: Network) -> None:
    app = FastAPI()
    app.include_router(admin_router)
    app.dependency_overrides[get_hierarchy_manager] = lambda: network.device
    context: dict[str, object] = {"user_id": "operator", "permissions": ["chains"]}
    app.dependency_overrides[_get_active_verifier] = lambda: context
    client = TestClient(app)
    assert client.get("/api/admin/reconciliation").status_code == 403
    context["permissions"] = ["admin"]
    assert client.get("/api/admin/reconciliation").status_code == 200


def test_malformed_witness_response_is_a_remote_anchor_error() -> None:
    client = RemoteMainChainClient(
        "http://witness.invalid", transport=httpx.MockTransport(lambda _request: httpx.Response(200, text="<html>")),
    )
    with pytest.raises(RemoteAnchorError, match="Malformed"):
        client.fetch_latest("orders")
