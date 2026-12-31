import asyncio
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hierachain.api import internal_pof
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.config.settings import get_settings
from hierachain.consensus import pof_client
from hierachain.consensus.pof_client import HttpFederationPeers
from hierachain.consensus.pof_config import build_configured_pof, validators_from_env
from hierachain.consensus.proof_of_federation import ProofOfFederation
from hierachain.core.cryptographic import KeyPair, verify_signature
from hierachain.hierarchical.main_chain import MainChain
from hierachain.hierarchical.main_chain.federation import FederationRounds
from tests.support.clock import ManualClock
from tests.support.federation_network import FederationNetwork, configured_network

LEADER_IDS = ("leader-a", "leader-b", "leader-c", "leader-d")
PATHS = ("status", "endorse", "vote", "append")


def _keys() -> dict[str, KeyPair]:
    return {leader_id: KeyPair.generate() for leader_id in LEADER_IDS}


def _node(own_id: str, keys: dict[str, KeyPair]) -> ProofOfFederation:
    node = ProofOfFederation(name=f"pof-{own_id}", signing_key_hex=keys[own_id].private_key)
    node.configure_validators({vid: {"public_key": kp.public_key} for vid, kp in keys.items()})
    return node


def _signed_message(block_hash: str, round_index: int) -> bytes:
    return f"hierachain-pof-v1:{round_index}:{block_hash}".encode()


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


@pytest.fixture
def network(
    manual_clock: ManualClock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> FederationNetwork:
    return configured_network(manual_clock, tmp_path, monkeypatch, LEADER_IDS)


def _client(chain: MainChain, rounds: FederationRounds | None) -> TestClient:
    app = FastAPI()
    app.include_router(internal_pof.router)
    app.dependency_overrides[get_hierarchy_manager] = lambda: SimpleNamespace(
        main_chain=chain, federation_rounds=rounds,
    )
    return TestClient(app)


@pytest.mark.parametrize("path", PATHS)
def test_endpoints_accept_only_the_token_of_the_called_node(path: str, network: FederationNetwork) -> None:
    client = _client(network.chains["leader-b"], network.rounds("leader-b"))
    body = {"chain_name": "MainChain"}

    def call(token: str | bytes) -> int:
        return client.post(f"/internal/pof/{path}", json=body, headers={"X-PoF-Token": token}).status_code

    assert client.post(f"/internal/pof/{path}", json=body).status_code == 401
    assert call("unknown") == 401
    assert call(b"\xe9") == 401
    assert call("token-leader-a") == 401
    assert call("token-leader-b") == 422


@pytest.mark.parametrize("path", PATHS)
def test_endpoints_are_closed_without_a_configured_token(
    path: str, network: FederationNetwork, monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(network.chains["leader-b"], network.rounds("leader-b"))
    monkeypatch.delenv("HRC_POF_VALIDATORS")

    assert client.post(f"/internal/pof/{path}", json={}).status_code == 503


def test_endpoints_reject_unknown_chains_and_single_node_consensus(
    network: FederationNetwork, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "POF_TRANSPORT_TOKEN", "shared")
    headers = {"X-PoF-Token": "shared"}
    federated = _client(network.chains["leader-b"], network.rounds("leader-b"))
    single = _client(MainChain("MainChain", "proof_of_authority"), None)

    def ask(client: TestClient, body: object) -> int:
        return client.post("/internal/pof/status", json=body, headers=headers).status_code

    assert ask(federated, {"chain_name": "other", "height": 1}) == 404
    assert ask(federated, ["MainChain"]) == 422
    assert ask(federated, {"chain_name": "MainChain", "height": "1"}) == 422
    assert ask(federated, {"chain_name": "MainChain", "height": 1}) == 200
    assert ask(single, {"chain_name": "MainChain", "height": 1}) == 409


@pytest.mark.parametrize(("path", "body", "expected"), [
    ("endorse", {"block": {"index": "one"}, "view": 0}, 422),
    ("vote", {"phase": "unknown"}, 422),
    ("vote", {"phase": "commit"}, 422),
    ("vote", {"phase": "prepare", "view": 0}, 409),
    ("append", {}, 422),
])
def test_malformed_requests_are_refused(
    path: str, body: dict[str, object], expected: int, network: FederationNetwork,
) -> None:
    chain = network.chains["leader-b"]

    response = _client(chain, network.rounds("leader-b")).post(
        f"/internal/pof/{path}",
        json={"chain_name": "MainChain", "block": chain.chain[0].to_dict(), **body},
        headers={"X-PoF-Token": "token-leader-b"},
    )

    assert response.status_code == expected


def test_endpoints_run_off_the_event_loop(network: FederationNetwork, monkeypatch: pytest.MonkeyPatch) -> None:
    on_event_loop: list[bool] = []

    def observed(_rounds: FederationRounds, _height: int) -> dict[str, object]:
        try:
            asyncio.get_running_loop()
            on_event_loop.append(True)
        except RuntimeError:
            on_event_loop.append(False)
        return {}

    monkeypatch.setattr(FederationRounds, "status", observed)
    _client(network.chains["leader-b"], network.rounds("leader-b")).post(
        "/internal/pof/status", json={"chain_name": "MainChain", "height": 1},
        headers={"X-PoF-Token": "token-leader-b"},
    )

    assert on_event_loop == [False]


def _configure_peers(monkeypatch: pytest.MonkeyPatch, **entries: dict[str, str]) -> None:
    monkeypatch.setenv("HRC_POF_VALIDATORS", json.dumps({
        leader_id: {"public_key": KeyPair.generate().public_key, **entry} for leader_id, entry in entries.items()
    }))


def test_peer_client_uses_each_token_and_skips_itself_and_plain_http(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: dict[str, tuple[object, object]] = {}

    @contextmanager
    def fake_stream(_method: str, url: str, **options: object) -> Iterator[httpx.Response]:
        headers = cast(dict[str, str], options["headers"])
        calls[url] = (headers["X-PoF-Token"], options["verify"])
        yield httpx.Response(200, json={"tip_index": 0})

    monkeypatch.setattr(pof_client.httpx, "stream", fake_stream)
    monkeypatch.setattr(get_settings(), "POF_TRANSPORT_TOKEN", "shared")
    monkeypatch.setenv("HRC_POF_TLS_CA_FILE", "/etc/federation-ca.pem")
    _configure_peers(
        monkeypatch,
        a={"base_url": "https://a.test/", "transport_token": "token-a"},
        b={"base_url": "http://127.0.0.1:1"},
        c={"base_url": "http://c.test"},
        d={},
        own={"base_url": "https://own.test"},
    )

    replies = HttpFederationPeers(lambda: "own").ask("status", {}, lambda _leader_id, reply: reply)

    assert set(replies) == {"a", "b"}
    assert calls == {
        "https://a.test/internal/pof/status": ("token-a", "/etc/federation-ca.pem"),
        "http://127.0.0.1:1/internal/pof/status": ("shared", "/etc/federation-ca.pem"),
    }


def test_peer_client_ignores_failed_and_malformed_replies(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextmanager
    def fake_stream(_method: str, url: str, **_options: object) -> Iterator[httpx.Response]:
        if "//a." in url:
            raise httpx.ConnectError("down")
        if "//b." in url:
            yield httpx.Response(409, json={"signature": "x"})
        elif "//c." in url:
            yield httpx.Response(200, content=b"not json")
        else:
            yield httpx.Response(200, json=["list"] if "//d." in url else {"signature": "ok"})

    monkeypatch.setattr(pof_client.httpx, "stream", fake_stream)
    _configure_peers(monkeypatch, **{name: {"base_url": f"https://{name}.test"} for name in "abcde"})
    peers = HttpFederationPeers(lambda: None)

    assert peers.ask("vote", {}, lambda _leader_id, reply: reply.get("signature")) == {"e": "ok"}
    assert peers.ask("vote", {}, lambda _leader_id, _reply: None) == {}
    assert peers.ask_one("a", "vote", {}) is None
    assert peers.ask_one("unknown", "vote", {}) is None
    assert peers.ask_one("e", "vote", {}) == {"signature": "ok"}


@pytest.mark.parametrize("trickle", ["headers", "body"])
def test_peer_client_does_not_wait_for_a_member_that_never_finishes_its_reply(
    trickle: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()

    class Trickling(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            self.wfile.write(b"HTTP/1.1 200 OK\r\n" if trickle == "headers" else b"HTTP/1.1 200 OK\r\n\r\n{")
            while not release.wait(0.02):
                self.wfile.write(b"X-Pad: 1\r\n" if trickle == "headers" else b" ")

        def log_message(self, format: str, *args: object) -> None:
            return None

    class Prompt(Trickling):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            self.wfile.write(b'HTTP/1.1 200 OK\r\n\r\n{"signature": "ok"}')

    slow, prompt = (ThreadingHTTPServer(("127.0.0.1", 0), handler) for handler in (Trickling, Prompt))
    for server in (slow, prompt):
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(pof_client, "_REPLY_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(pof_client, "_MAX_OPEN_REQUESTS", 1)
    _configure_peers(
        monkeypatch,
        slow={"base_url": f"http://127.0.0.1:{slow.server_port}"},
        prompt={"base_url": f"http://127.0.0.1:{prompt.server_port}"},
    )
    peers = HttpFederationPeers(lambda: None)
    try:
        assert peers.ask("vote", {}, lambda _leader_id, reply: reply.get("signature")) == {"prompt": "ok"}
        assert peers.ask_one("slow", "vote", {}) is None
    finally:
        release.set()
        for server in (slow, prompt):
            server.shutdown()
            server.server_close()


def test_peer_client_refuses_an_oversized_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextmanager
    def fake_stream(_method: str, _url: str, **_options: object) -> Iterator[httpx.Response]:
        yield httpx.Response(200, json={"signature": "x" * 100})

    monkeypatch.setattr(pof_client.httpx, "stream", fake_stream)
    monkeypatch.setattr(pof_client, "_MAX_REPLY_BYTES", 50)
    _configure_peers(monkeypatch, a={"base_url": "https://a.test"})

    assert HttpFederationPeers(lambda: None).ask_one("a", "vote", {}) is None
