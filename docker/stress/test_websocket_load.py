"""
WebSocket Real-Time Subscriptions Stress Test.

Measurement:
  - Maximum number of concurrent connections
  - Broadcast latency under load
  - Connection churn (continuous connect/disconnect)
  - Memory leak under many connections

Environment:
  - WebSocket endpoint: ws://{node}:2661/ws
"""

import json
import logging
import os
import threading
import time

import pytest

from docker.stress.real_stress_client import (
    REAL_REQUESTS,
    RealStressClient,
    generate_event,
    get_auth_headers,
)

logger = logging.getLogger(__name__)

pytestmark = pytest.mark.skipif(
    not REAL_REQUESTS,
    reason="WebSocket tests require REAL_REQUESTS=true"
)

WS_CHAIN = os.getenv("WS_CHAIN_NAME", "websocket_stress_test")

# Optional: ignore if websockets library is not available
try:
    import asyncio

    import websockets
    HAS_WEBSOCKETS: bool = True
except ImportError:
    HAS_WEBSOCKETS = False
    pytestmark = pytest.mark.skipif(
        True, reason="websockets library not installed"
    )


class WebSocketLoadTest:
    """Manage multiple WebSocket connections for stress testing."""

    def __init__(self, url: str, max_connections: int = 100) -> None:
        self.url: str = url.replace("http://", "ws://").replace("https://", "wss://")
        self.ws_url: str = f"{self.url}/ws"
        self.connections: dict[int, object] = {}
        self.messages: dict[int, list[dict]] = {}
        self.errors: dict[int, list[str]] = {}
        self.lock = threading.Lock()
        self.max_connections: int = max_connections
        self._loop = None

    def _get_loop(self):
        if self._loop is None or self._loop.is_closed():
            self._loop = asyncio.new_event_loop()
        return self._loop

    def connect_sync(self, conn_id: int, chain_name: str = "all") -> bool:
        """Synchronize wrapper for connect."""
        loop = self._get_loop()
        try:
            ws = loop.run_until_complete(
                websockets.connect(
                    f"{self.ws_url}?chain_name={chain_name}", open_timeout=10,
                    additional_headers=get_auth_headers(),
                )
            )
            # Subscribe
            loop.run_until_complete(
                ws.send(json.dumps({
                    "type": "subscribe",
                    "chain_name": chain_name,
                    "event_types": ["block_added", "event"],
                }))
            )
            with self.lock:
                self.connections[conn_id] = ws
                self.messages[conn_id] = []
                self.errors[conn_id] = []
            return True
        except Exception as e:
            with self.lock:
                self.errors.setdefault(conn_id, []).append(str(e))
            return False

    def disconnect_sync(self, conn_id: int) -> bool:
        """Sync wrapper for disconnect."""
        loop = self._get_loop()
        with self.lock:
            ws = self.connections.pop(conn_id, None)
        if ws:
            try:
                loop.run_until_complete(ws.close())
                return True
            except Exception:
                pass
        return False

    def read_one_sync(
        self, conn_id: int, timeout: float = 5, message_type: str | None = None,
    ) -> dict | None:
        """Read the next message, or wait for a type within one timeout budget."""
        loop = self._get_loop()
        with self.lock:
            ws = self.connections.get(conn_id)
        if not ws:
            return None
        deadline = time.monotonic() + timeout
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                msg = loop.run_until_complete(
                    asyncio.wait_for(ws.recv(), timeout=remaining)
                )
                data = json.loads(msg) if isinstance(msg, str) else msg
                with self.lock:
                    self.messages[conn_id].append(data)
                if message_type is None or data.get("type") == message_type:
                    return data
            except Exception:
                return None
        return None

    @property
    def active_count(self) -> int:
        with self.lock:
            return len(self.connections)

    @property
    def total_messages(self) -> int:
        with self.lock:
            return sum(len(msgs) for msgs in self.messages.values())

    def cleanup(self) -> None:
        """Close all connections."""
        for conn_id in list(self.connections.keys()):
            self.disconnect_sync(conn_id)
        if self._loop and not self._loop.is_closed():
            self._loop.close()


class TestWebSocketBasic:
    """Basic WebSocket — connect, subscribe, receive events."""

    @pytest.fixture(autouse=True)
    def setup(self) -> None:
        if not HAS_WEBSOCKETS:
            pytest.skip("websockets library not installed")
        self.client = RealStressClient()
        if not self.client.wait_for_nodes(timeout=30):
            pytest.skip("No nodes available")
        healthy = [nid for nid, s in self.client.node_status.items() if s.is_healthy]
        if healthy:
            self.client.create_chain(healthy[0], WS_CHAIN)

    def test_connect_and_subscribe(self) -> None:
        """Connect to WebSocket, subscribe, receive broadcast."""
        healthy = [nid for nid, s in self.client.node_status.items() if s.is_healthy]
        if not healthy:
            pytest.skip("No healthy nodes")

        status = self.client.node_status[healthy[0]]
        tester = WebSocketLoadTest(status.url)

        # Connect
        ok = tester.connect_sync(conn_id=1, chain_name=WS_CHAIN)
        if not ok:
            errors = tester.errors.get(1, ["No error details"])
            logger.error("WebSocket connect failed for %s: %s", tester.ws_url, errors)
            tester.cleanup()
        assert ok, f"Should connect to {tester.ws_url}"

        # Should receive connected messages
        msg = tester.read_one_sync(1, timeout=5)
        logger.info("Initial message: %s", msg)
        assert msg is not None, "Should receive a message on connect"

        # Send event to trigger broadcast
        self.client.submit_event(healthy[0], generate_event(), chain_name=WS_CHAIN)

        # Wait for broadcast
        time.sleep(2)
        broadcast_msg = tester.read_one_sync(1, timeout=5)
        logger.info("Broadcast message: %s", broadcast_msg)

        tester.cleanup()

    def test_ping_pong(self) -> None:
        """Test ping/pong keepalive."""
        healthy = [nid for nid, s in self.client.node_status.items() if s.is_healthy]
        if not healthy:
            pytest.skip("No healthy nodes")

        status = self.client.node_status[healthy[0]]
        tester = WebSocketLoadTest(status.url)

        try:
            assert tester.connect_sync(conn_id=1, chain_name=WS_CHAIN), tester.errors.get(1)
            loop = tester._get_loop()
            ws = tester.connections[1]
            timestamp = time.time()
            loop.run_until_complete(
                ws.send(json.dumps({"type": "ping", "timestamp": timestamp}))
            )
            pong = tester.read_one_sync(1, timeout=5, message_type="pong")
            logger.info("Pong response: %s", pong)
            assert pong is not None and pong.get("timestamp") == timestamp, pong
        finally:
            tester.cleanup()


@pytest.mark.stress
class TestWebSocketConcurrent:
    """WebSocket with multiple concurrent clients."""

    CONCURRENT_CLIENTS = 50

    @pytest.fixture(autouse=True)
    def setup(self) -> None:
        if not HAS_WEBSOCKETS:
            pytest.skip("websockets library not installed")
        self.client = RealStressClient()
        if not self.client.wait_for_nodes(timeout=30):
            pytest.skip("No nodes available")
        healthy = [nid for nid, s in self.client.node_status.items() if s.is_healthy]
        if healthy:
            self.client.create_chain(healthy[0], WS_CHAIN)

    def _connect_clients(self, tester: WebSocketLoadTest, count: int) -> tuple[int, int]:
        successful: int = 0
        for i in range(count):
            ok = tester.connect_sync(conn_id=i, chain_name=WS_CHAIN)
            if ok:
                successful += 1
            elif successful == 0 and i == 0:
                logger.error("First WS connect failed for %s: %s", tester.ws_url, tester.errors.get(i, ["No details"]))
        return successful, count - successful

    def test_many_concurrent_connections(self) -> None:
        """Connect N concurrent WebSocket clients."""
        healthy = [nid for nid, s in self.client.node_status.items() if s.is_healthy]
        if not healthy:
            pytest.skip("No healthy nodes")

        tester = WebSocketLoadTest(self.client.node_status[healthy[0]].url)
        start = time.time()
        successful, failed = self._connect_clients(tester, self.CONCURRENT_CLIENTS)
        elapsed = time.time() - start

        logger.info("WebSocket connections: %d success, %d failed in %.2fs", successful, failed, elapsed)
        assert successful > 0, "At least some should connect"

        if successful:
            self.client.submit_event(healthy[0], generate_event(), chain_name=WS_CHAIN)
            time.sleep(3)
            logger.info("Total messages received by all clients: %d", tester.total_messages)

        tester.cleanup()

    def test_connection_churn(self) -> None:
        """Connect/disconnect continuously — measure memory/CPU impact."""
        healthy = [nid for nid, s in self.client.node_status.items() if s.is_healthy]
        if not healthy:
            pytest.skip("No healthy nodes")

        status = self.client.node_status[healthy[0]]
        tester = WebSocketLoadTest(status.url)

        churn_cycles = 30
        start = time.time()

        for cycle in range(churn_cycles):
            conn_id = cycle % 10
            tester.disconnect_sync(conn_id)
            assert tester.connect_sync(conn_id, chain_name=WS_CHAIN), tester.errors.get(conn_id)
            time.sleep(0.1)

        elapsed = time.time() - start
        logger.info("Connection churn: %d cycles in %.2fs (%.1f ops/sec)",
                     churn_cycles, elapsed, churn_cycles / elapsed if elapsed else 0)

        tester.cleanup()


@pytest.mark.stress
class TestWebSocketBroadcastLoad:
    """Broadcast throughput test."""

    @pytest.fixture(autouse=True)
    def setup(self) -> None:
        if not HAS_WEBSOCKETS:
            pytest.skip("websockets library not installed")
        self.client = RealStressClient()
        if not self.client.wait_for_nodes(timeout=30):
            pytest.skip("No nodes available")
        healthy = [nid for nid, s in self.client.node_status.items() if s.is_healthy]
        if healthy:
            self.client.create_chain(healthy[0], WS_CHAIN)

    def _drain_clients(self, tester: WebSocketLoadTest, count: int) -> None:
        for i in range(count):
            tester.read_one_sync(i, timeout=2)

    def _measure_broadcast_round(self, tester: WebSocketLoadTest, count: int, node_id: str) -> float | None:
        for i in range(count):
            tester.read_one_sync(i, timeout=0.1)
        start = time.time()
        self.client.submit_event(node_id, generate_event(), chain_name=WS_CHAIN)
        time.sleep(1)
        for i in range(count):
            msg = tester.read_one_sync(i, timeout=0.2)
            if msg:
                return (time.time() - start) * 1000
        return None

    def test_broadcast_latency(self) -> None:
        """Measure broadcast latency to multiple subscribers."""
        healthy = [nid for nid, s in self.client.node_status.items() if s.is_healthy]
        if not healthy:
            pytest.skip("No healthy nodes")

        tester = WebSocketLoadTest(self.client.node_status[healthy[0]].url)

        for i in range(10):
            tester.connect_sync(conn_id=i, chain_name=WS_CHAIN)

        time.sleep(2)
        self._drain_clients(tester, 10)

        latencies = [lat for _ in range(10) if (lat := self._measure_broadcast_round(tester, 10, healthy[0])) is not None]

        if latencies:
            avg_lat = sum(latencies) / len(latencies)
            logger.info("Broadcast latency: avg=%.2fms, n=%d", avg_lat, len(latencies))
        else:
            logger.warning("No broadcast messages received")

        tester.cleanup()
