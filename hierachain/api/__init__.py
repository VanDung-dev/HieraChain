"""
API module for HieraChain Ledger
"""

from typing import TYPE_CHECKING

from hierachain.api import admin, business, ledger
from hierachain.api.websocket.manager import (
    WebSocketConnection,
    WebSocketManager,
    WebSocketMessageType,
    WebSocketSubscription,
)

if TYPE_CHECKING:
    from hierachain.api.server import app, create_app


def __getattr__(name: str) -> object:
    """Load server exports only when requested, keeping client imports independent."""
    if name in {"app", "create_app"}:
        from hierachain.api import server

        return getattr(server, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
    'WebSocketConnection',
    'WebSocketManager',
    'WebSocketMessageType',
    'WebSocketSubscription',
    'admin',
    'app',
    'business',
    'create_app',
    'ledger'
]
