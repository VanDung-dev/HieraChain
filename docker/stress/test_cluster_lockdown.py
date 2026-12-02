import json
import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from time import monotonic, sleep, time
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from docker.stress.docker_helper import run_docker_container_action, run_node_exec
from docker.stress.real_stress_client import REAL_REQUESTS, RealStressClient, generate_event, get_test_key
from hierachain.hierarchical.federation_records import Grant, Publication, SignedFederationRecord, receipt_message
from hierachain.sdk import FederatedCopy, HieraChainAPIError, HieraChainClient, HieraChainClientConfig
from hierachain.security.security_utils import KeyPair

pytestmark = [
    pytest.mark.stress,
    pytest.mark.skipif(
        not REAL_REQUESTS or os.getenv("HRC_STRESS_ENV") not in {"docker", "k8s"},
        reason="Federation requires the four live hospital nodes",
    ),
]

HOSPITALS = dict(zip(("node1", "node2", "node3", "node4"), ("a", "b", "c", "d"), strict=True))
ISSUER, RECIPIENT = "node1", "node2"
FEDERATION = "/api/business/federation"
LEDGER = "/api/ledger"
COPY_DIR = Path("/app/data/federation-checks")


def request(
    client: RealStressClient, node: str, method: str, path: str, *,
    body: dict | None = None, status: int | tuple[int, ...] = 200, api_key: str | None = None,
) -> Any:
    headers = None if api_key is None else {os.getenv("HRC_API_KEY_NAME", "X-API-Key"): api_key}
    response = client.session.request(
        method, client.node_status[node].url + path, json=body, headers=headers, timeout=10,
    )
    expected = (status,) if isinstance(status, int) else status
    assert response.status_code in expected, f"{node} {method} {path}: {response.status_code} {response.text}"
    if path.startswith(FEDERATION):
        cache_control = response.headers.get("Cache-Control", "")
        directives = {directive.strip().lower() for directive in cache_control.split(",")}
        assert "no-store" in directives, f"{node} {method} {path}: Cache-Control was {cache_control!r}"
    return response.json()


def own_event_block(client: RealStressClient, node: str, chain: str) -> dict:
    event = generate_event()
    assert client.submit_event(node, event, chain_name=chain)
    deadline = monotonic() + 25
    while monotonic() < deadline:
        data = request(client, node, "GET", f"{LEDGER}/chains/{chain}/blocks")
        for block in data["blocks"]:
            if any(item.get("entity_id") == event["entity_id"] for item in block["events"]):
                assert block["index"] > 0
                return block
        sleep(0.2)
    raise AssertionError(f"{node} did not finalize its own event")


def node_command(node: str, *command: str) -> str:
    output, error = run_node_exec(node, list(command))
    assert not error, f"{node} command failed: {error}"
    return output.strip()


def recipient_command(phase: str, base_url: str, grant_id: str, data: str = "") -> None:
    node_command(RECIPIENT, "python", "-m", "docker.stress.test_cluster_lockdown", phase, base_url, grant_id, data)


def recipient_action(phase: str, base_url: str, grant_id: str, data: str) -> None:
    os.environ["NO_PROXY"] = "*"
    directory = COPY_DIR / str(UUID(grant_id))
    directory.mkdir(parents=True, exist_ok=True)
    original = directory / "received.json"
    duplicate = directory / "duplicate.json"
    if phase == "receive":
        original.write_text(data)
        duplicate.write_bytes(original.read_bytes())
    delivery = json.loads(duplicate.read_text())
    copy = FederatedCopy.model_validate(delivery["copy"])
    artifact = bytes.fromhex(delivery["artifact"])
    issuer_public_key = delivery["issuer_public_key"]
    key = get_test_key("hospital-b-access")
    assert key
    config = HieraChainClientConfig(base_url=base_url, api_key=key, timeout=3)
    with HieraChainClient(config) as sdk:
        if phase == "receive":
            first = sdk.authorize_federated_copy(copy, "view", artifact, issuer_public_key)
            second = sdk.authorize_federated_copy(copy, "view", artifact, issuer_public_key)
            assert first.decision.request.challenge != second.decision.request.challenge
            sdk.authorize_federated_copy(copy, "import", artifact, issuer_public_key)
        else:
            try:
                sdk.authorize_federated_copy(copy, "import", artifact, issuer_public_key)
            except HieraChainAPIError as error:
                expected = None if phase == "offline" else 409
                assert error.status_code == expected
            else:
                raise AssertionError(f"The stored copy was authorized during {phase}")
    assert original.read_bytes() == duplicate.read_bytes()


def restart_issuer() -> None:
    namespace = os.getenv("K8S_NAMESPACE")
    if namespace:
        subprocess.run(
            ["kubectl", "delete", "-n", namespace, "pod", "hierachain-node-0", "--wait=true", "--timeout=45s"],
            check=True, capture_output=True, timeout=55,
        )
    else:
        _, error = run_docker_container_action("hierachain-node1", "restart")
        assert not error, error


def test_hospital_federation_copy_loses_access_after_withdrawal() -> None:
    client = RealStressClient()
    try:
        exercise_hospital_federation(client)
    finally:
        client.session.close()


def exercise_hospital_federation(client: RealStressClient) -> None:
    assert set(client.node_status) == set(HOSPITALS)
    assert client.wait_for_nodes(timeout=30)
    run_id = uuid4().hex[:8]
    orgs = {"a": "hospital-a", **{letter: f"hospital-{letter}-{run_id}" for letter in "bcd"}}
    chains = {node: f"records_{letter}_{run_id}" for node, letter in HOSPITALS.items()}
    keys = {letter: get_test_key(f"hospital-{letter}-access") for letter in "bcd"}
    assert all(keys.values()), "Provision hospital-b-access, hospital-c-access and hospital-d-access"
    assert len(set(keys.values())) == 3
    signed_blocks = {}
    for node, letter in HOSPITALS.items():
        org, chain = orgs[letter], chains[node]
        request(
            client, node, "POST", "/api/business/organizations", status=(200, 409),
            body={"org_id": org, "ca_config": {}},
        )
        assert client.create_chain(node, chain)
        request(client, node, "PUT", f"{LEDGER}/chains/{chain}/organizations/{org}",
                body={"permissions": ["read", "write", "proofs"]})
        signed_blocks[node] = own_event_block(client, node, chain)
        request(client, node, "POST", f"{LEDGER}/chains/{chain}/submit-proof")
        listed = request(client, node, "GET", f"{LEDGER}/chains")
        assert {item["name"] for item in listed} & set(chains.values()) == {chain}

    issuer_channel = "/api/business/channels/issuer-federation"
    channel_result = client.session.get(client.node_status[ISSUER].url + issuer_channel, timeout=10)
    if channel_result.status_code == 404:
        request(client, ISSUER, "POST", "/api/business/channels", body={
            "channel_id": "issuer-federation", "organizations": [orgs["a"]],
            "policy": {"read": "MEMBER", "write": "ADMIN", "block_size": 100, "batch_timeout": 3600},
        })
    else:
        assert channel_result.status_code == 200, channel_result.text
    for letter in "bcd":
        org = orgs[letter]
        request(client, ISSUER, "POST", "/api/business/organizations", body={"org_id": org, "ca_config": {}})
        request(client, ISSUER, "POST", f"/api/business/organizations/{org}/members",
                body={"member_id": f"hospital-{letter}-access", "role": "member"})

    source_block = signed_blocks[ISSUER]
    source_event = next(item for item in source_block["events"] if item.get("event") == "stress_test")
    excerpt = json.dumps({"excerpt": source_event["details"]["data"]}).encode()
    nonce = os.urandom(12)
    encrypted = nonce + AESGCM(AESGCM.generate_key(bit_length=256)).encrypt(nonce, excerpt, None)
    digest = sha256(encrypted).hexdigest()
    publication_id = str(uuid4())
    publication = request(client, ISSUER, "POST", FEDERATION + "/publications", body={
        "publication_id": publication_id, "chain_name": chains[ISSUER],
        "block_index": source_block["index"], "artifact_digest": digest,
    })
    issuer_key = json.loads(Path(os.environ["HRC_BLOCK_TRUSTED_KEYS_FILE"]).read_text())[ISSUER]
    signed_publication = SignedFederationRecord.model_validate(publication)
    assert signed_publication.verify(issuer_key) and signed_publication.record.issuer_node == ISSUER
    assert isinstance(signed_publication.record.payload, Publication)
    assert signed_publication.record.payload.block_hash == source_block["hash"]

    signer_b = KeyPair.generate()
    grants = {}
    for letter, (operations, receipt_key) in {
        "b": (["view", "import"], signer_b.public_key), "c": (["view"], KeyPair.generate().public_key),
    }.items():
        grants[letter] = request(client, ISSUER, "POST", FEDERATION + "/grants", body={
            "grant_id": str(uuid4()), "publication_id": publication_id, "recipient_org": orgs[letter],
            "recipient_public_key": receipt_key, "operations": operations, "expires_at": int(time()) + 3600,
        })
    paths = {letter: f"{FEDERATION}/grants/{grant['record']['payload']['grant_id']}"
             for letter, grant in grants.items()}
    signed_grant = SignedFederationRecord.model_validate(grants["b"])
    assert isinstance(signed_grant.record.payload, Grant)
    grant_id = str(signed_grant.record.payload.grant_id)
    issuer_url = client.node_status[ISSUER].url
    recipient_command("receive", issuer_url, grant_id, json.dumps({
        "copy": {"publication": publication, "grant": grants["b"]},
        "artifact": encrypted.hex(), "issuer_public_key": issuer_key,
    }))

    for letter in "bcd":
        request(client, ISSUER, "GET", f"{LEDGER}/chains/{chains[ISSUER]}/blocks", status=403, api_key=keys[letter])
    request(client, ISSUER, "GET", paths["b"], status=404, api_key=keys["d"])
    revocation = {"target": "grant", "target_id": grant_id}
    request(client, ISSUER, "POST", FEDERATION + "/revocations", status=403, body=revocation, api_key=keys["b"])
    request(client, ISSUER, "POST", paths["c"] + "/authorize", status=403, api_key=keys["c"], body={
        "operation": "import", "artifact_digest": digest, "challenge": str(uuid4()),
    })
    expiring_id = str(uuid4())
    request(client, ISSUER, "POST", FEDERATION + "/grants", body={
        "grant_id": expiring_id, "publication_id": publication_id, "recipient_org": orgs["c"],
        "recipient_public_key": KeyPair.generate().public_key, "operations": ["view"], "expires_at": int(time()) + 4,
    })
    expiring_path = f"{FEDERATION}/grants/{expiring_id}"
    deadline = monotonic() + 8
    while request(client, ISSUER, "GET", expiring_path, api_key=keys["c"])["status"] != "expired":
        assert monotonic() < deadline, "The short-lived grant did not expire"
        sleep(0.2)
    request(client, ISSUER, "POST", expiring_path + "/authorize", status=409, api_key=keys["c"], body={
        "operation": "view", "artifact_digest": digest, "challenge": str(uuid4()),
    })

    issuer_endpoint = urlsplit(issuer_url)
    assert issuer_endpoint.hostname is not None and issuer_endpoint.port is not None
    ip = node_command(
        RECIPIENT, "python", "-c", "import socket,sys; print(socket.gethostbyname(sys.argv[1]))",
        issuer_endpoint.hostname,
    )
    offline_issuer_url = f"{issuer_endpoint.scheme}://{ip}:{issuer_endpoint.port}"
    device = json.loads(node_command(RECIPIENT, "ip", "-j", "route", "get", ip))[0]["dev"]
    network = ("dev", device, "root")
    node_command(RECIPIENT, "tc", "qdisc", "replace", *network, "netem", "loss", "100%")
    try:
        recipient_command("offline", offline_issuer_url, grant_id)
        request(client, ISSUER, "POST", FEDERATION + "/revocations", body=revocation)
        assert request(client, ISSUER, "GET", paths["b"], api_key=keys["b"])["status"] == "revoked"
        request(client, ISSUER, "POST", paths["c"] + "/authorize", api_key=keys["c"], body={
            "operation": "view", "artifact_digest": digest, "challenge": str(uuid4()),
        })
        withdrawn = request(client, ISSUER, "POST", FEDERATION + "/revocations",
                            body={"target": "publication", "target_id": publication_id})
        for node in ("node3", "node4"):
            assert client.submit_event(node, generate_event(), chain_name=chains[node], timeout=5)
    finally:
        node_command(RECIPIENT, "tc", "qdisc", "del", *network)

    restart_issuer()
    assert client.wait_for_nodes(timeout=60)
    recipient_command("reconnected", issuer_url, grant_id)
    assert request(client, ISSUER, "GET", paths["c"], api_key=keys["c"])["status"] == "withdrawn"
    signed_withdrawal = SignedFederationRecord.model_validate(withdrawn)
    for kind, reference in (("received", signed_grant.digest()), ("revocation_received", signed_withdrawal.digest())):
        receipt = {
            "kind": kind, "reference": reference,
            "signature": signer_b.sign(receipt_message(signed_grant, kind, reference)),
        }
        result = request(client, ISSUER, "POST", paths["b"] + "/receipts", body=receipt, api_key=keys["b"])
        assert request(client, ISSUER, "POST", paths["b"] + "/receipts", body=receipt, api_key=keys["b"]) == result
    status = request(client, ISSUER, "GET", paths["b"], api_key=keys["b"])
    assert status["status"] == "withdrawn"
    assert len(status["receipts"]) == 2
    recipient_command("reconnected", issuer_url, grant_id)


if __name__ == "__main__":
    recipient_action(*sys.argv[1:])
