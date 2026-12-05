"""
Connection Health Handlers

This module provides connection health monitoring utilities
including ping/pong handling and dead connection detection.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime

from hierachain.serialization import dumps_json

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
    
    async def ping_connection(self, websocket, connection_id: str) -> bool:
        """
        Ping a single connection.
        
        Returns:
            True if ping successful, False otherwise
        """
        try:
            await asyncio.wait_for(
                websocket.send_text(dumps_json({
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
        self, connection_id: str, conn
    ) -> bool:
        """Check if a single connection is dead."""
        if conn.is_closed:
            return True
        
        is_alive = await self.ping_connection(conn.websocket, connection_id)
        return not is_alive

    @staticmethod
    async def _disconnect_dead_connections(
        dead_connections: list,
        disconnect_callback: Callable[[str], Awaitable[None]]
    ) -> None:
        """Disconnect all dead connections."""
        for connection_id in dead_connections:
            try:
                await disconnect_callback(connection_id)
            except Exception as e:
                logger.error(f"Error disconnecting {connection_id}: {e}")

    async def check_dead_connections(
        self,
        active_connections: dict,
        disconnect_callback: Callable[[str], Awaitable[None]]
    ) -> list:
        """
        Check all connections and identify dead ones.
        
        Args:
            active_connections: Dict of connection_id -> WebSocketConnection
            disconnect_callback: Async callback to disconnect a connection
            
        Returns:
            List of dead connection IDs
        """
        dead_connections = []
        
        for connection_id, conn in active_connections.items():
            is_dead = await self._check_single_connection(connection_id, conn)
            if is_dead:
                dead_connections.append(connection_id)
        
        # Remove dead connections
        await self._disconnect_dead_connections(dead_connections, disconnect_callback)
        
        return dead_connections


class PingLoopRunner:
    """Helper class to run the ping loop in background."""
    
    def __init__(self, health_handler: ConnectionHealthHandler) -> None:
        self._health_handler: ConnectionHealthHandler = health_handler
        self._running = False
        self._task: asyncio.Task | None = None
    
    async def start(
        self,
        active_connections_getter: Callable[[], dict],
        disconnect_callback: Callable[[str], Awaitable[None]]
    ) -> None:
        """Start the ping loop."""
        self._running = True
        self._task = asyncio.create_task(
            self._run_loop(active_connections_getter, disconnect_callback)
        )
    
    @property
    def task(self) -> asyncio.Task | None:
        """Get the current ping task."""
        return self._task
    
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
        active_connections_getter: Callable[[], dict],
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
