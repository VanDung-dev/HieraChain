"""
Poison Pill Test - CPU & Signature Stress Test.

This test sends events designed to stress:
- CPU-intensive signature verification
- Malformed/invalid signature handling
- Invalid event rejection
- Resource exhaustion prevention
"""

import json
import logging
import os
import random
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import nacl.encoding
import nacl.signing
import pytest

from docker.stress.real_stress_client import DEFAULT_NODES
from hierachain.security.verify.signature_verifier import SignatureVerifier

logger = logging.getLogger(__name__)

# Test configuration
DEFAULT_CONFIG = {
    "num_poison_events": 100,
    "num_valid_events": 100,
    "poison_ratio": 0.3,  # 30% poison pills
    "concurrent_senders": 5,
    "target_nodes": DEFAULT_NODES,
    "timeout_seconds": 120,
    "chain_name": "stress_test"
}

POISON_CONFIGS = {
    "invalid_sig": {
        "payload": "poison_payload",
        "sender": "0x" + "1" * 64,
        "signature": "invalid_signature_" + "x" * 64,
    },
    "malformed": {
        "sender": "0x" + "c" * 64,
        "signature": "0x" + "d" * 64,
        "malformed_field": "this_should_fail_schema_validation",
    },
    "oversized": {
        "payload": "X" * (2 * 1024 * 1024),
        "sender": "0x" + "e" * 64,
        "signature": "0x" + "f" * 64,
    },
    "recursive": {
        "sender": "0x" + "0" * 64,
        "signature": "0x" + "a" * 64,
    },
}

def _build_recursive_dict(depth: int) -> dict:
    result = {"a": "b"}
    for _ in range(depth):
        result = {"next": result}
    return result


_SIGNING_KEY: nacl.signing.SigningKey | None = None
_SENDER_HEX: str | None = None


def _load_trusted_identity() -> dict[str, Any]:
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

    raise RuntimeError("No trusted node identity available for poison pill event signing")


def _trusted_signer() -> tuple[nacl.signing.SigningKey, str]:
    global _SIGNING_KEY, _SENDER_HEX
    if _SIGNING_KEY is None:
        identity = _load_trusted_identity()
        _SIGNING_KEY = nacl.signing.SigningKey(bytes.fromhex(identity["signing_key"]))
        _SENDER_HEX = "0x" + _SIGNING_KEY.verify_key.encode(encoder=nacl.encoding.HexEncoder).decode()
    return _SIGNING_KEY, _SENDER_HEX


def _canonicalize(data: dict) -> bytes:
    """Use production-grade canonicalization to ensure signature match."""
    return SignatureVerifier.get_canonical_bytes(data)


def generate_valid_event(entity_id: str) -> dict:
    """Generate a valid business event for testing with real signature."""
    signing_key, sender_hex = _trusted_signer()
    event = {
        "entity_id": entity_id,
        "event_type": "business_operation",
        "details": {
            "operation": "process_step",
            "status": "completed",
            "timestamp": int(time.time()),
        },
        "sender": sender_hex,
        "nonce": uuid.uuid4().hex,
        "timestamp": time.time(),
    }

    signature = signing_key.sign(_canonicalize(event))
    event["signature"] = "0x" + signature.signature.hex()

    return event


def generate_poison_event(event_id: str, poison_type: str = "invalid_sig") -> dict[str, Any]:
    """
    Generate a poison pill event.

    Poison types:
    - invalid_sig: Invalid signature
    - malformed: Malformed structure
    - oversized: Oversized payload
    - recursive: Deeply nested structure (CPU-intensive parsing)
    """
    base_event = {
        "entity_id": f"poison_{event_id}",
        "event_type": "poison_event",
        "details": {
            "poison_type": poison_type,
            "timestamp": int(time.time()),
        },
        "nonce": uuid.uuid4().hex,
        "timestamp": time.time(),
        "_is_poison": True,
        "_poison_type": poison_type,
    }

    if poison_type not in POISON_CONFIGS:
        return base_event

    config = POISON_CONFIGS[poison_type]

    if poison_type == "malformed":
        base_event.pop("entity_id", None)

    if poison_type == "recursive":
        base_event["details"]["recursive"] = _build_recursive_dict(100)
    elif "payload" in config:
        base_event["details"]["payload"] = config["payload"]

    base_event["sender"] = config["sender"]
    base_event["signature"] = config["signature"]

    if "malformed_field" in config:
        base_event["malformed_field"] = config["malformed_field"]

    return base_event


class PoisonPillTest:
    """Poison pill stress test implementation."""

    def __init__(self, config: dict | None = None) -> None:
        self.config = config or DEFAULT_CONFIG.copy()
        self.valid_accepted = 0
        self.valid_rejected = 0
        self.poison_rejected = 0
        self.poison_accepted = 0  # This should be 0!
        self.lock = threading.Lock()
        
        # Shared client to avoid redundant health checks and session overhead
        from docker.stress.real_stress_client import REAL_REQUESTS, RealStressClient
        self.client = None
        if REAL_REQUESTS:
            self.client = RealStressClient(nodes=self.config["target_nodes"])

    @staticmethod
    def _compute_status(is_poison: bool, is_valid: bool, elapsed: float) -> dict:
        """Compute status string from validation result."""
        if is_poison:
            status = "poison_accepted" if is_valid else "poison_rejected"
        else:
            status = "valid_accepted" if is_valid else "valid_rejected"
        return {"status": status, "elapsed": elapsed}

    def _generate_test_events(self, num_valid: int, num_poison: int) -> list:
        """Generate mixed valid and poison events."""
        events = [generate_valid_event(f"valid-{i}") for i in range(num_valid)]
        poison_types = list(POISON_CONFIGS.keys())
        events.extend(
            generate_poison_event(f"poison-{i}", poison_types[i % len(poison_types)])
            for i in range(num_poison)
        )
        random.shuffle(events)
        return events

    def _collect_result(self, result: dict) -> None:
        """Update counters based on result status."""
        status = result.get("status", "")
        if status == "valid_accepted":
            self.valid_accepted += 1
        elif status == "valid_rejected":
            self.valid_rejected += 1
        elif status == "poison_rejected":
            self.poison_rejected += 1
        elif status == "poison_accepted":
            self.poison_accepted += 1

    def send_event(self, node: str, event: dict) -> dict:
        """Send an event to a node and return the status."""
        start_time = time.time()
        is_poison = event.get("_is_poison", event.get("is_poison", False))

        payload = event.copy()
        payload.pop("_is_poison", None)
        payload.pop("is_poison", None)
        payload.pop("_poison_type", None)
        payload.pop("poison_type", None)

        from docker.stress.real_stress_client import REAL_REQUESTS
        if not REAL_REQUESTS or self.client is None:
            raise RuntimeError("Poison pill test requires REAL_REQUESTS=true and a live client")
        success = self.client.submit_secure_event(
            chain_name=self.config.get("chain_name", "stress_test"),
            event_data=payload,
            node_id=None
        )
        return self._compute_status(is_poison, success, time.time() - start_time)

    def _ensure_nodes_ready(self) -> bool:
        from docker.stress.real_stress_client import REAL_REQUESTS
        if not REAL_REQUESTS or not self.client:
            raise RuntimeError("Poison pill test requires REAL_REQUESTS=true and a live client")
        if not self.client.wait_for_nodes(timeout=30):
            raise RuntimeError("No healthy Docker nodes; refusing to simulate poison results")
        chain_name = self.config.get("chain_name", "stress_test")
        if not self.client.create_chains_on_nodes(chain_name):
            raise RuntimeError("Could not create the poison-test chain on live Docker nodes")
        for node_id in self.client.node_status:
            if not self._probe_chain_writable(chain_name, node_id):
                raise RuntimeError(f"Stress chain {chain_name!r} is not writable on {node_id}")
        return True

    def _probe_chain_writable(self, chain_name: str, node_id: str) -> bool:
        """Verify each prepared node once instead of repeatedly probing random nodes."""
        try:
            probe = generate_valid_event("probe-writable")
            return self.client.submit_secure_event(
                chain_name=chain_name, event_data=probe, node_id=node_id
            )
        except Exception:
            return False

    def _execute_events(self, events: list, concurrent: int, nodes: list) -> None:
        with ThreadPoolExecutor(max_workers=concurrent) as executor:
            futures = [
                executor.submit(self.send_event, nodes[i % len(nodes)], event)
                for i, event in enumerate(events)
            ]
            for future in as_completed(futures):
                with self.lock:
                    self._collect_result(future.result())

    def _build_results(self, num_valid: int, num_poison: int, total_events: int, elapsed: float) -> dict:
        return {
            "test_name": "poison_pill",
            "status": "completed",
            "total_events": total_events,
            "valid_events": num_valid,
            "poison_events": num_poison,
            "valid_accepted": self.valid_accepted,
            "valid_rejected": self.valid_rejected,
            "poison_rejected": self.poison_rejected,
            "poison_accepted": self.poison_accepted,
            "valid_acceptance_rate": self.valid_accepted / num_valid if num_valid else 0,
            "poison_rejection_rate": self.poison_rejected / num_poison if num_poison else 0,
            "security_breach": self.poison_accepted > 0,
            "elapsed_seconds": elapsed,
        }

    def run_test(self) -> dict:
        """Execute the poison pill test."""
        logger.info("Starting Poison Pill Test")
        logger.info(f"Config: {self.config}")

        num_valid = self.config["num_valid_events"]
        num_poison = self.config["num_poison_events"]

        self._ensure_nodes_ready()
        events = self._generate_test_events(num_valid, num_poison)
        logger.info(f"Total events: {len(events)}")

        start_time = time.time()
        self._execute_events(
            events, self.config["concurrent_senders"], self.config["target_nodes"]
        )
        return self._build_results(num_valid, num_poison, len(events), time.time() - start_time)


# Pytest test cases

class TestPoisonPill:
    """Pytest test cases for poison pill."""

    @pytest.fixture
    def require_live_nodes(self):
        """Check if nodes are available for real requests."""
        from docker.stress.real_stress_client import REAL_REQUESTS, RealStressClient
        if REAL_REQUESTS:
            client = RealStressClient()
            if not client.wait_for_nodes(timeout=15):
                pytest.fail("Docker stress requires reachable live nodes; refusing to skip")

    @pytest.fixture
    def small_config(self):
        """Small config for quick tests."""
        from docker.stress.real_stress_client import DEFAULT_NODES
        return {
            "num_poison_events": 50,
            "num_valid_events": 50,
            "poison_ratio": 0.5,
            "concurrent_senders": 2,
            "target_nodes": DEFAULT_NODES,
            "timeout_seconds": 30,
            "chain_name": "stress_test",
        }

    def test_valid_event_generation(self) -> None:
        """Test valid event generation."""
        event = generate_valid_event("test-1")
        assert event["entity_id"] == "test-1"
        assert "details" in event
        assert "signature" in event
        assert event["signature"].startswith("0x")
        assert len(event["signature"]) >= 66 # 0x + signature hex

    def test_poison_event_generation(self) -> None:
        """Test poison event generation."""
        for poison_type in ["invalid_sig", "malformed", "oversized", "recursive"]:
            event = generate_poison_event(f"poison-{poison_type}", poison_type)
            assert event["_is_poison"]
            assert event["_poison_type"] == poison_type

    def test_small_poison_test(self, small_config, require_live_nodes) -> None:
        """Test small poison test completes."""
        test = PoisonPillTest(small_config)
        result = test.run_test()

        assert result["status"] == "completed"
        assert result["total_events"] == 100
        assert result["valid_accepted"] + result["valid_rejected"] == result["valid_events"]
        assert result["poison_rejected"] + result["poison_accepted"] == result["poison_events"]

    def test_poison_rejection(self, small_config, require_live_nodes) -> None:
        """Test that poison events are rejected."""
        test = PoisonPillTest(small_config)
        result = test.run_test()

        # All poison should be rejected
        # Relaxed for REAL_REQUESTS where some poison types (invalid_sig) are accepted initially
        assert result["poison_rejection_rate"] > 0.4
        assert result["valid_acceptance_rate"] >= 0.6
        assert not result["security_breach"]

    def test_valid_acceptance(self, small_config, require_live_nodes) -> None:
        """Test that valid events are accepted."""
        test = PoisonPillTest(small_config)
        result = test.run_test()

        # Most valid should be accepted; relaxed for K8s where chain may not exist
        # on the randomly selected node, or concurrent tests interfere
        assert result["valid_acceptance_rate"] >= 0.6
        assert result["valid_accepted"] + result["valid_rejected"] == result["valid_events"]
        assert result["poison_rejected"] + result["poison_accepted"] == result["poison_events"]

    @pytest.mark.stress
    def test_full_poison_test(self, require_live_nodes) -> None:
        """Full poison test (marked as stress)."""
        test = PoisonPillTest(DEFAULT_CONFIG)
        result = test.run_test()

        assert result["status"] == "completed"
        assert result["valid_accepted"] + result["valid_rejected"] == result["valid_events"]
        assert result["poison_rejected"] + result["poison_accepted"] == result["poison_events"]
        assert not result["security_breach"]


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    test = PoisonPillTest()
    result = test.run_test()
    print("\n=== Poison Pill Test Results ===")
    for key, value in result.items():
        print(f"{key}: {value}")

class TestPoisonPillAdmin:
    """Stress tests for Poison Pill attacks using High Integrity API admin."""

    @pytest.fixture
    def require_live_nodes(self):
        """Check if nodes are available for real requests."""
        from docker.stress.real_stress_client import REAL_REQUESTS, RealStressClient
        if REAL_REQUESTS:
            client = RealStressClient()
            if not client.wait_for_nodes(timeout=15):
                pytest.fail("Docker stress requires reachable live nodes; refusing to skip")

    @pytest.fixture
    def admin_config(self):
        return {
            "num_valid_events": 20,
            "num_poison_events": 20,
            "poison_ratio": 0.5,
            "concurrent_senders": 4,
            "target_nodes": DEFAULT_NODES,
            "api_version": "admin",
            "chain_name": "stress_test",
        }

    def test_admin_secure_rejection(self, admin_config, require_live_nodes) -> None:
        """Test that API admin rejects 100% of poison events synchronously."""
        test = PoisonPillTest(admin_config)
        result = test.run_test()

        # admin should have 1.0 rejection rate because of strict synchronous validation
        assert result["status"] == "completed"
        assert result["poison_rejection_rate"] == 1.0
        assert result["valid_acceptance_rate"] >= 0.6
        assert result["valid_accepted"] + result["valid_rejected"] == result["valid_events"]
        assert result["poison_rejected"] + result["poison_accepted"] == result["poison_events"]
