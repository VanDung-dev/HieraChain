"""
Connection Registry

This module provides connection registry for tracking WebSocket connections.
"""

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from hierachain.config.serialization import dumps_json

logger = logging.getLogger(__name__)


class WebSocketTransport(Protocol):
    async def send_text(self, data: str, /) -> None:
        ...

    async def close(self) -> None:
        ...


@dataclass
class WebSocketSubscription:
    """WebSocket subscription information"""
    subscription_id: str
    chain_name: str
    event_types: set[str] = field(default_factory=set)
    subscribed_at: datetime = field(default_factory=datetime.now)
    metadata: dict[str, object] = field(default_factory=dict)


class WebSocketConnection:
    """Represents a single WebSocket connection"""
    
    def __init__(
        self,
        connection_id: str,
        websocket: WebSocketTransport,
        subscription: WebSocketSubscription,
        authorize_chain: Callable[[str], bool] | None = None,
        authorize_resource: Callable[[str, bool], bool] | None = None,
    ) -> None:
        self.connection_id: str = connection_id
        self.websocket: WebSocketTransport = websocket
        self.subscription: WebSocketSubscription = subscription
        self._closed: bool = False
        self.authorize_chain: Callable[[str], bool] | None = authorize_chain
        self.authorize_resource: Callable[[str, bool], bool] | None = authorize_resource

    def allows_chain(self, chain_name: str) -> bool:
        return self.authorize_chain is None or self.authorize_chain(chain_name)

    def allows_broadcast(self, target_chain: object, message_type: object, is_channel: bool) -> bool:
        if isinstance(target_chain, str) and self.authorize_resource is not None:
            return self.authorize_resource(target_chain, is_channel)
        if is_channel:
            return False
        if self.authorize_chain is not None:
            if isinstance(target_chain, str):
                return self.authorize_chain(target_chain)
            return message_type not in {"block_added", "event", "chain_status"}
        return True

    def has_resource_authorizer(self) -> bool:
        return self.authorize_resource is not None

    def chain_name(self) -> str:
        return self.subscription.chain_name

    def event_types(self) -> set[str]:
        return set(self.subscription.event_types)

    def subscription_snapshot(self) -> dict[str, object]:
        return {
            "chain_name": self.subscription.chain_name,
            "event_types": list(self.subscription.event_types),
            "subscribed_at": self.subscription.subscribed_at.isoformat(),
            "metadata": dict(self.subscription.metadata),
        }

    def update_subscription(self, chain_name: str, event_types: set[str] | None = None) -> None:
        self.subscription.chain_name = chain_name
        if event_types is not None:
            self.subscription.event_types = set(event_types)

    def reset_subscription(self) -> None:
        self.subscription.chain_name = "all"
        self.subscription.event_types.clear()

    async def send_text(self, message: str) -> None:
        await self.websocket.send_text(message)

    async def close_transport(self) -> None:
        await self.websocket.close()
        
    async def send(self, message: Mapping[str, object]) -> None:
        """Send message to client"""
        if self._closed:
            return
            
        try:
            await self.websocket.send_text(dumps_json(message))
        except Exception as e:
            logger.error(f"Error sending to {self.connection_id}: {e}")
            self._closed = True
            
    async def send_json(self, data: object) -> None:
        """Send JSON data to client"""
        await self.send({"data": data, "timestamp": datetime.now().isoformat()})
        
    def close(self) -> None:
        """Mark connection as closed"""
        self._closed = True
        
    @property
    def is_closed(self) -> bool:
        """Check if connection is closed"""
        return self._closed


class ConnectionRegistry:
    """
    Manages WebSocket connections.
    Handles connection lifecycle and tracking.
    """
    
    def __init__(self, max_connections_getter: Callable[[], int] | None = None) -> None:
        # Use getter function for dynamic max_connections
        self._max_connections_getter: Callable[[], int] = max_connections_getter or (lambda: 1000)
        self.active_connections: dict[str, WebSocketConnection] = {}
        self._lock: asyncio.Lock = asyncio.Lock()
        
    @property
    def count(self) -> int:
        """Get current connection count"""
        return len(self.active_connections)
    
    def is_full(self) -> bool:
        """Check if at max capacity"""
        return len(self.active_connections) >= self._max_connections_getter()
    
    async def add(self, connection_id: str, conn: WebSocketConnection) -> bool:
        """Add a new connection."""
        async with self._lock:
            if self.is_full():
                return False
            self.active_connections[connection_id] = conn
            return True
    
    async def remove(self, connection_id: str) -> WebSocketConnection | None:
        """Remove a connection."""
        async with self._lock:
            return self.active_connections.pop(connection_id, None)
    
    def get(self, connection_id: str) -> WebSocketConnection | None:
        """Get a connection by ID."""
        return self.active_connections.get(connection_id)
    
    def get_all(self) -> dict[str, WebSocketConnection]:
        """Get all connections."""
        return dict(self.active_connections)
    
    async def close_all(self) -> None:
        """Close all connections."""
        async with self._lock:
            for conn in list(self.active_connections.values()):
                try:
                    await conn.close_transport()
                except (OSError, RuntimeError, ConnectionError):
                    pass
            self.active_connections.clear()
    
def create_connection(
    connection_id: str,
    websocket: WebSocketTransport,
    chain_name: str,
    auth_token: str | None = None,
    *,
    authorize_chain: Callable[[str], bool] | None = None,
    authorize_resource: Callable[[str, bool], bool] | None = None,
) -> WebSocketConnection:
    """Create a new WebSocket connection object."""
    metadata: dict[str, object] = {"auth_token": auth_token} if auth_token else {}
    subscription = WebSocketSubscription(
        subscription_id=connection_id,
        chain_name=chain_name,
        metadata=metadata
    )
    return WebSocketConnection(
        connection_id,
        websocket,
        subscription,
        authorize_chain=authorize_chain,
        authorize_resource=authorize_resource,
    )
