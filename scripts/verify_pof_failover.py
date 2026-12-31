from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from hierachain.core.cryptographic import KeyPair  # noqa: E402
from hierachain.security.key_file import add_key_to_file  # noqa: E402

NODES = ("node1", "node2", "node3", "node4")


def _free_ports(count: int) -> list[int]:
    listeners = [socket.create_server(("127.0.0.1", 0)) for _ in range(count)]
    ports = [listener.getsockname()[1] for listener in listeners]
    for listener in listeners:
        listener.close()
    return ports


def _write_private(path: Path, content: object) -> None:
    path.touch(mode=0o600)
    path.write_text(json.dumps(content))


class Cluster:
    def __init__(self, directory: Path) -> None:
        self.directory: Path = directory
        self.ports: dict[str, int] = dict(zip(NODES, _free_ports(len(NODES)), strict=True))
        self.processes: dict[str, subprocess.Popen[bytes]] = {}
        keys = {node: KeyPair.generate() for node in NODES}
        self.api_key: str = add_key_to_file(directory / "api-keys.json", "verifier", ["all"], None)
        _write_private(directory / "trusted.json", {node: pair.public_key for node, pair in keys.items()})
        for node, pair in keys.items():
            (directory / node).mkdir()
            _write_private(directory / node / "identity.json", {
                "node_id": node, "msp_id": f"{node}-msp",
                "signing_key": pair.private_key, "signing_public_key": pair.public_key,
            })
        self.validators: str = json.dumps({
            node: {
                "public_key": pair.public_key, "base_url": f"http://127.0.0.1:{self.ports[node]}",
                "transport_token": f"verify-{node}",
            }
            for node, pair in keys.items()
        })

    def start(self, node: str) -> None:
        home = self.directory / node
        environment = {name: value for name, value in os.environ.items() if not name.startswith("HRC_")}
        environment.update({
            "PYTHONPATH": str(ROOT),
            "HRC_ENV": "production",
            "HRC_AUTH_ENABLED": "true",
            "HRC_API_KEYS_FILE": str(self.directory / "api-keys.json"),
            "HRC_API_HOST": "127.0.0.1",
            "HRC_API_PORT": str(self.ports[node]),
            "HRC_VALIDATOR_IDENTITY": str(home / "identity.json"),
            "HRC_BLOCK_TRUSTED_KEYS_FILE": str(self.directory / "trusted.json"),
            "HRC_STORAGE_BACKEND": "sqlite",
            "HRC_DATABASE_URL": f"sqlite:///{home / 'ledger.db'}",
            "DATABASE_URL": f"sqlite:///{home / 'ledger.db'}",
            "HRC_MAINCHAIN_CONSENSUS": "proof_of_federation",
            "HRC_POF_VALIDATORS": self.validators,
            "HRC_CORS_ALLOW_ALL": "false",
        })
        with open(home / "server.log", "ab") as log:
            self.processes[node] = subprocess.Popen(
                [sys.executable, "-m", "hierachain"], cwd=home, env=environment, stdout=log, stderr=log,
            )

    def kill(self, node: str) -> None:
        process = self.processes.pop(node)
        process.kill()
        process.wait()

    def close(self) -> None:
        for process in self.processes.values():
            process.terminate()
        for process in self.processes.values():
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()

    def request(self, node: str, method: str, path: str) -> int:
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.ports[node]}{path}", method=method,
            data=b"" if method == "POST" else None, headers={"X-API-Key": self.api_key},
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status
        except urllib.error.HTTPError as exc:
            print(f"{node} {method} {path}: {exc.code} {exc.read().decode()[:300]}")
            return exc.code
        except OSError:
            return 0

    def create_chain(self, node: str, name: str) -> None:
        status = self.request(node, "POST", f"/api/ledger/chains/{name}/create?chain_type=generic")
        if status not in (200, 201):
            raise RuntimeError(f"{node} could not create {name}: HTTP {status}")

    def blocks(self, node: str) -> list[str]:
        with sqlite3.connect(f"file:{self.directory / node / 'ledger.db'}?mode=ro", uri=True) as connection:
            rows = connection.execute(
                "SELECT hash FROM blocks WHERE chain_name = 'MainChain' ORDER BY \"index\""
            ).fetchall()
        return [str(row[0]) for row in rows]

    def registered(self, node: str) -> set[str]:
        with sqlite3.connect(f"file:{self.directory / node / 'ledger.db'}?mode=ro", uri=True) as connection:
            rows = connection.execute(
                "SELECT e.entity_id FROM events e JOIN blocks b ON e.block_hash = b.hash"
                " WHERE b.chain_name = 'MainChain' AND e.event_type = 'sub_chain_registration'"
            ).fetchall()
        return {str(row[0]) for row in rows}

    def agree(self, nodes: Iterable[str], chains: set[str]) -> bool:
        members = list(nodes)
        return (
            all(chains <= self.registered(node) for node in members)
            and len({tuple(self.blocks(node)) for node in members}) == 1
        )


def _wait(what: str, ready: Callable[[], bool], seconds: float) -> None:
    started = time.monotonic()
    while not ready():
        if time.monotonic() - started > seconds:
            raise RuntimeError(f"Timed out after {seconds:.0f}s waiting for: {what}")
        time.sleep(0.5)
    print(f"{what}: {time.monotonic() - started:.1f}s", flush=True)


def _exercise(cluster: Cluster) -> None:
    for node in NODES:
        cluster.start(node)
    _wait("all nodes ready", lambda: all(
        cluster.request(node, "GET", "/api/ledger/ready") == 200 for node in NODES
    ), 60)
    chains: set[str] = set()
    for node in NODES:
        cluster.create_chain(node, f"before_{node}")
        chains.add(f"before_{node}")
    _wait("every node holds the same chain", lambda: cluster.agree(NODES, chains), 120)

    victim, *alive = NODES
    cluster.kill(victim)
    for node in alive:
        cluster.create_chain(node, f"without_{victim}_{node}")
        chains.add(f"without_{victim}_{node}")
    _wait(f"three nodes continue without {victim}", lambda: cluster.agree(alive, chains), 150)
    cluster.start(victim)
    _wait(f"{victim} caught up after its restart", lambda: cluster.agree(NODES, chains), 120)
    print(f"PASS: {len(cluster.blocks(NODES[0]))} identical MainChain blocks on {len(NODES)} nodes")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="hierachain-pof-") as directory:
        cluster = Cluster(Path(directory))
        try:
            _exercise(cluster)
        except Exception as exc:
            print(f"FAIL: {exc}", file=sys.stderr)
            for node in NODES:
                log = cluster.directory / node / "server.log"
                if log.exists():
                    print(f"--- {node}\n{log.read_text(errors='replace')[-3000:]}", file=sys.stderr)
            return 1
        finally:
            cluster.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
