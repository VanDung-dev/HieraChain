"""
Connection Health Handlers

This module provides connection health monitoring utilities
including ping/pong handling and dead connection detection.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime

from hierachain.api.websocket.registry import WebSocketConnection, WebSocketTransport
from hierachain.config.serialization import dumps_json

logger = logging.getLogger(__name__)


class ConnectionHealthHandler:
    """Handles connection health monitoring and ping operations."""
    
    def __init__(
        self,
        ping_interval: int = 30,
        ping_timeout: int = 10,
    ) -> None:
        self.ping_interval: int = ping_interval
        self.ping_timeout: int = ping_timeout
    
    async def ping_connection(self, websocket: WebSocketConnection | WebSocketTransport, connection_id: str) -> bool:
        """
        Ping a single connection.
        
        Returns:
            True if ping successful, False otherwise
        """
        try:
            send_text = (
                websocket.send_text
                if isinstance(websocket, WebSocketConnection)
                else websocket.send_text
            )
            await asyncio.wait_for(
                send_text(dumps_json({
                    "type": "ping",
                    "timestamp": datetime.now().isoformat()
                })),
                timeout=self.ping_timeout
            )
            return True
        except (asyncio.TimeoutError, OSError, RuntimeError, ConnectionError):
            logger.warning(f"Ping failed for connection {connection_id}")
            return False
    
    async def _check_single_connection(
        self, connection_id: str, conn: WebSocketConnection
    ) -> bool:
        """Check if a single connection is dead."""
        if conn.is_closed:
            return True
        
        is_alive = await self.ping_connection(conn, connection_id)
        return not is_alive

    @staticmethod
    async def _disconnect_dead_connections(
        dead_connections: list[str],
        disconnect_callback: Callable[[str], Awaitable[None]]
    ) -> None:
        """Disconnect all dead connections."""
        async def disconnect_one(connection_id: str) -> None:
            try:
                await disconnect_callback(connection_id)
            except Exception as e:
                logger.error(f"Error disconnecting {connection_id}: {e}")

        if dead_connections:
            await asyncio.gather(*(disconnect_one(connection_id) for connection_id in dead_connections))

    async def check_dead_connections(
        self,
        active_connections: Mapping[str, WebSocketConnection],
        disconnect_callback: Callable[[str], Awaitable[None]]
    ) -> list[str]:
        """
        Check all connections and identify dead ones.
        
        Args:
            active_connections: Dict of connection_id -> WebSocketConnection
            disconnect_callback: Async callback to disconnect a connection
            
        Returns:
            List of dead connection IDs
        """
        items = list(active_connections.items())
        checks = await asyncio.gather(*(
            self._check_single_connection(connection_id, conn)
            for connection_id, conn in items
        ))
        dead_connections = [
            connection_id
            for (connection_id, _conn), is_dead in zip(items, checks)
            if is_dead
        ]
        
        await self._disconnect_dead_connections(dead_connections, disconnect_callback)
        
        return dead_connections


class PingLoopRunner:
    """Helper class to run the ping loop in background."""
    
    def __init__(self, health_handler: ConnectionHealthHandler) -> None:
        self._health_handler: ConnectionHealthHandler = health_handler
        self._running: bool = False
        self._task: asyncio.Task[None] | None = None
    
    async def start(
        self,
        active_connections_getter: Callable[[], Mapping[str, WebSocketConnection]],
        disconnect_callback: Callable[[str], Awaitable[None]]
    ) -> asyncio.Task[None]:
        """Start the ping loop."""
        self._running = True
        self._task = asyncio.create_task(
            self._run_loop(active_connections_getter, disconnect_callback)
        )
        return self._task

    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()
    
    async def stop(self) -> None:
        """Stop the ping loop."""
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
    
    async def _run_loop(
        self,
        active_connections_getter: Callable[[], Mapping[str, WebSocketConnection]],
        disconnect_callback: Callable[[str], Awaitable[None]]
    ) -> None:
        """Background task to ping connections and detect dead connections."""
        while self._running:
            try:
                await asyncio.sleep(self._health_handler.ping_interval)
                
                active_connections = active_connections_getter()
                await self._health_handler.check_dead_connections(
                    active_connections,
                    disconnect_callback
                )
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Ping loop error: {e}")
