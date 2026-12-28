"""Offline checks for guards used by the live Docker stress tests."""

import json
from itertools import count
from pathlib import Path
from unittest.mock import Mock, call

import pytest

import docker.stress.conftest as stress_conftest
import docker.stress.docker_helper as docker_helper
import docker.stress.real_stress_client as real_client
import docker.stress.resource_monitoring as resource_monitoring
import docker.stress.test_chaos as chaos
import docker.stress.test_failure_scenarios as failure_scenarios
import docker.stress.test_ledger_consensus as ledger
import docker.stress.test_network_conditions as network_conditions
import docker.stress.test_resource_monitoring as resource_test_module
import docker.stress.test_websocket_load as websocket_test_module
from docker.stress.resource_monitoring import ResourceMonitor, ResourceStressTester
from docker.stress.test_network_conditions import NetworkStressTester
from docker.stress.test_network_simulation import NetworkSimulator
from docker.stress.test_poison_pill import PoisonPillTest
from docker.stress.test_tsunami_flood import TsunamiFloodTest


@pytest.mark.parametrize("method", ["test_poa_throughput_baseline", "test_events_per_block_ratio"])
def test_consensus_stress_requires_block_growth(monkeypatch: pytest.MonkeyPatch, method: str) -> None:
    from types import SimpleNamespace

    ticks = count()
    monkeypatch.setattr(ledger, "time", SimpleNamespace(monotonic=lambda: next(ticks), sleep=Mock()))
    test = ledger.TestLedgerThroughput()
    test.client = Mock(node_status={"node1": SimpleNamespace(is_healthy=True, url="http://node1:2661")})
    test.client.submit_event.return_value = True
    test.client.session.get.return_value = Mock(
        status_code=200, json=lambda: {"total_blocks": 1, "total_events": 0},
    )
    with pytest.raises(AssertionError, match="produce committed blocks"):
        getattr(test, method)()


@pytest.mark.parametrize("drained", [False, True])
def test_consensus_throughput_waits_for_all_business_events(
    monkeypatch: pytest.MonkeyPatch, drained: bool,
) -> None:
    from types import SimpleNamespace

    now = [0.0]
    monkeypatch.setattr(ledger, "time", SimpleNamespace(
        monotonic=lambda: now[0], sleep=lambda delay: now.__setitem__(0, now[0] + delay),
    ))
    test = ledger.TestLedgerThroughput()
    test.client = Mock(node_status={"node1": SimpleNamespace(url="http://node1:2661")})

    def stats() -> dict[str, int]:
        # One of two business events plus consensus metadata is insufficient.
        return {"total_blocks": 3, "total_events": 106 if drained and now[0] >= 2 else 105}

    test.client.session.get.return_value = Mock(status_code=200, json=stats)
    before = {"total_blocks": 2, "total_events": 103}
    if drained:
        assert test._wait_for_committed_events("node1", before, sent=2) == 1
        assert now[0] == 2
    else:
        with pytest.raises(AssertionError, match="Only 1/2 accepted events committed"):
            test._wait_for_committed_events("node1", before, sent=2)
        assert now[0] == 120


def test_consensus_stress_requires_restarted_node_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    test = ledger.TestLedgerRecovery()
    test.client = Mock()
    monkeypatch.setattr(test, "_find_healthy", lambda: ["node1", "node2", "node3"])
    monkeypatch.setattr(test, "_run_node_command", Mock())
    monkeypatch.setattr(test, "_poll_recovery", Mock(side_effect=[0.1, None]))
    with pytest.raises(AssertionError, match="Restarted node must recover"):
        test.test_node_restart_recovery_time()
    assert test._run_node_command.call_args_list == [call("node1", "stop"), call("node1", "start")]
    assert [call.args[0] for call in test._poll_recovery.call_args_list] == [["node2", "node3"], ["node1"]]
    test.client.wait_for_nodes.assert_not_called()


def test_consensus_recovery_checks_every_target_with_one_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    now = [0.0]
    monkeypatch.setattr(ledger, "time", SimpleNamespace(
        monotonic=lambda: now[0], sleep=lambda delay: now.__setitem__(0, now[0] + delay),
    ))
    test = ledger.TestLedgerRecovery()
    test._check_node_recovered = Mock(side_effect=lambda node_id, _deadline: node_id == "node2")
    assert test._poll_recovery(["node2", "node1"], 0.0) is None
    assert now[0] == 60.0
    assert {call.args[0] for call in test._check_node_recovered.call_args_list} == {"node1", "node2"}
    assert {call.args[1] for call in test._check_node_recovered.call_args_list} == {60.0}


def test_consensus_recovery_requires_ledger_readiness_before_stats() -> None:
    test = ledger.TestLedgerRecovery()
    test.client = Mock()
    test.client.check_health.return_value = False
    assert not test._check_node_recovered("node1", ledger.time.monotonic() + 60)
    test.client.session.get.assert_not_called()


@pytest.mark.parametrize("method", ["test_ipfs_event_stress", "test_ipfs_resolve_stress"])
def test_ipfs_setup_failure_stops_before_sending_events(monkeypatch: pytest.MonkeyPatch, method: str) -> None:
    monkeypatch.setenv("HRC_IPFS_ENABLED", "false")
    from docker.stress import test_ipfs_stress as ipfs

    client = Mock()
    client.wait_for_nodes.return_value = True
    client.create_chains_on_nodes.return_value = False
    monkeypatch.setattr(ipfs, "RealStressClient", lambda: client)
    monkeypatch.setattr(ipfs, "_preload_ipfs_data", lambda _count: [])
    with pytest.raises(AssertionError, match="prepare IPFS stress chain on all target nodes"):
        getattr(ipfs.TestIPFSStress(), method)()
    client.create_chains_on_nodes.assert_called_once_with(ipfs.CHAIN_NAME)
    client.session.post.assert_not_called()


def test_ipfs_event_uses_entity_id_directly_without_registration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HRC_IPFS_ENABLED", "false")
    from docker.stress import test_ipfs_stress as ipfs

    client = Mock()
    client.session.post.return_value = Mock(status_code=200, ok=True, json=lambda: {"success": True})
    ref: ipfs.IPFSReference = {"cid": "test-cid", "nonce": "test-nonce", "metadata": {}}
    result = ipfs.TestIPFSStress()._submit_ipfs_event("http://node1:2661", "new-entity", ref, client)
    assert result["status"] == 200
    client.session.post.assert_called_once()
    request = client.session.post.call_args
    assert request.args == (f"http://node1:2661/api/ledger/chains/{ipfs.CHAIN_NAME}/events",)
    assert request.kwargs["json"]["entity_id"] == "new-entity"
    assert request.kwargs["json"]["details_cid"] == ref["cid"]


@pytest.mark.parametrize("client_type", [real_client.RealStressClient, NetworkStressTester])
def test_stress_readiness_never_falls_back_to_liveness(client_type: type) -> None:
    client = client_type(nodes=["node1:2661"])
    client.node_status["node1"].is_healthy = True
    client.session.get = Mock(return_value=Mock(status_code=503, text="Recovery failed"))
    try:
        assert not client.check_health("node1")
        client.session.get.assert_called_once_with("http://node1:2661/api/ledger/ready", timeout=client.timeout)
        assert client.session.get_adapter("http://node1").max_retries.total == 0
    finally:
        client.session.close()


def test_node_wait_shares_one_deadline_and_clears_stale_health(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    now = [0.0]
    budgets = []
    client = real_client.RealStressClient(nodes=["node1:2661", "node2:2661", "node3:2661"])
    for status in client.node_status.values():
        status.is_healthy = True

    def stalled_get(_url: str, timeout: real_client.Timeout) -> None:
        budgets.append(timeout.total)
        now[0] += timeout.total
        raise real_client.requests.ReadTimeout("stalled")

    client.session.get = stalled_get
    monkeypatch.setattr(real_client, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=Mock()))
    try:
        assert not client.wait_for_nodes(timeout=5)
        assert budgets == [3.0, 2.0]
        assert now[0] == 5.0
        assert not any(status.is_healthy for status in client.node_status.values())
        real_client.time.sleep.assert_not_called()
    finally:
        client.session.close()


@pytest.mark.parametrize("outcomes, expected", [([True, False], False), ([True, True], True)])
def test_chain_preparation_requires_every_target_node(outcomes: list[bool], expected: bool) -> None:
    client = real_client.RealStressClient(nodes=["node1:2661", "node2:2661"])
    client._try_create_chain_on_node = Mock(side_effect=outcomes)
    try:
        assert client.create_chains_on_nodes("custom-chain") is expected
        assert [call.args for call in client._try_create_chain_on_node.call_args_list] == [
            ("node1", "custom-chain"), ("node2", "custom-chain"),
        ]
        client.create_chain = Mock(return_value=False)
        client.verify_chain_exists = Mock(return_value=False)
        assert not real_client.RealStressClient._try_create_chain_on_node(client, "node1", "custom-chain")
        client.create_chain.assert_called_once_with("node1", "custom-chain")
        client.verify_chain_exists.assert_called_once_with("node1", "custom-chain")
    finally:
        client.session.close()


def test_poison_setup_reports_the_unwritable_node_without_random_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(real_client, "REAL_REQUESTS", True)
    test = PoisonPillTest({"chain_name": "custom-chain", "target_nodes": ["node1:2661", "node2:2661"]})
    test.client.session.close()
    test.client = Mock(node_status={"node1": object(), "node2": object()})
    test.client.submit_secure_event.return_value = False
    with pytest.raises(RuntimeError, match="not writable on node1"):
        test._ensure_nodes_ready()
    test.client.create_chains_on_nodes.assert_called_once_with("custom-chain")
    test.client.submit_secure_event.assert_called_once()
    assert test.client.submit_secure_event.call_args.kwargs["node_id"] == "node1"
    test.client.verify_chain_exists.assert_not_called()


def test_auth_preflight_requires_key_before_any_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HRC_STRESS_ENV", "docker")
    monkeypatch.delenv("HRC_API_KEY", raising=False)
    monkeypatch.delenv("HRC_API_KEYS_FILE", raising=False)
    client = real_client.RealStressClient(nodes=["node1:2661"])
    client.session.get = Mock()
    with pytest.raises(RuntimeError, match="Set HRC_API_KEY"):
        client.preflight_auth()
    client.session.get.assert_not_called()
    client.session.close()


@pytest.mark.parametrize("timeout, attempts", [(None, 2), (0.01, 1)])
def test_event_timeout_budget_does_not_repeat_connection_attempts(timeout: float | None, attempts: int) -> None:
    client = real_client.RealStressClient(nodes=["node1:2661"])
    client.session.post = Mock(side_effect=real_client.requests.ConnectionError("offline"))
    assert not client.submit_event("node1", {}, timeout=timeout)
    assert client.session.post.call_count == attempts
    actual_timeout = client.session.post.call_args.kwargs["timeout"]
    if timeout is None:
        assert actual_timeout == client.timeout
    else:
        assert actual_timeout.total == timeout
    assert client.node_status["node1"].error_count == client.results.failed_requests == 1
    client.session.close()


@pytest.mark.parametrize("status_code", [401, 403, 429, 503])
def test_auth_preflight_aborts_on_first_rejection(
    monkeypatch: pytest.MonkeyPatch, status_code: int,
) -> None:
    monkeypatch.setenv("HRC_API_KEY", "test-credential")
    client = real_client.RealStressClient(nodes=["node1:2661", "node2:2661"])
    client.session.get = Mock(return_value=Mock(status_code=status_code))
    with pytest.raises(RuntimeError, match=f"HTTP {status_code}") as error:
        client.preflight_auth()
    assert "test-credential" not in str(error.value)
    client.session.get.assert_called_once_with("http://node1:2661/api/ledger/chains", timeout=client.timeout)


def test_auth_preflight_checks_all_nodes_and_handles_connection_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HRC_STRESS_ENV", raising=False)
    monkeypatch.setenv("HRC_ENV", "product")
    monkeypatch.setenv("HRC_AUTH_ENABLED", "true")
    monkeypatch.setenv("HRC_API_KEY", "test-credential")
    client = real_client.RealStressClient(nodes=["gateway:80", "node1:2661", "node2:2661"])
    assert client.session.headers["X-API-Key"] == "test-credential"
    client.session.get = Mock(return_value=Mock(status_code=200))
    client.session.post = Mock(return_value=Mock(status_code=200))
    client.preflight_auth()
    assert [call.args[0] for call in client.session.get.call_args_list] == [
        "http://node1:2661/api/ledger/chains", "http://node2:2661/api/ledger/chains",
    ]
    assert client.session.post.call_args_list == [
        call(
            f"http://{node}:2661/api/ledger/chains/__hrc_stress_preflight__/create",
            params={"chain_type": "generic"}, timeout=client.timeout, headers={"Connection": "close"},
        )
        for node in ("node1", "node2")
    ]
    client.session.get = Mock(side_effect=real_client.requests.ConnectionError())
    with pytest.raises(RuntimeError, match="could not reach"):
        client.preflight_auth()


def test_websocket_and_http_share_configured_auth_header(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HRC_API_KEY", "test-credential")
    monkeypatch.setenv("HRC_API_KEY_NAME", "Custom-Key")
    client = real_client.RealStressClient(nodes=["node1:2661"])
    assert client.session.headers["Custom-Key"] == "test-credential"
    calls = []

    class Socket:
        async def send(self, _message: str) -> None:
            pass

        async def close(self) -> None:
            pass

    async def connect(url: str, **kwargs: object) -> Socket:
        calls.append((url, kwargs))
        return Socket()

    monkeypatch.setattr(websocket_test_module.websockets, "connect", connect)
    tester = websocket_test_module.WebSocketLoadTest("http://node1:2661")
    try:
        assert tester.connect_sync(1, "stress_test")
        assert calls == [("ws://node1:2661/ws?chain_name=stress_test", {
            "open_timeout": 10, "additional_headers": {"Custom-Key": "test-credential"},
        })]
    finally:
        tester.cleanup()
        client.session.close()


def test_all_stress_http_clients_use_fixture_auth_when_key_env_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    key_file = tmp_path / "keys.json"
    key_file.write_text(json.dumps({"fixture-key": {"user_id": "stress-platform"}}))
    monkeypatch.setenv("HRC_API_KEY", "")
    monkeypatch.setenv("HRC_API_KEY_NAME", "X-API-Key")
    monkeypatch.setenv("HRC_API_KEYS_FILE", str(key_file))
    monkeypatch.setattr(resource_monitoring, "REAL_REQUESTS", True)

    simulator = NetworkSimulator(nodes=["node1:2661"])
    tester = ResourceStressTester(nodes=["node1:2661"])
    failure = failure_scenarios.NetworkFailureTestResult()

    assert simulator.session.headers["X-API-Key"] == "fixture-key"
    assert tester.session.headers["X-API-Key"] == "fixture-key"
    assert failure.session.headers["X-API-Key"] == "fixture-key"
    simulator.session.close()
    tester.session.close()
    failure.session.close()


def test_stress_events_use_trusted_identity_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    import nacl.encoding
    import nacl.signing

    seed_hex = "11" * 32
    identity_file = tmp_path / "identity.json"
    identity_file.write_text(json.dumps({"signing_key": seed_hex}))
    monkeypatch.setenv("HRC_STRESS_SIGNING_IDENTITY", str(identity_file))
    monkeypatch.setattr(real_client, "_STRESS_SIGNING_KEY", None)
    monkeypatch.setattr(real_client, "STRESS_SENDER_HEX", None)

    event = real_client.generate_event()
    signing_key = nacl.signing.SigningKey(bytes.fromhex(seed_hex))
    expected_sender = "0x" + signing_key.verify_key.encode(encoder=nacl.encoding.HexEncoder).decode()
    assert event["sender"] == expected_sender
    canonical = real_client._canonicalize_for_signing(
        {key: value for key, value in event.items() if key != "signature"}
    )
    signing_key.verify_key.verify(
        canonical, bytes.fromhex(str(event["signature"]).removeprefix("0x"))
    )


@pytest.mark.parametrize("response", ["valid", "missing", "stale"])
def test_websocket_ping_waits_past_heartbeat_and_requires_matching_pong(
    monkeypatch: pytest.MonkeyPatch, response: str,
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    messages = [{"type": kind} for kind in ("connected", "subscribed", "ping", "event")]

    class Socket:
        closed = False

        async def send(self, payload: str) -> None:
            request = json.loads(payload)
            if request["type"] == "ping" and response != "missing":
                messages.append({"type": "pong", "timestamp": request.get("timestamp") if response == "valid" else -1})

        async def recv(self) -> str:
            if not messages:
                raise websocket_test_module.asyncio.TimeoutError
            return json.dumps(messages.pop(0))

        async def close(self) -> None:
            self.closed = True

    socket = Socket()
    monkeypatch.setattr(websocket_test_module.websockets, "connect", AsyncMock(return_value=socket))
    tester = websocket_test_module.WebSocketLoadTest("http://node1:2661")
    monkeypatch.setattr(websocket_test_module, "WebSocketLoadTest", lambda _url: tester)
    test = websocket_test_module.TestWebSocketBasic()
    test.client = SimpleNamespace(node_status={"node1": SimpleNamespace(is_healthy=True, url="http://node1:2661")})
    if response == "valid":
        test.test_ping_pong()
    else:
        with pytest.raises(AssertionError):
            test.test_ping_pong()
    assert [row["type"] for row in tester.messages[1]][:4] == ["connected", "subscribed", "ping", "event"]
    assert socket.closed
    assert tester._loop.is_closed()


def test_websocket_type_wait_has_one_deadline_despite_unrelated_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    now = [0.0]

    async def heartbeat() -> str:
        now[0] += 0.4
        return json.dumps({"type": "ping"})

    monkeypatch.setattr(websocket_test_module, "time", SimpleNamespace(monotonic=lambda: now[0]))
    tester = websocket_test_module.WebSocketLoadTest("http://node1:2661")
    tester.connections[1] = SimpleNamespace(recv=heartbeat, close=AsyncMock())
    tester.messages[1] = []
    try:
        assert tester.read_one_sync(1, timeout=1, message_type="pong") is None
        assert len(tester.messages[1]) == 3
    finally:
        tester.cleanup()


def test_docker_session_preflight_fails_before_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    preflight = Mock(side_effect=RuntimeError("Issuer rejected hospital-b-access: HTTP 403"))
    monkeypatch.setattr(real_client.RealStressClient, "preflight_hospital_auth", preflight)
    monkeypatch.setattr(real_client.RealStressClient, "wait_for_nodes", Mock(return_value=True))
    monkeypatch.setattr(real_client, "DEFAULT_NODES", [f"node{i}:2661" for i in range(1, 5)])
    monkeypatch.setenv("REAL_REQUESTS", "true")
    monkeypatch.setenv("HRC_STRESS_ENV", "docker")
    with pytest.raises(pytest.UsageError, match="HTTP 403"):
        stress_conftest.pytest_sessionstart(Mock())
    preflight.assert_called_once()
    monkeypatch.setenv("REAL_REQUESTS", "false")
    stress_conftest.pytest_sessionstart(Mock())
    assert preflight.call_count == 1


def test_flood_and_poison_tests_refuse_local_simulation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(real_client, "REAL_REQUESTS", False)
    flood = TsunamiFloodTest({"target_nodes": ["node1:2661"]})
    poison = PoisonPillTest({"target_nodes": ["node1:2661"]})

    with pytest.raises(RuntimeError, match="live RealStressClient"):
        flood._process_event({"event_type": "test"}, "node1")
    with pytest.raises(RuntimeError, match="REAL_REQUESTS=true"):
        poison.send_event("node1", {"_is_poison": True})


def test_shared_stress_runner_and_resource_tester_fail_without_live_services(monkeypatch: pytest.MonkeyPatch) -> None:
    class OfflineClient:
        def wait_for_nodes(self, timeout: float) -> bool:
            return False

    monkeypatch.setattr(real_client, "RealStressClient", OfflineClient)
    with pytest.raises(RuntimeError, match="healthy"):
        real_client.run_real_stress_test(duration=0)

    monkeypatch.setattr(resource_monitoring, "REAL_REQUESTS", False)
    with pytest.raises(RuntimeError, match="REAL_REQUESTS=true"):
        ResourceStressTester(nodes=["node1:2661"])


def test_resource_monitor_uses_real_docker_stats_and_rejects_unavailable_data(monkeypatch: pytest.MonkeyPatch) -> None:
    stats = {
        "cpu_stats": {
            "cpu_usage": {"total_usage": 2000},
            "system_cpu_usage": 10000,
            "online_cpus": 2,
        },
        "precpu_stats": {
            "cpu_usage": {"total_usage": 1000},
            "system_cpu_usage": 5000,
        },
        "memory_stats": {"usage": 50 * 1024 * 1024},
        "networks": {"eth0": {"rx_bytes": 10, "tx_bytes": 20}},
        "blkio_stats": {"io_service_bytes_recursive": [{"op": "Read", "value": 30}]},
    }

    class DockerStats:
        def request(self, method: str, path: str) -> tuple[int, str]:
            assert method == "GET"
            assert path == "/v1.41/containers/hierachain-node1/stats?stream=false"
            return 200, json.dumps(stats)

    monkeypatch.setattr(docker_helper, "get_docker_client", lambda: DockerStats())
    metric = ResourceMonitor(nodes=["node1"])._get_container_metrics("node1")
    assert metric.cpu_usage == 40
    assert metric.memory_usage == 50

    class UnavailableDockerStats:
        def request(self, method: str, path: str) -> tuple[int, str]:
            return 503, "Docker stats unavailable"

    monkeypatch.setattr(docker_helper, "get_docker_client", lambda: UnavailableDockerStats())
    with pytest.raises(RuntimeError, match="returned HTTP 503"):
        ResourceMonitor(nodes=["node1"])._get_container_metrics("node1")


def test_network_simulated_failures_are_counted_as_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    simulator = NetworkSimulator(nodes=["node1:2661"])
    simulator.simulate_network_conditions("packet_loss", {"loss_rate": 100})
    monkeypatch.setattr("docker.stress.test_network_simulation.random.randint", lambda *_: 1)
    simulator._send_request("node1")
    assert simulator.results.total_requests == 1
    assert simulator.results.failed_requests == 1
    assert simulator.results.successful_requests == 0

    tester = NetworkStressTester(nodes=["node1:2661"])
    tester.packet_loss_rate = 100
    tester._send_request("node1")
    assert tester.results.total_requests == 1
    assert tester.results.failed_requests == 1
    assert tester.results.successful_requests == 0
    assert tester.network_result.injected_failures == 1


@pytest.mark.parametrize("attribute", ["packet_loss_rate", "congestion_rate", "bandwidth_limit_rate"])
def test_network_injection_is_separate_from_http_errors(monkeypatch: pytest.MonkeyPatch, attribute: str) -> None:
    tester = NetworkStressTester(nodes=["node1:2661"])
    tester.session.get = Mock(return_value=Mock(status_code=503, text="unavailable"))
    monkeypatch.setattr(network_conditions.random, "randint", lambda *_: 1)
    try:
        setattr(tester, attribute, 100)
        tester._send_request("node1")
        tester.session.get.assert_not_called()
        setattr(tester, attribute, 0)
        tester._send_request("node1")
        assert tester.results.total_requests == tester.results.failed_requests == 2
        assert tester.network_result.injected_failures == 1
        assert tester.results.successful_requests == 0
        tester.session.get.assert_called_once()
    finally:
        tester.session.close()


@pytest.mark.parametrize(("successful", "injected", "error"), [
    (261, 275, None),
    (0, 275, "Too many HTTP failures"),
    (0, 536, "sent no HTTP requests"),
])
def test_network_threshold_excludes_only_injected_drops(
    monkeypatch: pytest.MonkeyPatch, successful: int, injected: int, error: str | None,
) -> None:
    from types import SimpleNamespace

    class Tester:
        def __init__(self, nodes: list[str]) -> None:
            pass

        def run_network_stress_test(self, condition: network_conditions.NetworkCondition) -> SimpleNamespace:
            if condition.condition_type == "congestion":
                return SimpleNamespace(duration=15, total_requests=536, successful_requests=successful,
                                       failed_requests=536 - successful, injected_failures=injected)
            return SimpleNamespace(duration=15, total_requests=1, successful_requests=1,
                                   failed_requests=0, injected_failures=0)

        def print_results(self) -> None:
            pass

    monkeypatch.setattr(network_conditions, "NetworkStressTester", Tester)
    if error is None:
        network_conditions.test_network_stress()
    else:
        with pytest.raises(AssertionError, match=error):
            network_conditions.test_network_stress()


def test_docker_cpu_limit_uses_nano_cpus(monkeypatch: pytest.MonkeyPatch) -> None:
    client = docker_helper.DockerSocketClient(socket_path="unused")
    calls = []

    def request(method: str, path: str, body: dict[str, object] | None = None) -> tuple[int, str]:
        calls.append((method, path, body))
        return 200, "{}"

    monkeypatch.setattr(client, "request", request)
    assert client.container_update("hierachain-node1", 0.1)
    assert calls == [(
        "POST",
        "/v1.41/containers/hierachain-node1/update",
        {"NanoCpus": 100_000_000},
    )]


def test_chaos_action_errors_fail_the_stress_test(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chaos, "_is_k8s", lambda: False)
    monkeypatch.setitem(chaos.DOCKER_ACTIONS, "stop", lambda *_args, **_kwargs: ("", "Docker API rejected stop"))
    with pytest.raises(RuntimeError, match="Docker API rejected stop"):
        chaos._do("node1", "stop")


def test_docker_resource_stress_fails_instead_of_skipping_without_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HRC_STRESS_ENV", "docker")
    monkeypatch.setattr(resource_test_module.os.path, "exists", lambda _path: False)
    with pytest.raises(pytest.fail.Exception, match="requires the mounted Docker Engine socket"):
        resource_test_module.TestResourceMonitoring.setup.__wrapped__(resource_test_module.TestResourceMonitoring())


def test_k8s_dns_maps_to_runtime_node_ids() -> None:
    client = real_client.RealStressClient(nodes=[
        f"hierachain-node-{i}.hierachain-node-headless:2661" for i in range(4)
    ])
    assert list(client.node_status) == ["node1", "node2", "node3", "node4"]
    assert client.node_status["node1"].url == "http://hierachain-node-0.hierachain-node-headless:2661"


def test_k8s_session_requires_four_ready_nodes(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Mock()
    client.node_status = dict.fromkeys(f"node{i}" for i in range(1, 5))
    client.wait_for_nodes.return_value = False
    monkeypatch.setattr(real_client, "RealStressClient", Mock(return_value=client))
    monkeypatch.setenv("REAL_REQUESTS", "true")
    monkeypatch.setenv("HRC_STRESS_ENV", "k8s")
    monkeypatch.setenv("HRC_IPFS_ENABLED", "false")
    with pytest.raises(pytest.UsageError, match="four hospital API endpoints"):
        stress_conftest.pytest_sessionstart(Mock())
    client.wait_for_nodes.assert_called_once_with(timeout=30)
    client.preflight_auth.assert_not_called()
    client.wait_for_nodes.return_value = True
    stress_conftest.pytest_sessionstart(Mock())
    client.preflight_auth.assert_called_once()


@pytest.mark.parametrize("node,index", [("node1", 0), ("node4", 3)])
def test_k8s_ledger_recovery_targets_stateful_pod(
    monkeypatch: pytest.MonkeyPatch, node: str, index: int,
) -> None:
    import subprocess

    run = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setenv("K8S_NAMESPACE", "hierachain")
    ledger.TestLedgerRecovery._run_node_command(node, "stop")
    assert run.call_args.args[0] == ["kubectl", "delete", "pod", "-n", "hierachain", f"hierachain-node-{index}"]
    assert run.call_args.kwargs["timeout"] > 30
    ledger.TestLedgerRecovery._run_node_command(node, "start")
    run.assert_called_once()


def test_k8s_preflight_uses_the_mounted_platform_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    monkeypatch.delenv("HRC_API_KEY", raising=False)
    monkeypatch.setenv("HRC_STRESS_ENV", "k8s")
    key_file = tmp_path / "keys.json"
    key_file.write_text(json.dumps({"fixture-key": {"user_id": "stress-platform"}}))
    monkeypatch.setenv("HRC_API_KEYS_FILE", str(key_file))
    client = real_client.RealStressClient(nodes=["node1:2661"])
    assert client.session.headers["X-API-Key"] == "fixture-key"
    client.session.get = Mock(return_value=Mock(status_code=200))
    client.session.post = Mock(return_value=Mock(status_code=201))
    client.preflight_auth()
    client.session.get.assert_called_once()
    client.session.post.assert_called_once()


def test_hospital_preflight_rejects_credentials_not_loaded_by_the_issuer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from docker.scripts.generate_node_identities import write_hospital_api_keys

    key_file = tmp_path / "hospital-keys.json"
    write_hospital_api_keys(key_file)
    monkeypatch.setenv("HRC_API_KEYS_FILE", str(key_file))
    monkeypatch.setenv("HRC_API_KEY", "")
    monkeypatch.setenv("HRC_API_KEY_NAME", "X-API-Key")
    client = real_client.RealStressClient(nodes=["node1:2661"])
    client.session = Mock()
    client.session.get.return_value = Mock(status_code=401)
    with pytest.raises(RuntimeError, match="hospital-b-access: HTTP 401") as rejected:
        client.preflight_hospital_auth()
    client.session.get.assert_called_once_with(
        "http://node1:2661/api/ledger/chains",
        headers={"X-API-Key": real_client.get_test_key("hospital-b-access")},
        timeout=client.timeout,
    )
    assert real_client.get_test_key("hospital-b-access") not in str(rejected.value)


@pytest.mark.parametrize("environment,auth", [("docker", "false"), ("k8s", "true")])
def test_authenticated_stress_still_requires_configured_key(
    monkeypatch: pytest.MonkeyPatch, environment: str, auth: str,
) -> None:
    monkeypatch.delenv("HRC_API_KEY", raising=False)
    monkeypatch.delenv("HRC_API_KEYS_FILE", raising=False)
    monkeypatch.setenv("HRC_STRESS_ENV", environment)
    monkeypatch.setenv("HRC_ENV", "test")
    monkeypatch.setenv("HRC_AUTH_ENABLED", auth)
    client = real_client.RealStressClient(nodes=["node1:2661"])
    with pytest.raises(RuntimeError, match="HRC_API_KEY"):
        client.preflight_auth()



def test_flood_submits_to_runtime_id_for_k8s_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(real_client, "REAL_REQUESTS", True)
    host = "hierachain-node-0.hierachain-node-headless:2661"
    flood = TsunamiFloodTest({"target_nodes": [host]})
    submit = Mock(return_value=True)
    monkeypatch.setattr(flood.client, "submit_event", submit)
    result = flood.send_event_batch(host, [{"entity_id": "live-event"}])
    assert result["success"] == 1
    assert submit.call_args.args[0] == "node1"


@pytest.mark.parametrize("message", ["Cannot delete qdisc with handle of zero.", "Operation not permitted"])
def test_k8s_network_reset_only_tolerates_already_removed_qdisc(
    monkeypatch: pytest.MonkeyPatch, message: str,
) -> None:
    monkeypatch.setenv("K8S_NAMESPACE", "hierachain")
    monkeypatch.setitem(chaos.K8S_ACTIONS, "network_reset", lambda *args, **kwargs: ("", message))
    if "handle of zero" in message:
        assert chaos._do("node1", "network_reset") == ("", "")
    else:
        with pytest.raises(RuntimeError, match="Operation not permitted"):
            chaos._do("node1", "network_reset")



def test_k8s_session_rejects_unreachable_configured_ipfs(monkeypatch: pytest.MonkeyPatch) -> None:
    from hierachain.api.storage import ipfs_client

    client = Mock()
    client.node_status = dict.fromkeys(f"node{i}" for i in range(1, 5))
    client.wait_for_nodes.return_value = True
    monkeypatch.setattr(real_client, "RealStressClient", Mock(return_value=client))
    monkeypatch.setenv("REAL_REQUESTS", "true")
    monkeypatch.setenv("HRC_STRESS_ENV", "k8s")
    monkeypatch.setenv("HRC_IPFS_ENABLED", "true")
    monkeypatch.setenv("HRC_IPFS_HOST", "/dns4/ipfs-0.ipfs-headless/tcp/5001")
    ipfs = Mock(side_effect=ipfs_client.IPFSError("unreachable"))
    monkeypatch.setattr(ipfs_client, "IPFSClient", ipfs)
    with pytest.raises(pytest.UsageError, match="reachable IPFS API"):
        stress_conftest.pytest_sessionstart(Mock())
    ipfs.assert_called_once_with(ipfs_host="/dns4/ipfs-0.ipfs-headless/tcp/5001")



@pytest.mark.parametrize("commits", [True, False])
def test_ipfs_resolution_waits_for_commit_and_fails_on_missing_refs(
    monkeypatch: pytest.MonkeyPatch, commits: bool,
) -> None:
    from types import SimpleNamespace

    from docker.stress import test_ipfs_stress as ipfs

    now = [0.0]
    monkeypatch.setattr(ipfs, "time", SimpleNamespace(
        time=lambda: now[0], monotonic=lambda: now[0],
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
    ))
    ref = {"cid": "expected-cid", "expected_data": {"payload": "decrypted"}}
    monkeypatch.setattr(ipfs, "_preload_ipfs_data", lambda count: [ref])
    client = Mock(node_status={"node1": SimpleNamespace(is_healthy=True, url="http://node1:2661")})
    client.wait_for_nodes.return_value = True
    client.create_chains_on_nodes.return_value = True

    def get(url: str, **kwargs: object) -> Mock:
        if "limit=1" in url:
            return Mock(status_code=200, json=lambda: {"total_blocks": 1})
        if "resolve_cid=true" in url:
            assert commits and now[0] >= 2
            return Mock(status_code=200, json=lambda: {"resolved": True, "blocks": [{"events": [
                {"details_cid": ref["cid"], "details": ref["expected_data"]},
            ]}]})
        events = [{"details_cid": ref["cid"]}] if commits and now[0] >= 2 else []
        return Mock(status_code=200, json=lambda: {"blocks": [{"events": events}]})

    client.session.get.side_effect = get
    monkeypatch.setattr(ipfs, "RealStressClient", lambda: client)
    test = ipfs.TestIPFSStress()
    monkeypatch.setattr(test, "_submit_ipfs_event", Mock(return_value={"status": 201, "body": {}}))
    if commits:
        test.test_ipfs_resolve_stress()
        assert now[0] == 2
    else:
        with pytest.raises(AssertionError, match="not committed within 120s"):
            test.test_ipfs_resolve_stress()
        assert now[0] == 120
