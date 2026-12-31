"""
Real Stress Test Client.

Sends actual HTTP requests to HieraChain nodes for stress testing.
This replaces the simulation-based tests with real network requests.
"""

import hashlib
import json
import logging
import os
import random
import subprocess
import threading
import time
from _thread import LockType
from collections.abc import Iterable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

import nacl.encoding
import nacl.signing
import requests
import requests.exceptions
from requests.adapters import HTTPAdapter
from urllib3.util import Timeout

from docker.scripts.generate_node_identities import validate_hospital_api_keys
from hierachain.config.serialization import JSONValue
from hierachain.security.verify.signature_verifier import SignatureVerifier

logger = logging.getLogger(__name__)

# Configuration from environment or defaults
# Use port 2661 which is the default API_PORT from settings.py
DEFAULT_NODES = os.getenv(
    "TARGET_NODES",
    "node1:2661,node2:2661,node3:2661,node4:2661"
).split(",")

TEST_DURATION = int(os.getenv("TEST_DURATION", "60"))
REAL_REQUESTS = os.getenv("REAL_REQUESTS", "true").lower() == "true"

# Default chain name for stress testing
DEFAULT_CHAIN_NAME = os.getenv("STRESS_CHAIN_NAME", "stress_test")

# Stress-generated events must be signed by a node identity trusted by production nodes.
_STRESS_SIGNING_KEY: nacl.signing.SigningKey | None = None
STRESS_SENDER_HEX: str | None = None


def get_test_key(user_id: str) -> str:
    path = os.getenv("HRC_API_KEYS_FILE")
    if not path:
        return ""
    try:
        records: object = json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        raise RuntimeError("Cannot read the stress API-key fixture") from exc
    if not isinstance(records, dict):
        raise RuntimeError("Stress API-key fixture must contain a JSON object")
    matches: list[str] = []
    for key, metadata in records.items():
        if not isinstance(key, str) or not isinstance(metadata, dict):
            raise RuntimeError("Stress API-key fixture must map keys to user records")
        if metadata.get("user_id") == user_id:
            matches.append(key)
    if len(matches) > 1:
        raise RuntimeError(f"Expected one stress key for {user_id}")
    return matches[0] if matches else ""


def get_auth_headers() -> dict[str, str]:
    """Use the same configured credential for HTTP and WebSocket stress clients."""
    api_key = os.getenv("HRC_API_KEY", "").strip() or get_test_key("stress-platform")
    return {os.getenv("HRC_API_KEY_NAME", "X-API-Key"): api_key} if api_key.strip() else {}


@dataclass
class NodeStatus:
    """Status of a HieraChain node."""
    node_id: str
    url: str
    is_healthy: bool = False
    response_times: list[float] = field(default_factory=list)
    success_count: int = 0
    error_count: int = 0
    last_error: str = ""


@dataclass
class StressTestResult:
    """Results from stress test."""
    total_requests: int = 0
    successful_requests: int = 0
    failed_requests: int = 0
    avg_response_time: float = 0.0
    events_submitted: int = 0
    events_confirmed: int = 0
    nodes: dict[str, NodeStatus] = field(default_factory=dict)


def _canonicalize_for_signing(data: Mapping[str, object]) -> bytes:
    return SignatureVerifier.get_canonical_bytes(data)


def _load_trusted_identity() -> dict[str, object]:
    override = os.getenv("HRC_STRESS_SIGNING_IDENTITY")
    if override:
        with open(override, encoding="utf-8") as handle:
            return json.load(handle)

    if os.getenv("K8S_NAMESPACE"):
        result = subprocess.run(
            [
                "kubectl", "exec", "-n", os.environ["K8S_NAMESPACE"],
                "hierachain-node-0", "--",
                "cat", "/app/config/identity/identity.json",
            ],
            capture_output=True, text=True, timeout=15, check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            return json.loads(result.stdout)
    else:
        try:
            from docker.stress.docker_helper import run_docker_exec
            output, error = run_docker_exec(
                "hierachain-node1", ["cat", "/app/config/identity/identity.json"]
            )
        except Exception as exc:
            output, error = "", str(exc)
        if not error and output.strip():
            return json.loads(output)

    local_path = Path(__file__).resolve().parents[2] / "docker" / "nodes" / "node1" / "identity.json"
    if local_path.is_file():
        with local_path.open(encoding="utf-8") as handle:
            return json.load(handle)

    raise RuntimeError("No trusted node identity available for stress event signing")


def _get_stress_signer() -> tuple[nacl.signing.SigningKey, str]:
    global _STRESS_SIGNING_KEY, STRESS_SENDER_HEX
    if _STRESS_SIGNING_KEY is None or STRESS_SENDER_HEX is None:
        identity = _load_trusted_identity()
        signing_key = nacl.signing.SigningKey(bytes.fromhex(str(identity["signing_key"])))
        _STRESS_SIGNING_KEY = signing_key
        STRESS_SENDER_HEX = "0x" + signing_key.verify_key.encode(encoder=nacl.encoding.HexEncoder).decode()
    return _STRESS_SIGNING_KEY, STRESS_SENDER_HEX


def sign_event(event: dict[str, object]) -> dict[str, object]:
    event.pop("signature", None)
    signing_key, _ = _get_stress_signer()
    signature = signing_key.sign(_canonicalize_for_signing(event))
    event["signature"] = "0x" + signature.signature.hex()
    return event


def generate_event() -> dict[str, object]:
    """Generate a valid event for submission matching EventRequest schema."""
    event_id = hashlib.sha256(
        f"{time.time()}-{random.random()}".encode()
    ).hexdigest()[:16]
    _, sender_hex = _get_stress_signer()

    event: dict[str, object] = {
        "entity_id": f"stress_entity_{event_id}",
        "event_type": "stress_test",
        "details": {
            "data": f"stress_test_data_{random.randint(1, 10000)}",
            "size": random.randint(100, 1000),
            "timestamp": time.time(),
        },
        "sender": sender_hex,
    }
    return sign_event(event)


def _collect_worker_results(futures: Iterable[Future[int]]) -> None:
    """Collect results from all worker futures.

    Args:
        futures: List of futures from thread pool.
    """
    for future in as_completed(futures):
        future.result()


class RealStressClient:
    """Client for real stress testing against HieraChain nodes."""

    def __init__(
        self,
        nodes: list[str] | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.nodes: list[str] = nodes or DEFAULT_NODES
        self.timeout: float = timeout
        self.node_status: dict[str, NodeStatus] = {}
        self.lock: LockType = threading.Lock()
        self.results: StressTestResult = StressTestResult()
        self.session: requests.Session = requests.Session()
        
        # Each attempt must fit its request budget and expose actual cluster failures.
        adapter = HTTPAdapter(pool_connections=150, pool_maxsize=150, max_retries=0)
        self.session.mount("http://", adapter)
        self.session.mount("https://", adapter)

        # Set default headers
        self.session.headers.update({
            "User-Agent": "HieraChain-Stress-Tester/1.0",
            "Content-Type": "application/json",
        })
        
        self.session.headers.update(get_auth_headers())

        # Initialize node status — exclude gateway (port 80, non-API)
        for node in self.nodes:
            parts = node.split(":")
            port = int(parts[1]) if len(parts) > 1 else 2661
            if port == 80:
                continue
            node_id: str = parts[0]
            pod_name = node_id.split(".", 1)[0]
            if pod_name.startswith("hierachain-node-") and pod_name.removeprefix("hierachain-node-").isdigit():
                node_id = f"node{int(pod_name.removeprefix('hierachain-node-')) + 1}"
            url = f"http://{node}"
            self.node_status[node_id] = NodeStatus(node_id=node_id, url=url)

    def preflight_auth(self) -> None:
        """Abort before load or chaos if a node rejects the configured credential."""
        if not get_auth_headers():
            raise RuntimeError("Set HRC_API_KEY or provision stress-platform before sending requests")
        try:
            for node_id, status in self.node_status.items():
                response = self.session.get(f"{status.url}/api/ledger/chains", timeout=self.timeout)
                if response.status_code != 200:
                    raise RuntimeError(
                        f"Authentication preflight failed on {node_id}: HTTP {response.status_code}; "
                        "check key permissions and active lockout before retrying"
                    )
            self._preflight_chain_management()
        except requests.RequestException as exc:
            raise RuntimeError("Authentication preflight could not reach all configured nodes") from exc
        finally:
            self.session.close()

    def _preflight_chain_management(self) -> None:
        """Fail fast if the configured key cannot create chains required by stress tests."""
        probe_chain = "__hrc_stress_preflight__"
        for node_id, status in self.node_status.items():
            response = self.session.post(
                f"{status.url}/api/ledger/chains/{probe_chain}/create",
                params={"chain_type": "generic"},
                timeout=self.timeout,
                headers={"Connection": "close"},
            )
            if response.status_code in (200, 201):
                continue
            if response.status_code == 403:
                raise RuntimeError(
                    f"Chain-management preflight failed on {node_id}: HTTP 403; "
                    "the configured key needs chains, chains:manage, events, and proofs permissions"
                )
            raise RuntimeError(
                f"Chain-management preflight failed on {node_id}: HTTP {response.status_code}; "
                "check key permissions before running stress tests"
            )

    def preflight_hospital_auth(self) -> None:
        path = os.getenv("HRC_API_KEYS_FILE")
        if not path:
            raise RuntimeError("Mount the hospital test API-key fixture in the stress runner")
        keys = validate_hospital_api_keys(Path(path), os.getenv("HRC_API_KEY", "").strip())
        issuer = self.node_status["node1"].url
        header = os.getenv("HRC_API_KEY_NAME", "X-API-Key")
        try:
            for user, key in keys.items():
                response = self.session.get(
                    f"{issuer}/api/ledger/chains", headers={header: key}, timeout=self.timeout,
                )
                if response.status_code != 200:
                    raise RuntimeError(
                        f"Issuer rejected {user}: HTTP {response.status_code}. "
                        "If the fixture changed, recreate the API containers or roll out the StatefulSet."
                    )
        except requests.RequestException as exc:
            raise RuntimeError("Issuer is unreachable during hospital credential preflight") from exc
        finally:
            self.session.close()

    def check_health(self, node_id: str, timeout: float | None = None) -> bool:
        """Require recovered hierarchy and active orderers before sending load."""
        status = self.node_status.get(node_id)
        if not status:
            return False

        status.is_healthy = False
        try:
            response = self.session.get(
                f"{status.url}/api/ledger/ready",
                timeout=self.timeout if timeout is None else Timeout(total=timeout),
            )
            status.is_healthy = response.status_code == 200
            if not status.is_healthy:
                status.last_error = f"Readiness HTTP {response.status_code}: {response.text[:100]}"
        except requests.RequestException as exc:
            status.last_error = str(exc)
        return status.is_healthy

    def check_all_nodes(self) -> dict[str, bool]:
        """Check health of all nodes."""
        _results = {}
        for node_id in self.node_status:
            _results[node_id] = self.check_health(node_id)
        return _results

    @staticmethod
    def _parse_chain_list(data: object) -> list[object]:
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            chains = data.get("chains", data.get("data", []))
            return chains if isinstance(chains, list) else []
        return []

    def _do_submit_event(
        self, status: NodeStatus, chain_name: str, event: dict[str, object], timeout: float | None = None,
    ) -> bool:
        start = time.time()
        response = self.session.post(
            f"{status.url}/api/ledger/chains/{chain_name}/events",
            json=event,
            timeout=self.timeout if timeout is None else Timeout(total=timeout),
        )
        elapsed = time.time() - start
        with self.lock:
            status.response_times.append(elapsed)
            if response.status_code in (200, 201, 202):
                status.success_count += 1
                self.results.successful_requests += 1
                self.results.events_submitted += 1
                return True
            status.error_count += 1
            status.last_error = f"HTTP {response.status_code}: {response.text[:200]}"
            self.results.failed_requests += 1
            logger.error("Event submit failed on %s: HTTP %s %s", status.node_id, response.status_code, response.text[:200])
            return False

    def wait_for_nodes(self, timeout: float = 30.0, min_healthy: int | None = None) -> bool:
        """
        Wait for nodes to become healthy.
        
        Args:
            timeout: Maximum time to wait in seconds.
            min_healthy: Minimum number of healthy nodes required. 
                         If None, requires all nodes to be healthy.
        """
        if min_healthy is None:
            min_healthy = len(self.node_status)
            
        logger.info("Waiting for %d/%d nodes to be healthy (timeout=%ds)...",
                   min_healthy, len(self.node_status), timeout)

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            healthy: int = 0
            for status in self.node_status.values():
                status.is_healthy = False
            for node_id in self.node_status:
                remaining: float = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if self.check_health(node_id, timeout=min(3.0, self.timeout, remaining)):
                    healthy += 1
            if healthy >= min_healthy:
                logger.info("Cluster ready: %d nodes healthy", healthy)
                return True
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(2.0, remaining))

        return False

    def submit_event(
        self,
        node_id: str,
        event: dict[str, object],
        chain_name: str = DEFAULT_CHAIN_NAME,
        timeout: float | None = None,
    ) -> bool:
        """Submit an event to a node's chain."""
        status = self.node_status.get(node_id)
        if not status:
            return False

        try:
            return self._do_submit_event(status, chain_name, event, timeout)
        except requests.RequestException as e:
            if timeout is None and isinstance(e, requests.exceptions.ConnectionError):
                try:
                    return self._do_submit_event(status, chain_name, event)
                except requests.RequestException:
                    pass
            with self.lock:
                status.error_count += 1
                status.last_error = str(e)[:200]
                self.results.failed_requests += 1
            logger.error("Event submit exception on %s: %s", node_id, str(e)[:200])
            return False

    def submit_secure_event(
        self,
        chain_name: str = DEFAULT_CHAIN_NAME,
        event_data: dict[str, object] | None = None,
        node_id: str | None = None
    ) -> bool:
        """
        Submit a high-integrity secure event (API admin).
        """
        if not node_id:
            node_id = self._select_random_healthy_node()
            
        status = self.node_status.get(node_id)
        if not status:
            return False
            
        url = f"{status.url}/api/admin/chains/{chain_name}/secure-events"
        
        with self.lock:
            self.results.total_requests += 1

        try:
            response = self.session.post(
                url,
                json=event_data,
                timeout=30
            )
            
            with self.lock:
                if response.status_code in (200, 201, 202):
                    status.success_count += 1
                    self.results.successful_requests += 1
                    self.results.events_submitted += 1
                    return True
                else:
                    status.error_count += 1
                    error_msg = f"HTTP {response.status_code}: {response.text[:200]}"
                    status.last_error = error_msg
                    self.results.failed_requests += 1
                    # Log failure for debugging 0% acceptance
                    logger.error(f"Secure event FAILED on {node_id}: {error_msg}")
                    return False
                    
        except requests.RequestException as e:
            with self.lock:
                status.error_count += 1
                status.last_error = str(e)
                self.results.failed_requests += 1
            logger.error(f"Secure event EXCEPTION on {node_id}: {e}")
            return False

    def get_chain_status(self, node_id: str) -> JSONValue:
        """Get blockchain status from a node."""
        status = self.node_status.get(node_id)
        if not status:
            return None

        try:
            # Use correct API endpoint: GET /api/ledger/chains
            response = self.session.get(
                f"{status.url}/api/ledger/chains",
                timeout=self.timeout,
            )
            if response.status_code == 200:
                return cast(JSONValue, response.json())
        except requests.RequestException:
            pass
        return None

    def create_chain(self, node_id: str, chain_name: str = DEFAULT_CHAIN_NAME) -> bool:
        """Create a chain on a node for stress testing."""
        status = self.node_status.get(node_id)
        if not status:
            return False

        try:
            response = self.session.post(
                f"{status.url}/api/ledger/chains/{chain_name}/create",
                params={"chain_type": "generic"},
                timeout=self.timeout,
                headers={"Connection": "close"}
            )
            if response.status_code in (200, 201):
                return True
            
            logger.warning(f"Create chain failed on {node_id}: {response.status_code} {response.text[:200]}")
            return False
        except requests.RequestException as e:
            # In K8s with ephemeral pods, a ConnectionError means the pod cycled.
            # Don't assume chain exists — we'll verify it below.
            if isinstance(e, (requests.Timeout, requests.exceptions.ConnectionError)):
                logger.info(
                    "Chain creation %s on %s — pod may have cycled",
                    type(e).__name__, node_id
                )
                return False
            logger.warning(f"Create chain connection error on {node_id}: {e}")
            return False

    def verify_chain_exists(self, node_id: str, chain_name: str = DEFAULT_CHAIN_NAME) -> bool:
        """Verify that a chain exists on a node by querying the chain list."""
        status = self.node_status.get(node_id)
        if not status:
            return False

        try:
            response = self.session.get(f"{status.url}/api/ledger/chains", timeout=self.timeout)
            if response.status_code != 200:
                return False

            chains = self._parse_chain_list(response.json())
            found = any(
                isinstance(c, dict) and c.get("name") == chain_name
                for c in chains
            )
            logger.info(
                "Chain '%s' %s on %s (found %d chains)",
                chain_name, "verified" if found else "NOT found",
                node_id, len(chains),
            )
            return found

        except (requests.RequestException, ValueError, TypeError) as e:
            logger.debug("Chain verification request failed on %s: %s", node_id, e)
            return False

    def wait_for_chain(
        self,
        node_id: str,
        chain_name: str = DEFAULT_CHAIN_NAME,
        timeout: float = 60.0,
    ) -> bool:
        deadline = time.monotonic() + timeout
        while True:
            if self.verify_chain_exists(node_id, chain_name):
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(1.0, remaining))

    def run_flood_test(
        self,
        duration: float = 30.0,
        events_per_second: int = 10,
        workers: int = 4,
    ) -> StressTestResult:
        """
        Run flood test - send many events in parallel.

        Args:
            duration: Test duration in seconds.
            events_per_second: Target events per second.
            workers: Number of parallel workers.

        Returns:
            StressTestResult with metrics.
        """
        logger.info(
            "Starting flood test: duration=%ss, eps=%s, workers=%s",
            duration, events_per_second, workers
        )

        self.results = StressTestResult()
        start_time = time.time()
        event_interval = 1.0 / events_per_second

        # Run with thread pool
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [
                executor.submit(self._send_events_worker, start_time, duration, event_interval, workers)
                for _ in range(workers)
            ]
            _collect_worker_results(futures)

        # Calculate averages
        self._calculate_response_times()

        return self.results

    def _send_events_worker(
        self,
        start_time: float,
        duration: float,
        event_interval: float,
        workers: int,
    ) -> int:
        """Worker function to send events during flood test.
        
        Args:
            start_time: Test start time.
            duration: Test duration in seconds.
            event_interval: Interval between events.
            workers: Number of parallel workers.
            
        Returns:
            Number of events sent.
        """
        local_count: int = 0
        while time.time() - start_time < duration:
            node_id = self._select_random_healthy_node()
            if not node_id:
                time.sleep(0.1)
                continue

            event = generate_event()
            self.submit_event(node_id, event)
            local_count += 1

            with self.lock:
                self.results.total_requests += 1

            time.sleep(event_interval / workers)

        return local_count

    def _select_random_healthy_node(self) -> str | None:
        """Select a random healthy node for sending events.
        
        Returns:
            Node ID if healthy node exists, None otherwise.
        """
        healthy = [
            nid for nid, s in self.node_status.items()
            if s.is_healthy
        ]
        if not healthy:
            return None
        return random.choice(healthy)

    def _calculate_response_times(self) -> None:
        """Calculate average response times from all nodes."""
        all_times = []
        for status in self.node_status.values():
            all_times.extend(status.response_times)
            self.results.nodes[status.node_id] = status

        if all_times:
            self.results.avg_response_time = sum(all_times) / len(all_times)

    def print_results(self) -> None:
        """Print test results summary."""
        print("\n" + "=" * 60)
        print("  STRESS TEST RESULTS")
        print("=" * 60)
        print(f"Total Requests:     {self.results.total_requests}")
        print(f"Successful:         {self.results.successful_requests}")
        print(f"Failed:             {self.results.failed_requests}")
        print(f"Avg Response Time:  {self.results.avg_response_time*1000:.2f}ms")
        print()
        print("--- Node Status ---")
        for node_id, status in self.node_status.items():
            health = "✅" if status.is_healthy else "❌"
            print(f"  {health} {node_id}:")
            print(f"      Success: {status.success_count}")
            print(f"      Errors:  {status.error_count}")
            if status.response_times:
                avg = sum(status.response_times) / len(status.response_times)
                print(f"      Avg RT:  {avg*1000:.2f}ms")
            if status.last_error:
                print(f"      Error:   {status.last_error}")
        print("=" * 60)


    def create_chains_on_nodes(self, chain_name: str = DEFAULT_CHAIN_NAME) -> bool:
        """Create stress test chain on all nodes.
        
        Returns:
            True only if the chain is available on every configured node.
        """
        if not self.node_status:
            return False
        for node_id in self.node_status:
            if not self._try_create_chain_on_node(node_id, chain_name):
                return False
        return True
    
    def _try_create_chain_on_node(self, node_id: str, chain_name: str = DEFAULT_CHAIN_NAME) -> bool:
        """Verify once after an ambiguous creation failure; do not hide unavailable nodes."""
        return self.create_chain(node_id, chain_name) or self.verify_chain_exists(node_id, chain_name)


def run_real_stress_test(
    duration: int = TEST_DURATION,
    events_per_second: int = 20,
    workers: int = 4,
) -> StressTestResult:
    """
    Run real stress test against HieraChain nodes.

    Args:
        duration: Test duration in seconds.
        events_per_second: Target events per second.
        workers: Number of parallel workers.

    Returns:
        StressTestResult with metrics.
    """
    client = RealStressClient()

    # Wait for nodes to be healthy
    logger.info("Waiting for nodes to become healthy...")
    if not client.wait_for_nodes(timeout=60):
        raise RuntimeError("Real stress test requires all configured nodes to be healthy")

    # Check if any nodes are healthy - if not, skip the test
    healthy_nodes = [nid for nid, status in client.node_status.items() if status.is_healthy]
    if not healthy_nodes:
        raise RuntimeError("Real stress test found no healthy nodes")

    # Create chain on healthy nodes for stress testing
    logger.info("Creating stress test chain on healthy nodes...")
    if not client.create_chains_on_nodes():
        raise RuntimeError("Could not create or verify the stress test chain on live nodes")

    # Run test
    _results = client.run_flood_test(
        duration=duration,
        events_per_second=events_per_second,
        workers=workers,
    )
    if _results.total_requests == 0:
        raise RuntimeError("Real stress test generated no live event requests")
    if _results.successful_requests + _results.failed_requests != _results.total_requests:
        raise RuntimeError("Real stress test request counters do not reconcile")

    client.print_results()
    return _results


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    )

    results = run_real_stress_test(
        duration=30,
        events_per_second=10,
        workers=4,
    )

    print(f"\nTest completed: {results.successful_requests}/{results.total_requests} successful")
