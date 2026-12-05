"""
Tsunami Flood Test - Queue & Flush Stress Test.

This test floods the event pool with massive amounts of events to test:
- Queue handling under extreme load
- Emergency flush mechanism
- Memory management and RAM limits
- Lockdown triggering and recovery
"""

import logging
import math
import os
import random
import string
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import pytest
from urllib3.util import Retry

from docker.stress.real_stress_client import DEFAULT_NODES, generate_event, sign_event

logger = logging.getLogger(__name__)

# Test configuration loaded dynamically (supports Docker Compose configuration)
DEFAULT_CONFIG = {
    "num_events": int(os.getenv("STRESS_NUM_EVENTS", "5000")),
    "batch_size": int(os.getenv("STRESS_BATCH_SIZE", "100")),
    "event_size_bytes": int(os.getenv("STRESS_EVENT_SIZE", "1024")),
    "concurrent_senders": int(os.getenv("STRESS_CONCURRENT_SENDERS", "10")),
    "target_nodes": DEFAULT_NODES,
    "timeout_seconds": int(os.getenv("STRESS_TIMEOUT", "120")),
}


def generate_random_event(size_bytes: int = 1024) -> dict[str, Any]:
    """Generate a random event with specified payload size."""
    payload = ''.join(random.choices(string.ascii_letters + string.digits, k=size_bytes))
    event = generate_event()
    event["entity_id"] = f"evt-{random.randint(100000, 999999)}"
    event["details"] = {
        "payload": payload,
        "timestamp": time.time(),
        "test_name": "tsunami_flood",
        "data": f"tsunami_{random.randint(1, 100000)}",
    }
    return sign_event(event)


class TsunamiFloodTest:
    """Tsunami flood stress test implementation."""

    def __init__(self, config: dict | None = None) -> None:
        self.config = config or DEFAULT_CONFIG.copy()
        self.sent_count = 0
        self.failed_count = 0
        self.results: list[dict] = []
        self._deadline: float | None = None
        self._stop = threading.Event()
        
        # Shared client to avoid redundant health checks and session overhead
        from docker.stress.real_stress_client import REAL_REQUESTS, RealStressClient
        self.client = None
        if REAL_REQUESTS:
            self.client = RealStressClient(nodes=self.config["target_nodes"])
            # A flood attempt must not multiply its remaining budget through HTTP retries.
            self.client.session.get_adapter("http://").max_retries = Retry(total=0)

    def _process_event(self, event: dict, node_id: str, timeout: float | None = None) -> bool:
        """Process a single event returning True on success."""
        from docker.stress.real_stress_client import REAL_REQUESTS

        if not REAL_REQUESTS or self.client is None:
            raise RuntimeError("Tsunami flood requires a live RealStressClient")
        return self.client.submit_event(node_id, event, timeout=timeout)

    def send_event_batch(self, node_url: str, batch: list[dict]) -> dict:
        """
        Send a batch of events to a node.
        """
        from docker.stress.real_stress_client import REAL_REQUESTS
        if not REAL_REQUESTS or self.client is None:
            raise RuntimeError("Tsunami flood requires REAL_REQUESTS=true")
        node_id = next((node_id for node_id, status in self.client.node_status.items()
                        if status.url == f"http://{node_url}"), None)
        if node_id is None:
            raise RuntimeError(f"Unknown flood target: {node_url}")

        start_time = time.monotonic()
        success_count = 0
        attempted_count = 0
        errors = []

        for event in batch:
            remaining = self._deadline - time.monotonic() if self._deadline is not None else self.client.timeout
            if self._stop.is_set() or remaining <= 0:
                break
            attempted_count += 1
            if self._process_event(event, node_id, timeout=min(self.client.timeout, remaining)):
                success_count += 1
            else:
                errors.append(f"Event failed on {node_id}")

        elapsed = time.monotonic() - start_time
        return {
            "node": node_url,
            "batch_size": len(batch),
            "success": success_count,
            "failed": attempted_count - success_count,
            "unattempted": len(batch) - attempted_count,
            "elapsed_seconds": elapsed,
            "events_per_second": success_count / elapsed if elapsed > 0 else 0,
            "errors": errors[:5],
        }

    def _errors(self) -> dict[str, str]:
        if not self.client:
            return {}
        return {
            node_id: status.last_error
            for node_id, status in self.client.node_status.items()
            if status.last_error
        }

    def _ensure_nodes_ready(self) -> None:
        from docker.stress.real_stress_client import REAL_REQUESTS
        if not REAL_REQUESTS or not self.client:
            raise RuntimeError("Tsunami flood requires REAL_REQUESTS=true and a live client")
        # Increased node waiting timeout to 120s for Docker cold start
        if not self.client.wait_for_nodes(timeout=120):
            raise RuntimeError(
                f"No healthy Docker nodes; refusing to simulate flood results: {self._errors()}"
            )
        healthy = [nid for nid, s in self.client.node_status.items() if s.is_healthy]
        if not healthy:
            raise RuntimeError(
                f"No healthy Docker nodes; refusing to simulate flood results: {self._errors()}"
            )
        if not self.client.create_chains_on_nodes():
            raise RuntimeError(
                f"Could not create the stress chain on live Docker nodes: {self._errors()}"
            )

    def _execute_batches(self, batches: list, concurrent: int, nodes: list) -> None:
        timeout = float(self.config["timeout_seconds"])
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Flood timeout_seconds must be positive and finite")
        self._deadline = time.monotonic() + timeout
        self._stop.clear()
        executor = ThreadPoolExecutor(max_workers=concurrent)
        futures = []
        try:
            futures = [
                executor.submit(self.send_event_batch, nodes[i % len(nodes)], batch)
                for i, batch in enumerate(batches)
            ]
            for completed, future in enumerate(as_completed(futures, timeout=timeout), 1):
                result = future.result()
                logger.info("Flood batch %d/%d finished: accepted=%d failed=%d unattempted=%d",
                            completed, len(futures), result["success"], result["failed"], result["unattempted"])
        except TimeoutError:
            logger.error("Flood reached its %.1fs deadline; stopping workers and cancelling queued batches", timeout)
        finally:
            self._stop.set()
            executor.shutdown(wait=True, cancel_futures=True)
        for future in futures:
            if not future.cancelled():
                result = future.result()
                self.results.append(result)
                self.sent_count += result["success"]
                self.failed_count += result["failed"]

    def _build_results(self, num_events: int, elapsed: float, nodes: list, concurrent: int) -> dict:
        return {
            "test_name": "tsunami_flood",
            "status": "completed" if self.sent_count + self.failed_count == num_events else "timed_out",
            "total_events": num_events,
            "sent_success": self.sent_count,
            "sent_failed": self.failed_count,
            "unattempted_events": num_events - self.sent_count - self.failed_count,
            "success_rate": self.sent_count / num_events if num_events > 0 else 0,
            "elapsed_seconds": elapsed,
            "events_per_second": self.sent_count / elapsed if elapsed > 0 else 0,
            "batches_processed": len(self.results),
            "node_metrics": {
                "num_target_nodes": len(nodes),
                "target_nodes": nodes,
                "events_per_node": num_events // len(nodes) if nodes else 0,
                "concurrent_senders": concurrent,
            },
            "config": self.config,
        }

    def run_flood(self) -> dict:
        """Execute the tsunami flood test."""
        logger.info("Starting Tsunami Flood Test")
        logger.info(f"Config: {self.config}")

        num_events = self.config["num_events"]
        batch_size = self.config["batch_size"]
        nodes = self.config["target_nodes"]
        # The gateway is not represented in RealStressClient.node_status; submit
        # directly to API nodes so every counted event is an actual HTTP attempt.
        nodes = [node for node in nodes if int(node.rsplit(":", 1)[-1]) != 80]
        if not nodes:
            raise RuntimeError("Tsunami flood has no API nodes to target")
        concurrent = self.config["concurrent_senders"]

        self._ensure_nodes_ready()

        events = [generate_random_event(self.config["event_size_bytes"]) for _ in range(num_events)]
        batches = [events[i:i + batch_size] for i in range(0, len(events), batch_size)]
        logger.info(f"Created {len(batches)} batches of {batch_size} events")

        start_time = time.monotonic()
        self._execute_batches(batches, concurrent, nodes)
        return self._build_results(num_events, time.monotonic() - start_time, nodes, concurrent)


# Pytest test cases

class TestTsunamiFlood:
    """Pytest test cases for tsunami flood."""

    @pytest.fixture
    def small_config(self):
        """Small config for quick tests."""
        return {
            "num_events": 100,
            "batch_size": 10,
            "event_size_bytes": 256,
            "concurrent_senders": 2,
            "target_nodes": DEFAULT_NODES,
            "timeout_seconds": 30,
        }

    def test_event_generation(self) -> None:
        """Test event generation."""
        event = generate_random_event(512)
        assert "entity_id" in event
        assert "event_type" in event
        assert "details" in event
        assert len(event["details"]["payload"]) == 512

    def test_small_flood(self, small_config) -> None:
        """Small flood test."""
        test = TsunamiFloodTest(small_config)
        result = test.run_flood()
        
        assert result["status"] == "completed", result
        assert result["sent_success"] + result["sent_failed"] == result["total_events"]
        assert result["success_rate"] >= 0.8, f"Flood failed on live nodes: {test._errors()}"

    def test_flood_throughput(self, small_config) -> None:
        """Test throughput threshold."""
        config = small_config.copy()
        config["num_events"] = 500
        # Increase concurrency to defeat Keep-Alive LB pinning and utilize all K8s pods
        config["concurrent_senders"] = 8
        
        test = TsunamiFloodTest(config)
        result = test.run_flood()
        
        # ponytail: k8s out-of-cluster compose has higher latency (host.docker.internal + 30s node wait)
        threshold = 3.0 if os.getenv("K8S_NAMESPACE") else 10.0
        assert result["sent_success"] + result["sent_failed"] == result["total_events"]
        assert result["events_per_second"] >= threshold, (
            f"Expected {threshold} eps, got {result['events_per_second']}: {test._errors()}"
        )

    @pytest.mark.stress
    def test_full_flood(self) -> None:
        """Full flood test (marked as stress, skip in normal runs)."""
        test = TsunamiFloodTest(DEFAULT_CONFIG)
        result = test.run_flood()

        assert result["status"] == "completed", result
        assert result["sent_success"] + result["sent_failed"] == result["total_events"]
        assert result["success_rate"] >= 0.8, f"Full flood failed on live nodes: {test._errors()}"


if __name__ == "__main__":
    # Run directly for manual testing
    logging.basicConfig(level=logging.INFO)
    test = TsunamiFloodTest()
    result = test.run_flood()
    
    print("\n" + "=" * 60)
    print("  TSUNAMI FLOOD TEST RESULTS")
    print("=" * 60)
    
    print("\n📊 TEST SUMMARY")
    print(f"  Status:           {result['status']}")
    print(f"  Duration:         {result['elapsed_seconds']:.2f}s")
    print(f"  Events/Second:    {result['events_per_second']:.2f}")
    
    print("\n📝 EVENT STATISTICS")
    print(f"  Total Events:     {result['total_events']}")
    print(f"  Sent Success:     {result['sent_success']}")
    print(f"  Sent Failed:      {result['sent_failed']}")
    print(f"  Success Rate:     {result['success_rate']*100:.2f}%")
    print(f"  Batches:          {result['batches_processed']}")

    nm = result.get("node_metrics", {})
    if nm:
        print("\n🖧  NODE DISTRIBUTION (TODO #7 Metrics)")
        print(f"  Target Nodes:     {nm.get('num_target_nodes', 0)}")
        print(f"  Events/Node:      {nm.get('events_per_node', 0)}")
        print(f"  Concurrent:       {nm.get('concurrent_senders', 0)}")
        print(f"  Nodes: {nm.get('target_nodes', [])}")
    
    print("=" * 60)
