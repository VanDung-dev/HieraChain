"""Live-verify PoF (production mode, HTTPS) across the 4-node docker cluster.

Generates test TLS material under docker/nodes/pof-tls/ if missing, builds a
compose override that switches MainChain to proof_of_federation with the
generated node identities, resets the stack, waits for health, finalizes two
consecutive PoF heights (leaders node2 and node3), and asserts every node's
database holds identical MainChain blocks with full-quorum endorsements.

Prerequisites: docker/nodes/node{1..4}/identity.json and
docker/nodes/hospital-test-api-keys.json exist (run the docker setup first),
and the hierachain:latest image is built from the current tree.
This resets the stress stack volumes (down -v). Test identities/certs only.
"""

from __future__ import annotations

import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NODES = ("node1", "node2", "node3", "node4")
TLS_DIR = ROOT / "docker/nodes/pof-tls"
OVERRIDE = ROOT / "docker/nodes/pof-verify.override.yml"
BASE_COMPOSE = ROOT / "docker/docker-compose.yml"
TRANSPORT_TOKEN = "pof-verify-token"

EXERCISE = '''
import json
import ssl
import time
import urllib.error
import urllib.request

secrets = json.load(open("/run/secrets/hrc_api_keys"))
platform = next(k for k, v in secrets.items() if v.get("user_id") == "stress-platform")
ctx = ssl.create_default_context(cafile="/run/pof-tls/ca.crt")

def req(method, url):
    request = urllib.request.Request(
        url, data=b"" if method == "POST" else None, method=method,
        headers={"X-API-Key": platform},
    )
    try:
        with urllib.request.urlopen(request, context=ctx, timeout=120) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()[:400]

for leader, chain_name in (("node2", "pof-verify-one"), ("node3", "pof-verify-two")):
    status, body = req(
        "POST", f"https://{leader}:2661/api/ledger/chains/{chain_name}/create?chain_type=generic"
    )
    print(f"create {chain_name} on {leader}: {status}", flush=True)
    assert status in (200, 201), body
    time.sleep(6)
    status, body = req("POST", f"https://{leader}:2661/api/admin/maintenance/run")
    print(f"maintenance on {leader}: {status}", flush=True)
    assert status == 200, body
    time.sleep(7)
print("exercise done")
'''


def run(
    args: list[str], *, env: dict[str, str] | None = None, input_text: str | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        args, cwd=ROOT, env=env, input=input_text, capture_output=True, text=True,
    )
    if check and result.returncode != 0:
        raise RuntimeError(
            f"command failed: {' '.join(args)}\n{result.stdout}\n{result.stderr}"
        )
    return result


def ensure_certs() -> None:
    if (TLS_DIR / "server.crt").exists() and (TLS_DIR / "ca.crt").exists():
        return
    TLS_DIR.mkdir(parents=True, exist_ok=True)
    run([
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-keyout", str(TLS_DIR / "ca.key"),
        "-out", str(TLS_DIR / "ca.crt"), "-days", "3", "-nodes", "-subj",
        "/CN=HieraChain PoF Test CA",
    ])
    run([
        "openssl", "req", "-newkey", "rsa:2048", "-keyout", str(TLS_DIR / "server.key"),
        "-out", str(TLS_DIR / "server.csr"), "-nodes", "-subj", "/CN=node1",
    ])
    (TLS_DIR / "ext.cnf").write_text(
        "subjectAltName=DNS:node1,DNS:node2,DNS:node3,DNS:node4,DNS:localhost,IP:127.0.0.1\n"
    )
    run([
        "openssl", "x509", "-req", "-in", str(TLS_DIR / "server.csr"), "-CA",
        str(TLS_DIR / "ca.crt"), "-CAkey", str(TLS_DIR / "ca.key"), "-CAcreateserial",
        "-out", str(TLS_DIR / "server.crt"), "-days", "3", "-extfile", str(TLS_DIR / "ext.cnf"),
    ])


def write_override() -> dict[str, str]:
    validators: dict[str, dict[str, str]] = {}
    for node in NODES:
        identity = json.loads((ROOT / "docker/nodes" / node / "identity.json").read_text())
        validators[node] = {
            "public_key": identity["signing_public_key"],
            "base_url": f"https://{node}:2661",
        }
    validators_json = json.dumps(validators, separators=(",", ":"))
    tls_dir = str(TLS_DIR)
    lines = ["services:"]
    for node in NODES:
        lines += [
            f"  {node}:",
            "    environment:",
            "      HRC_MAINCHAIN_CONSENSUS: proof_of_federation",
            f"      HRC_POF_VALIDATORS: '{validators_json}'",
            f"      HRC_POF_TRANSPORT_TOKEN: {TRANSPORT_TOKEN}",
            "      HRC_API_SSL_CERTFILE: /run/pof-tls/server.crt",
            "      HRC_API_SSL_KEYFILE: /run/pof-tls/server.key",
            "      HRC_POF_TLS_CA_FILE: /run/pof-tls/ca.crt",
            "    volumes:",
            f"      - {tls_dir}:/run/pof-tls:ro",
            "    healthcheck:",
            '      test: ["CMD", "python", "-c", "import urllib.request,ssl; '
            "urllib.request.urlopen('https://localhost:2661/api/ledger/ready', "
            "context=ssl._create_unverified_context(), timeout=5)\"]",
            "      interval: 10s",
            "      timeout: 5s",
            "      retries: 3",
        ]
    OVERRIDE.write_text("\n".join(lines) + "\n")
    return {node: entry["public_key"] for node, entry in validators.items()}


def compose_args() -> list[str]:
    return [
        "docker", "compose", "-f", str(BASE_COMPOSE), "-f", str(OVERRIDE),
    ]


def wait_healthy(env: dict[str, str], timeout_seconds: int = 240) -> None:
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        result = run(
            ["docker", "inspect", "--format", "{{.State.Health.Status}}", "hierachain-node1"],
            env=env, check=False,
        )
        statuses = []
        for node in NODES:
            node_result = run(
                ["docker", "inspect", "--format", "{{.State.Health.Status}}", f"hierachain-{node}"],
                env=env, check=False,
            )
            statuses.append(node_result.stdout.strip())
        if statuses and all(status == "healthy" for status in statuses):
            print("all nodes healthy:", statuses)
            return
        time.sleep(10)
    raise RuntimeError(f"nodes did not become healthy: {statuses}")


def db_state(node: str) -> tuple[list[tuple[int, str]], dict[int, list[str]]]:
    query = """
SELECT b.index || '|' || b.hash FROM blocks b
WHERE b.chain_name='MainChain' ORDER BY b.index;
"""
    result = run([
        "docker", "exec", f"hierachain-postgres-{node}", "psql", "-U", "hiera",
        "-d", "hierachain", "-t", "-A", "-c", query,
    ])
    blocks = []
    for line in result.stdout.strip().splitlines():
        if "|" not in line:
            continue
        index_text, block_hash = line.split("|", 1)
        blocks.append((int(index_text), block_hash.strip()))
    leaders_query = """
SELECT b.index || '|' || ((e.data->'details')->>'leader_id') FROM blocks b
JOIN events e ON e.block_hash = b.hash
WHERE b.chain_name='MainChain' AND e.event_type='consensus_finalization'
ORDER BY b.index, e.id;
"""
    result = run([
        "docker", "exec", f"hierachain-postgres-{node}", "psql", "-U", "hiera",
        "-d", "hierachain", "-t", "-A", "-c", leaders_query,
    ])
    leaders: dict[int, list[str]] = {}
    for line in result.stdout.strip().splitlines():
        if "|" not in line:
            continue
        index_text, leader = line.split("|", 1)
        leaders.setdefault(int(index_text), []).append(leader.strip())
    return blocks, leaders


def main() -> int:
    ensure_certs()
    write_override()
    env = {
        **os.environ,
        "HRC_API_KEYS_SOURCE_FILE": str(ROOT / "docker/nodes/hospital-test-api-keys.json"),
    }
    run([*compose_args(), "down", "-v", "--remove-orphans"], env=env)
    run([*compose_args(), "up", "-d", *NODES], env=env)
    wait_healthy(env)
    exercise = run(
        ["docker", "exec", "-i", "hierachain-node1", "/app/.venv/bin/python", "-"],
        env=env, input_text=EXERCISE,
    )
    print(exercise.stdout.strip())
    expected_leaders = {1: ["node2", "node1", "node3", "node4"], 2: ["node3", "node1", "node2", "node4"]}
    reference_blocks: list[tuple[int, str]] | None = None
    for node in NODES:
        blocks, leaders = db_state(node)
        print(node, "blocks:", [(index, block_hash[:12]) for index, block_hash in blocks])
        print(node, "endorsements:", leaders)
        if reference_blocks is None:
            reference_blocks = blocks
            assert [index for index, _ in blocks] == [0, 1, 2], blocks
        assert blocks == reference_blocks, f"{node} chain diverged from reference"
        assert leaders == expected_leaders, f"{node} endorsements mismatch: {leaders}"
    print("PASS: identical MainChain blocks 0-2 with full quorum on all 4 nodes")
    return 0


if __name__ == "__main__":
    started = time.monotonic()
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        sys.exit(1)
    finally:
        print(f"elapsed: {statistics.mean([time.monotonic() - started]):.1f}s")
