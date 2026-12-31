import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from time import monotonic
from uuid import uuid4

import pytest

from docker.stress.docker_helper import run_node_exec
from docker.stress.real_stress_client import REAL_REQUESTS, RealStressClient, generate_event

pytestmark = [
    pytest.mark.stress,
    pytest.mark.skipif(
        not REAL_REQUESTS or os.getenv("HRC_STRESS_ENV") not in {"docker", "k8s"},
        reason="HTTP transport tests require the live Docker or Kubernetes hospital nodes",
    ),
]


@pytest.fixture
def hospitals() -> Iterator[RealStressClient]:
    client = RealStressClient()
    try:
        assert {"node1", "node2"} <= set(client.node_status)
        assert client.wait_for_nodes(timeout=30)
        yield client
    finally:
        client.session.close()


@contextmanager
def network_condition(node: str, *condition: str) -> Iterator[None]:
    output, error = run_node_exec(node, ["ip", "-j", "link", "show"])
    assert not error, error
    devices = [link["ifname"] for link in json.loads(output) if link["ifname"].startswith("eth")]
    assert devices, f"{node} has no test network interface"
    applied = []
    try:
        for device in devices:
            _, error = run_node_exec(node, ["tc", "qdisc", "replace", "dev", device, "root", "netem", *condition])
            assert not error, error
            applied.append(device)
        yield
    finally:
        errors = []
        for device in applied:
            _, error = run_node_exec(node, ["tc", "qdisc", "del", "dev", device, "root"])
            if error:
                errors.append(error)
        assert not errors, errors


def readiness_time(client: RealStressClient, node: str) -> float:
    started = monotonic()
    assert client.check_health(node, timeout=5)
    return monotonic() - started


def test_hospital_http_reflects_injected_latency(hospitals: RealStressClient) -> None:
    baseline = min(readiness_time(hospitals, "node2") for _ in range(3))
    with network_condition("node2", "delay", "250ms"):
        degraded = min(readiness_time(hospitals, "node2") for _ in range(3))
        assert degraded >= baseline + 0.15
    assert hospitals.check_health("node2")


def test_disconnected_hospital_does_not_block_other_writers(hospitals: RealStressClient) -> None:
    chain = f"http_recovery_{uuid4().hex[:8]}"
    for node in ("node1", "node2"):
        assert hospitals.create_chain(node, chain)
        assert hospitals.submit_event(node, generate_event(), chain_name=chain)
    with network_condition("node2", "loss", "100%"):
        assert not hospitals.check_health("node2", timeout=2)
        assert hospitals.submit_event("node1", generate_event(), chain_name=chain, timeout=5)
    assert hospitals.wait_for_nodes(timeout=30)
    assert hospitals.submit_event("node2", generate_event(), chain_name=chain, timeout=5)
