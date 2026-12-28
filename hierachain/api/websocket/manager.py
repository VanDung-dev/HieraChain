"""
WebSocket Manager for HieraChain

This module provides WebSocket connection management for real-time
bidirectional communication with HieraChain clients.
"""

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TypedDict

from hierachain.config.serialization import dumps_json

from .builders import WebSocketMessageType, build_event_message
from .handlers import ConnectionHealthHandler, PingLoopRunner
from .registry import (
    ConnectionRegistry,
    WebSocketConnection,
    WebSocketSubscription,
    WebSocketTransport,
    create_connection,
)
from .subscriptions import SubscriptionManager, SubscriptionStats

logger = logging.getLogger(__name__)


def _message_event_type(message: Mapping[str, object]) -> str | None:
    explicit = message.get("event_type")
    if isinstance(explicit, str) and explicit:
        return explicit
    data = message.get("data")
    if isinstance(data, Mapping):
        for key in ("event_type", "event", "type"):
            value = data.get(key)
            if isinstance(value, str) and value:
                return value
    return None


@dataclass 
class WebSocketMessage:
    """WebSocket message structure"""
    type: str
    data: object = None
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())


class ConnectionInfo(TypedDict):
    connection_id: str
    chain_name: str
    event_types: list[str]
    subscribed_at: str
    metadata: dict[str, object]


class WebSocketStats(SubscriptionStats):
    total_connections: int
    max_connections: int


class WebSocketManager:
    """
    Manages WebSocket connections and subscriptions for HieraChain.
    
    This class handles:
    - Connection lifecycle (connect/disconnect)
    - Channel subscriptions (per-chain, per-event-type)
    - Broadcasting messages to subscribed clients
    - Connection health monitoring
    """
    
    def __init__(
        self, 
        max_connections: int = 1000,
        ping_interval: int = 30,
        ping_timeout: int = 10
    ) -> None:
        self.max_connections: int = max_connections
        self.ping_interval: int = ping_interval
        self.ping_timeout: int = ping_timeout
        
        # Use separate managers for cleaner code
        self._registry: ConnectionRegistry = ConnectionRegistry(lambda: self.max_connections)
        self._subscriptions: SubscriptionManager = SubscriptionManager()
        
        # Lock for thread-safe operations
        self._lock: asyncio.Lock = asyncio.Lock()
        
        # Health handler
        self._health_handler: ConnectionHealthHandler = ConnectionHealthHandler(
            ping_interval=ping_interval,
            ping_timeout=ping_timeout
        )
        
        # Background tasks
        self._ping_runner: PingLoopRunner | None = None
        self._ping_task_handle: asyncio.Task[None] | None = None
        self._running: bool = False
        
    @property
    def active_connections(self) -> dict[str, WebSocketConnection]:
        """Get active connections for external access."""
        return self._registry.get_all()
        
    @property
    def connection_count(self) -> int:
        """Get current connection count"""
        return self._registry.count
        
    @property
    def chain_subscribers(self) -> dict[str, set[str]]:
        """Get chain subscribers for stats."""
        return self._subscriptions.chain_subscribers
        
    @property
    def event_type_subscribers(self) -> dict[tuple[str, str], set[str]]:
        """Get event type subscribers for stats."""
        return self._subscriptions.event_type_subscribers
        
    @property
    def all_subscribers(self) -> set[str]:
        """Get all subscribers."""
        return self._subscriptions.all_subscribers
        
    @property
    def _ping_task(self) -> asyncio.Task[None] | None:
        """Backward compatibility property for _ping_task."""
        return self._ping_task_handle
        
    async def start(self) -> None:
        """Start the WebSocket manager"""
        self._running = True
        runner = PingLoopRunner(self._health_handler)
        self._ping_runner = runner
        self._ping_task_handle = await runner.start(
            self._registry.get_all,
            self.disconnect
        )
        logger.info(f"WebSocket manager started with max_connections={self.max_connections}")
        
    async def stop(self) -> None:
        """Stop the WebSocket manager"""
        self._running = False
        
        if self._ping_runner:
            await self._ping_runner.stop()
        self._ping_task_handle = None
                
        await self._registry.close_all()
        self._subscriptions.clear()
        
        logger.info("WebSocket manager stopped")

    # ==================== Connection Management ====================
    
    async def connect(
        self, 
        connection_id: str, 
        websocket: WebSocketTransport,
        chain_name: str = "all",
        auth_token: str | None = None,
        *, authorize_chain: Callable[[str], bool] | None = None,
        authorize_resource: Callable[[str, bool], bool] | None = None,
    ) -> WebSocketConnection:
        """Add a new WebSocket connection."""
        async with self._lock:
            if self._registry.is_full():
                raise Exception("Maximum connections reached")
            
            conn = create_connection(
                connection_id,
                websocket,
                chain_name,
                auth_token,
                authorize_chain=authorize_chain,
                authorize_resource=authorize_resource,
            )
            if chain_name != "all" and not conn.allows_chain(chain_name):
                raise PermissionError("Access to this chain is not permitted")
            await self._registry.add(connection_id, conn)
            
            # Register subscription
            self._subscriptions.add_to_all(connection_id)
            self._subscriptions.subscribe_to_chain(connection_id, chain_name)
            
            logger.info(f"WebSocket connected: {connection_id} (total: {self._registry.count})")
            return conn

    async def disconnect(self, connection_id: str) -> None:
        """Remove a WebSocket connection"""
        async with self._lock:
            conn = self._registry.get(connection_id)
            if not conn:
                return
            
            chain_name = conn.chain_name()
            event_types = conn.event_types()

            # Unregister subscription
            self._subscriptions.unsubscribe_from_chain(connection_id, chain_name)
            self._subscriptions.unsubscribe_from_all_event_types(
                connection_id, chain_name, event_types
            )
            self._subscriptions.remove_from_all(connection_id)
            
            await self._registry.remove(connection_id)
            
            logger.info(f"WebSocket disconnected: {connection_id} (remaining: {self._registry.count})")

    # ==================== Subscription Management ====================

    async def subscribe(
        self, 
        connection_id: str, 
        chain_name: str,
        event_types: list[str] | None = None
    ) -> bool:
        """Subscribe a connection to a chain and optionally specific event types."""
        async with self._lock:
            conn = self._registry.get(connection_id)
            if not conn:
                return False

            if chain_name != "all" and not conn.allows_chain(chain_name):
                return False
            
            old_chain = conn.chain_name()
            old_event_types = conn.event_types()
            new_event_types = set(event_types) if event_types else set()
            
            # Remove from old subscriptions
            self._subscriptions.unsubscribe_from_chain(connection_id, old_chain)
            self._subscriptions.unsubscribe_from_all_event_types(
                connection_id, old_chain, old_event_types
            )
            
            # Update subscription
            conn.update_subscription(
                chain_name, new_event_types if event_types else None
            )
                
            # Add to new subscriptions
            self._subscriptions.subscribe_to_chain(connection_id, chain_name)
            for event_type in new_event_types:
                self._subscriptions.subscribe_to_event_type(
                    connection_id, chain_name, event_type
                )
                
            logger.info(f"Connection {connection_id} subscribed to {chain_name}")
            return True

    async def unsubscribe(self, connection_id: str) -> bool:
        """Unsubscribe a connection from all channels"""
        async with self._lock:
            conn = self._registry.get(connection_id)
            if not conn:
                return False
            
            chain_name = conn.chain_name()
            event_types = conn.event_types()
            self._subscriptions.unsubscribe_from_chain(connection_id, chain_name)
            self._subscriptions.unsubscribe_from_all_event_types(
                connection_id, chain_name, event_types
            )
            conn.reset_subscription()
            
            return True

    # ==================== Broadcasting ====================

    async def broadcast_to_chain(self, chain_name: str, message: Mapping[str, object]) -> None:
        """Broadcast a message to all subscribers of a specific chain."""
        wildcard_subscribers = []
        for connection_id in self._subscriptions.get_all_subscribers():
            conn = self._registry.get(connection_id)
            if conn is not None and conn.chain_name() == "all":
                wildcard_subscribers.append(connection_id)
        subscribers = list(dict.fromkeys([
            *self._subscriptions.get_chain_subscribers(chain_name),
            *wildcard_subscribers,
        ]))
        if not subscribers:
            return
        await self._send_to_subscribers(subscribers, message, chain_name)
            
    async def _send_to_subscribers(
        self, subscribers: list[str], message: Mapping[str, object], chain_name: str | None = None,
        *, is_channel: bool = False,
    ) -> None:
        """Send message to list of subscriber connections"""
        message_json = dumps_json(message)
        event_type = _message_event_type(message)
        
        for connection_id in subscribers:
            conn = self._registry.get(connection_id)
            if conn and not conn.is_closed:
                try:
                    allowed_types = conn.event_types()
                    if allowed_types and (event_type is None or event_type not in allowed_types):
                        continue
                    target_chain = chain_name or message.get("chain_name")
                    if not conn.allows_broadcast(target_chain, message.get("type"), is_channel):
                        continue
                    await conn.send_text(message_json)
                except Exception as e:
                    logger.error(f"Broadcast error to {connection_id}: {e}")


        
    async def broadcast_event(self, chain_name: str, event_data: Mapping[str, object]) -> None:
        """Broadcast a new event to chain subscribers."""
        message = build_event_message(chain_name, event_data)
        await self.broadcast_to_chain(chain_name, message)

    async def broadcast_channel_event(self, channel_id: str, event_data: Mapping[str, object]) -> None:
        subscribers = self._subscriptions.get_chain_subscribers(channel_id)
        if subscribers:
            message = build_event_message(channel_id, event_data)
            await self._send_to_subscribers(subscribers, message, channel_id, is_channel=True)
        
        

    async def send_to_connection(self, connection_id: str, message: Mapping[str, object]) -> bool:
        """Send a message to a specific connection"""
        conn = self._registry.get(connection_id)
        if not conn or conn.is_closed:
            return False
            
        try:
            await conn.send_text(dumps_json(message))
            return True
        except Exception as e:
            logger.error(f"Send error to {connection_id}: {e}")
            return False

    # ==================== Info & Stats ====================

    def get_connection_info(self, connection_id: str) -> ConnectionInfo | None:
        """Get information about a connection"""
        conn = self._registry.get(connection_id)
        if not conn:
            return None
            
        snapshot = conn.subscription_snapshot()
        return {
            "connection_id": connection_id,
            "chain_name": str(snapshot["chain_name"]),
            "event_types": list(snapshot["event_types"]),
            "subscribed_at": str(snapshot["subscribed_at"]),
            "metadata": dict(snapshot["metadata"]),
        }
        
    def get_stats(self) -> WebSocketStats:
        """Get WebSocket manager statistics"""
        sub_stats = self._subscriptions.get_stats()
        return {
            "total_connections": self._registry.count,
            "max_connections": self.max_connections,
            "chains": sub_stats["chains"],
            "event_types_count": sub_stats["event_types_count"]
        }


# Global instance
ws_manager = WebSocketManager()


# Backward compatibility exports
__all__ = [
    'WebSocketConnection',
    'WebSocketManager',
    'WebSocketMessage',
    'WebSocketMessageType',
    'WebSocketSubscription',
    'ws_manager',
]
