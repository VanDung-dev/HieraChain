"""
Unit tests for WebSocket functionality.

Tests the WebSocket manager and endpoints for real-time communication.
"""

import json
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI

from hierachain.api import (
    WebSocketConnection,
    WebSocketManager,
    WebSocketMessageType,
    WebSocketSubscription,
)


class TestWebSocketManager:
    """Tests for WebSocketManager class"""
    
    @pytest.fixture
    def ws_manager(self) -> WebSocketManager:
        """Create a WebSocket manager instance"""
        return WebSocketManager(max_connections=10)
    
    @pytest.fixture
    def mock_websocket(self) -> AsyncMock:
        """Create a mock WebSocket"""
        ws = AsyncMock()
        ws.send_text = AsyncMock()
        ws.close = AsyncMock()
        return ws
    
        
    @pytest.mark.asyncio
    async def test_connect(self, ws_manager: WebSocketManager, mock_websocket: AsyncMock) -> None:
        """Test connecting a new WebSocket"""
        connection_id = "test_conn_1"
        
        conn = await ws_manager.connect(
            connection_id=connection_id,
            websocket=mock_websocket,
            chain_name="MainChain"
        )
        
        assert conn is not None
        assert connection_id in ws_manager.active_connections
        assert ws_manager.connection_count == 1
        assert "MainChain" in ws_manager.chain_subscribers
        
    @pytest.mark.asyncio
    async def test_max_connections(self, ws_manager: WebSocketManager, mock_websocket: AsyncMock) -> None:
        """Test that max connections limit is enforced"""
        ws_manager.max_connections = 2
        
        # Connect first two
        await ws_manager.connect("conn_1", mock_websocket, "chain1")
        await ws_manager.connect("conn_2", mock_websocket, "chain2")
        
        # Third should fail
        with pytest.raises(Exception, match="Maximum connections reached"):
            await ws_manager.connect("conn_3", mock_websocket, "chain3")
            
    @pytest.mark.asyncio
    async def test_disconnect(self, ws_manager: WebSocketManager, mock_websocket: AsyncMock) -> None:
        """Test disconnecting a WebSocket"""
        connection_id = "test_conn_1"
        await ws_manager.connect(connection_id, mock_websocket, "MainChain")
        
        await ws_manager.disconnect(connection_id)
        
        assert connection_id not in ws_manager.active_connections
        assert ws_manager.connection_count == 0
        
    @pytest.mark.asyncio
    async def test_subscribe(self, ws_manager: WebSocketManager, mock_websocket: AsyncMock) -> None:
        """Test subscribing to a chain"""
        connection_id = "test_conn_1"
        await ws_manager.connect(connection_id, mock_websocket, "default")
        
        success = await ws_manager.subscribe(
            connection_id=connection_id,
            chain_name="MainChain",
            event_types=["ORDER_CREATED", "INVENTORY_UPDATED"]
        )
        
        assert success is True
        assert connection_id in ws_manager.chain_subscribers["MainChain"]
        
    @pytest.mark.asyncio
    async def test_unsubscribe(self, ws_manager: WebSocketManager, mock_websocket: AsyncMock) -> None:
        """Test unsubscribing from channels"""
        connection_id = "test_conn_1"
        await ws_manager.connect(connection_id, mock_websocket, "MainChain")
        
        success = await ws_manager.unsubscribe(connection_id)
        
        assert success is True
        # Should reset to "all"
        assert ws_manager.active_connections[connection_id].subscription.chain_name == "all"
        
        
    @pytest.mark.asyncio
    async def test_broadcast_event(self, ws_manager: WebSocketManager, mock_websocket: AsyncMock) -> None:
        """Test broadcasting events"""
        connection_id = "test_conn_1"
        await ws_manager.connect(connection_id, mock_websocket, "MainChain")
        
        event_data = {"entity_id": "order_123", "type": "ORDER_CREATED"}
        await ws_manager.broadcast_event("MainChain", event_data)
        
        mock_websocket.send_text.assert_called_once()
        call_args = mock_websocket.send_text.call_args[0][0]
        message = json.loads(call_args)
        
        assert message["type"] == WebSocketMessageType.EVENT
        assert message["data"] == event_data
        
        
    @pytest.mark.asyncio
    async def test_send_to_connection(self, ws_manager: WebSocketManager, mock_websocket: AsyncMock) -> None:
        """Test sending message to specific connection"""
        connection_id = "test_conn_1"
        await ws_manager.connect(connection_id, mock_websocket, "MainChain")
        
        success = await ws_manager.send_to_connection(
            connection_id,
            {"type": "test", "data": "hello"}
        )
        
        assert success is True
        mock_websocket.send_text.assert_called_once()
        
    @pytest.mark.asyncio
    async def test_send_to_nonexistent_connection(self, ws_manager: WebSocketManager) -> None:
        """Test sending to non-existent connection returns False"""
        success = await ws_manager.send_to_connection(
            "nonexistent",
            {"type": "test"}
        )
        
        assert success is False
        
        
        
    @pytest.mark.asyncio
    async def test_manager_start_stop(self, ws_manager: WebSocketManager) -> None:
        """Test manager lifecycle"""
        await ws_manager.start()
        assert ws_manager._running is True
        assert ws_manager._ping_task is not None
        
        await ws_manager.stop()
        assert ws_manager._running is False






class TestWebSocketConnection:
    """Tests for WebSocketConnection class"""
    
    @pytest.fixture
    def mock_ws(self) -> AsyncMock:
        """Create mock websocket"""
        ws = AsyncMock()
        ws.send_text = AsyncMock()
        return ws
    
        
    @pytest.mark.asyncio
    async def test_connection_send_json(self, mock_ws: AsyncMock) -> None:
        """Test sending JSON through connection"""
        sub = WebSocketSubscription("test_1", "MainChain")
        conn = WebSocketConnection("test_1", mock_ws, sub)
        
        await conn.send_json({"key": "value"})
        
        mock_ws.send_text.assert_called_once()
        call_args = mock_ws.send_text.call_args[0][0]
        data = json.loads(call_args)
        assert data["data"]["key"] == "value"
        
    @pytest.mark.asyncio
    async def test_connection_close(self, mock_ws: AsyncMock) -> None:
        """Test connection close"""
        sub = WebSocketSubscription("test_1", "MainChain")
        conn = WebSocketConnection("test_1", mock_ws, sub)
        
        conn.close()
        
        assert conn._closed is True
        
        # Should not send after close
        await conn.send({"type": "test"})
        mock_ws.send_text.assert_not_called()


class TestWebSocketEndpoints:
    """Tests for WebSocket endpoints"""
    
    @pytest.fixture
    def app(self) -> FastAPI:
        """Create test FastAPI app"""
        from fastapi import FastAPI

        from hierachain.api.websocket.endpoints import router
        
        app = FastAPI()
        app.include_router(router)
        return app
    
    @pytest.mark.asyncio
    async def test_websocket_status_endpoint(self, app: FastAPI) -> None:
        """Test /ws/status endpoint"""
        from fastapi.testclient import TestClient

        from hierachain.api.websocket.manager import ws_manager
        
        client = TestClient(app)
        
        # Start manager for test
        await ws_manager.start()
        
        response = client.get("/ws/status")
        
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "running"
        assert "stats" in data
        
        # Cleanup
        await ws_manager.stop()

    @pytest.mark.asyncio
    async def test_websocket_message_flood_is_disconnected(self, app: FastAPI) -> None:
        from typing import cast

        from fastapi import WebSocket
        from starlette.websockets import WebSocketDisconnect

        from hierachain.api.websocket.endpoints import _process_single_message

        class _FakeWebSocket:
            async def receive_text(self) -> str:
                return '{"type": "ping", "timestamp": 1}'

        fake = cast(WebSocket, _FakeWebSocket())
        for _ in range(60):
            await _process_single_message(fake, "flood-conn")
        with pytest.raises(WebSocketDisconnect):
            await _process_single_message(fake, "flood-conn")
