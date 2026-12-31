"""
WebSocket Endpoints for HieraChain

This module provides FastAPI WebSocket endpoints for real-time
bidirectional communication with HieraChain clients.
"""

import json
import logging
import time
import uuid
from collections import deque
from collections.abc import Mapping
from typing import cast

from fastapi import (
    APIRouter,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from starlette.requests import HTTPConnection
from starlette.websockets import WebSocketState

from hierachain.api.ledger.access import authenticated_user_id
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.api.websocket.manager import WebSocketMessageType, WebSocketStats, ws_manager
from hierachain.config.serialization import JSONObject, JSONValue, dumps_json, loads_json, require_json_object
from hierachain.config.settings import get_settings
from hierachain.security.verify.api_key_verifier import ResourcePermissionChecker

logger = logging.getLogger(__name__)

_WS_MESSAGE_LIMIT = 60
_WS_MESSAGE_WINDOW_SECONDS = 10.0
_WS_MESSAGE_MAX_BYTES = 65536
_WS_MESSAGE_TIMES: dict[str, deque[float]] = {}

# Create router
router = APIRouter()

@router.websocket("/ws")
async def websocket_endpoint(
    websocket: WebSocket, chain_name: str = Query("all")
) -> None:
    """
    Main WebSocket endpoint for real-time communication.
    
    Query Parameters:
        chain_name: Chain to subscribe to (default: "all")
        
    Client Messages:
        - {"type": "subscribe", "chain_name": "...", "event_types": ["..."]}
        - {"type": "unsubscribe"}
        - {"type": "ping"}
        
    Server Messages:
        - {"type": "block_added", "chain_name": "...", "data": {...}}
        - {"type": "event", "chain_name": "...", "data": {...}}
        - {"type": "chain_status", "chain_name": "...", "data": {...}}
        - {"type": "error", "message": "..."}
        - {"type": "pong"}
    """
    connection_id = uuid.uuid4().hex

    auth_context, authenticated = await _authenticate_connection(websocket)
    if not authenticated:
        await websocket.close(code=1008, reason="Authentication required")
        return
    if not _has_stream_permissions(auth_context):
        await websocket.close(
            code=1008,
            reason="WebSocket streaming requires chains and events permissions",
        )
        return

    try:
        allowed: bool = _can_stream_chain(chain_name, auth_context)
    except Exception:
        logger.exception("Could not authorize WebSocket chain subscription")
        allowed = False
    if not allowed:
        await websocket.close(code=1008, reason="Access to this chain is not permitted")
        return
    
    # Accept the connection
    await websocket.accept()
    
    try:
        # Connect to manager
        await ws_manager.connect(
            connection_id=connection_id,
            websocket=websocket,
            chain_name=chain_name,
            authorize_chain=lambda name: _can_stream_chain(name, auth_context),
            authorize_resource=lambda name, is_channel: _can_deliver(name, is_channel, auth_context),
        )
        
        # Send welcome message
        await _send_welcome_message(websocket, connection_id, chain_name)
        
        # Message loop
        await _message_loop(websocket, connection_id, auth_context)
        
    except Exception as e:
        logger.error("WebSocket error: %s", e)
        await websocket.close(code=1008, reason="Chain access is unavailable")
        
    finally:
        # Cleanup
        await ws_manager.disconnect(connection_id)


async def _authenticate_connection(connection: HTTPConnection) -> tuple[dict[str, object] | None, bool]:
    """Authenticate a stream or status request with the app's configured verifier."""
    verifier = getattr(connection.app.state, "auth_verifier", None)
    auth_required = get_settings().AUTH_ENABLED
    if verifier is None:
        return None, not auth_required
    if not verifier.enabled:
        return None, not auth_required

    try:
        auth_context = await verifier(connection)
    except HTTPException:
        return None, False
    except Exception:
        logger.error("WebSocket authentication failed")
        return None, False
    if auth_context is None and auth_required:
        return None, False
    return auth_context, True


def _has_stream_permissions(auth_context: dict[str, object] | None) -> bool:
    """The current stream sends both blocks and events to each chain subscriber."""
    if auth_context is None:
        return True
    return all(
        ResourcePermissionChecker.has_permission(auth_context, permission)
        for permission in ("chains", "events")
    )


async def _send_welcome_message(websocket: WebSocket, connection_id: str, chain_name: str | None) -> None:
    """Send welcome message to new connection."""
    await websocket.send_text(dumps_json({
        "type": "connected",
        "connection_id": connection_id,
        "message": "Connected to HieraChain WebSocket",
        "chain_name": chain_name
    }))


async def _message_loop(
    websocket: WebSocket, connection_id: str, auth_context: dict[str, object] | None = None
) -> None:
    """Main message loop - handles receiving and processing messages."""
    try:
        while websocket.application_state is websocket.client_state is WebSocketState.CONNECTED:
            try:
                await _process_single_message(websocket, connection_id, auth_context)
            except WebSocketDisconnect:
                break
            except Exception as e:
                logger.error("Error handling message: %s", e)
                await _send_json_error(connection_id, "An internal error occurred")
    finally:
        _WS_MESSAGE_TIMES.pop(connection_id, None)


async def _process_single_message(
    websocket: WebSocket, connection_id: str, auth_context: dict[str, object] | None = None
) -> None:
    """Process a single incoming message."""
    # Receive message from client
    data = await websocket.receive_text()
    if len(data) > _WS_MESSAGE_MAX_BYTES:
        await _send_json_error(connection_id, "Message too large")
        return
    now = time.monotonic()
    times = _WS_MESSAGE_TIMES.setdefault(connection_id, deque())
    while times and times[0] <= now - _WS_MESSAGE_WINDOW_SECONDS:
        times.popleft()
    times.append(now)
    if len(times) > _WS_MESSAGE_LIMIT:
        await _send_json_error(connection_id, "Rate limit exceeded")
        raise WebSocketDisconnect(code=4429)
    
    # Parse JSON
    message = _parse_message(data)
    if message is None:
        await _send_json_error(connection_id, "Invalid JSON")
        return
    
    # Handle message
    await handle_websocket_message(connection_id, require_json_object(message), websocket, auth_context)


def _parse_message(data: str) -> JSONValue:
    """Parse incoming JSON message."""
    try:
        return loads_json(data)
    except json.JSONDecodeError:
        return None


async def _send_json_error(connection_id: str, message: str) -> None:
    """Send error message to connection."""
    await ws_manager.send_to_connection(connection_id, {
        "type": WebSocketMessageType.ERROR,
        "message": message
    })


async def handle_websocket_message(
    connection_id: str,
    message: JSONObject,
    _websocket: WebSocket,
    auth_context: dict[str, object] | None = None,
) -> None:
    """
    Handle incoming WebSocket messages from clients.
    
    Args:
        connection_id: Connection identifier
        message: Parsed message from client
        _websocket: WebSocket connection
    """
    msg_type = message.get("type", "")
    
    # Handle different message types
    if msg_type == "subscribe":
        await handle_subscribe(connection_id, message, auth_context)
        
    elif msg_type == "unsubscribe":
        await handle_unsubscribe(connection_id)
        
    elif msg_type == "ping":
        await ws_manager.send_to_connection(connection_id, {
            "type": WebSocketMessageType.PONG,
            "timestamp": message.get("timestamp")
        })
        
    elif msg_type == "get_stats":
        # Return connection statistics
        stats = _scoped_stats(auth_context)
        await ws_manager.send_to_connection(connection_id, {
            "type": "stats",
            "data": stats
        })
        
    elif msg_type == "get_connection_info":
        # Return this connection's info
        info = ws_manager.get_connection_info(connection_id)
        await ws_manager.send_to_connection(connection_id, {
            "type": "connection_info",
            "data": info
        })
        
    else:
        await ws_manager.send_to_connection(connection_id, {
            "type": WebSocketMessageType.ERROR,
            "message": f"Unknown message type: {msg_type}"
        })


async def handle_subscribe(
    connection_id: str, message: JSONObject, auth_context: dict[str, object] | None = None
) -> None:
    """Handle subscription request"""
    if not _has_stream_permissions(auth_context):
        await ws_manager.send_to_connection(connection_id, {
            "type": WebSocketMessageType.ERROR,
            "message": "WebSocket subscriptions require chains and events permissions",
        })
        return

    chain_name = message.get("chain_name", "all")
    event_types = message.get("event_types", [])
    if not isinstance(chain_name, str):
        raise TypeError("chain_name must be a string")
    if isinstance(event_types, list) and not all(isinstance(value, str) for value in event_types):
        raise TypeError("event_types must contain strings")
    
    success = await ws_manager.subscribe(
        connection_id=connection_id,
        chain_name=chain_name,
        event_types=cast(list[str], event_types) if isinstance(event_types, list) else [],
    )
    
    if success:
        await ws_manager.send_to_connection(connection_id, {
            "type": "subscribed",
            "chain_name": chain_name,
            "event_types": event_types
        })
    else:
        await ws_manager.send_to_connection(connection_id, {
            "type": WebSocketMessageType.ERROR,
            "message": "Failed to subscribe"
        })


async def handle_unsubscribe(connection_id: str) -> None:
    """Handle unsubscription request"""
    success = await ws_manager.unsubscribe(connection_id)
    
    if success:
        await ws_manager.send_to_connection(connection_id, {
            "type": "unsubscribed",
            "message": "Unsubscribed from all channels"
        })
    else:
        await ws_manager.send_to_connection(connection_id, {
            "type": WebSocketMessageType.ERROR,
            "message": "Failed to unsubscribe"
        })


@router.get("/ws/status", response_model=None)
async def websocket_status(request: Request) -> dict[str, str | WebSocketStats]:
    """Get WebSocket server status and statistics"""
    auth_context, authenticated = await _authenticate_connection(request)
    if not authenticated:
        raise HTTPException(status_code=401, detail="Authentication required")
    if auth_context is not None and not ResourcePermissionChecker.has_permission(auth_context, "chains"):
        raise HTTPException(status_code=403, detail="WebSocket status requires chains permission")
    stats = _scoped_stats(auth_context)
    return {
        "status": "running",
        "stats": stats
    }


def _scoped_stats(auth_context: dict[str, object] | None) -> WebSocketStats:
    stats = ws_manager.get_stats()
    stats["chains"] = {
        name: count for name, count in stats["chains"].items()
        if _can_stream_chain(name, auth_context)
    }
    return stats


def _can_stream_chain(chain_name: str, auth_context: Mapping[str, object] | None) -> bool:
    if chain_name == "all":
        return True
    manager = get_hierarchy_manager()
    user_id = authenticated_user_id(auth_context)
    channel_access = manager.can_access_channel(chain_name, user_id)
    if channel_access:
        return True
    if (
        channel_access is False
        and manager.get_sub_chain(chain_name) is None
        and chain_name != manager.main_chain.name
    ):
        return False
    return manager.can_access_chain(chain_name, user_id, "read")


def _can_deliver(name: str, is_channel: bool, auth_context: Mapping[str, object] | None) -> bool:
    manager = get_hierarchy_manager()
    user_id = authenticated_user_id(auth_context)
    if is_channel:
        return manager.can_access_channel(name, user_id) is True
    return manager.can_access_chain(name, user_id, "read")
