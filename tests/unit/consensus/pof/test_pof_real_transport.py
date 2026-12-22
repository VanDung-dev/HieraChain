"""PoF endorsement over a real HTTP socket (no mocked transport)."""

import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
import uvicorn
from fastapi import FastAPI

from hierachain.api.internal import router as internal_router
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.config.settings import get_settings
from hierachain.consensus.pof_client import collect_endorsements
from hierachain.consensus.proof_of_federation import ProofOfFederation
from hierachain.core.block import Block
from hierachain.core.cryptographic import KeyPair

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


@contextmanager
def _running_endorser(
    node: ProofOfFederation, genesis: Block,
) -> Iterator[str]:
    app = FastAPI()
    app.include_router(internal_router)
    fake_manager = SimpleNamespace(
        main_chain=SimpleNamespace(name="orders", consensus=node, chain=[genesis]),
        get_sub_chain=lambda _name: None,
    )
    app.dependency_overrides[get_hierarchy_manager] = lambda: fake_manager
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning")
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
        port = sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


class _ErrorHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.send_response(500)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass


@contextmanager
def _error_server() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ErrorHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        thread.join(timeout=10)


def _closed_port_url() -> str:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return f"http://127.0.0.1:{port}"


def test_real_socket_endorsement_quorum_and_failure_modes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _keys()
    node_a = _node("leader-a", keys)
    node_b = _node("leader-b", keys)
    node_c = _node("leader-c", keys)
    genesis = _genesis()
    unsigned = _block(1, genesis)
    finalized = node_b.finalize_block(unsigned, "leader-b")
    monkeypatch.setattr(get_settings(), "POF_TRANSPORT_TOKEN", "secret-token")

    with (
        _running_endorser(node_a, genesis) as url_a,
        _running_endorser(node_c, genesis) as url_c,
        _error_server() as url_d,
    ):
        down_urls = {
            "leader-a": url_a,
            "leader-c": url_c,
            "leader-d": _closed_port_url(),
        }
        wrong_token = collect_endorsements(
            node_b, finalized, "orders", down_urls, token="wrong-token", timeout=5.0,
        )
        assert node_a.validate_block(wrong_token, genesis) is False

        peer_urls = {**down_urls, "leader-d": url_d}
        assembled = collect_endorsements(
            node_b,
            finalized,
            "orders",
            peer_urls,
            token={
                "leader-a": "secret-token",
                "leader-c": "secret-token",
                "leader-d": "secret-token",
            },
            timeout=5.0,
        )

    assert node_a.validate_block(assembled, genesis) is True
    leaders: list[str] = []
    for event in assembled.to_event_list():
        if event.get("event") != "consensus_finalization":
            continue
        details = event.get("details")
        if isinstance(details, dict):
            leaders.append(str(details.get("leader_id")))
    assert set(leaders) == {"leader-a", "leader-b", "leader-c"}
    assert leaders[0] == "leader-b"
    assert leaders == ["leader-b", "leader-a", "leader-c"]
    assert node_b.own_leader_id() == "leader-b"
