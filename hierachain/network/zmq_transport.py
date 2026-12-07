"""
ZeroMQ Transport Layer for HieraChain.

This module implements a high-performance network transport using ZeroMQ (pyzmq).
It provides a `ZmqNode` class that handles:
- Asynchronous message sending (DEALER sockets).
- Message receiving (ROUTER sockets) with identity management.
- Serialization of messages (JSON by default, extensible).
"""

import asyncio
import inspect
import json
import logging
import math
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import TypeAlias, TypedDict, TypeVar

import zmq
import zmq.asyncio

from hierachain.serialization import JSONObject, JSONValue, dumps_json, loads_json

logger = logging.getLogger(__name__)
MAX_REPLAY_ENTRIES = 1000
MAX_NONCE_LENGTH = 128
MAX_MESSAGE_BYTES = 1024 * 1024

_MessageValue = TypeVar("_MessageValue")
MessageHandler: TypeAlias = Callable[[JSONObject, str], Awaitable[None] | None]
MessageValidator: TypeAlias = Callable[[JSONObject, str], bool]


class _PeerAddress(TypedDict):
    address: str
    public_key: bytes | None


class NetworkError(Exception):
    """Base exception for network errors."""


class ZmqNode:
    """
    A ZeroMQ-based network node.
    
    Attributes:
        node_id (str): Unique identifier for this node.
        port (int): The port to bind for listening (ROUTER).
        peers (Dict[str, str]): Mapping of peer_id -> address
                                (e.g., "tcp://127.0.0.1:5001").
    """

    def __init__(
        self,
        node_id: str,
        port: int,
        host: str = "127.0.0.1",
        server_secret_key: bytes | None = None,
        server_public_key: bytes | None = None,
    ) -> None:
        self.node_id: str = node_id
        self.host: str = host
        self.port: int = port
        self.address: str = f"tcp://{host}:{port}"
        self.peers: dict[str, _PeerAddress] = {}  # peer_id -> {address, public_key}
        
        # CurveZMQ keys (Curve25519)
        self.server_secret: bytes | None = server_secret_key
        self.server_public: bytes | None = server_public_key
        
        self.ctx: zmq.asyncio.Context = zmq.asyncio.Context()
        self._stop_event: asyncio.Event = asyncio.Event()
        self._message_handler: MessageHandler | None = None

        # Replay Protection
        self.replay_buffer: set[tuple[float, str]] = set()  # (timestamp, nonce)
        self.peer_replay_buffers: dict[str, set[tuple[float, str]]] = {}
        self._message_validator: MessageValidator | None = None
        self.replay_tolerance: int = 60  # seconds
        
        # Sockets
        self.router: zmq.asyncio.Socket | None = None  # For receiving (bind)
        self.dealer_pool: dict[str, zmq.asyncio.Socket] = {}  # For sending (connect)

    @property
    def stop_event(self) -> asyncio.Event:
        """Get the stop event."""
        return self._stop_event

    @property
    def message_handler(self) -> MessageHandler | None:
        """Get the message handler."""
        return self._message_handler

    def _is_valid_replay(self, message_data: Mapping[str, object]) -> bool:
        """Validate message replay protection."""
        return _is_valid_replay(self, message_data)

    async def start(self) -> None:
        """Start the node: bind listener and start receiver loop."""
        try:
            router = self.ctx.socket(zmq.ROUTER)
            self.router = router
            router.setsockopt(zmq.IDENTITY, self.node_id.encode('utf-8'))
            router.setsockopt(zmq.MAXMSGSIZE, MAX_MESSAGE_BYTES)

            # Enable CurveZMQ for Server (ROUTER)
            if self.server_secret:
                router.setsockopt(zmq.CURVE_SERVER, 1)
                router.setsockopt(zmq.CURVE_SECRETKEY, self.server_secret)
                logger.info("Node %s: Security Enabled (CurveZMQ Server)", self.node_id)

            router.bind(self.address)
            logger.info("Node %s listening on %s", self.node_id, self.address)
            
            # Start receiver loop in background
            asyncio.create_task(_receiver_loop(self))
        except (OSError, ValueError, zmq.ZMQError) as e:
            await self.stop()
            raise NetworkError(f"Failed to start node {self.node_id}: {e}") from e

    async def stop(self) -> None:
        """Stop the node and close sockets."""
        self._stop_event.set()
        
        if self.router:
            self.router.close()
        
        for peer_id, socket in self.dealer_pool.items():
            socket.close()
            
        self.ctx.term()
        logger.info("Node %s stopped", self.node_id)

    def register_peer(
        self, peer_id: str, address: str, public_key: bytes | None = None
    ) -> None:
        """Register a known peer with optional public key."""
        if self.peers.get(peer_id) != {"address": address, "public_key": public_key}:
            socket = self.dealer_pool.pop(peer_id, None)
            if socket is not None:
                socket.close(linger=0)
        self.peers[peer_id] = {
            "address": address,
            "public_key": public_key
        }

    def unregister_peer(self, peer_id: str) -> None:
        """Remove a peer and discard its pending outbound messages."""
        self.peers.pop(peer_id, None)
        self.peer_replay_buffers.pop(peer_id, None)
        socket = self.dealer_pool.pop(peer_id, None)
        if socket is not None:
            socket.close(linger=0)

    def set_handler(self, handler: MessageHandler) -> None:
        """Set the callback function for processing received messages."""
        self._message_handler = handler

    def set_message_validator(self, validator: MessageValidator) -> None:
        """Authenticate a message before reserving replay state."""
        self._message_validator = validator

    async def send_direct(self, target_peer_id: str, message: dict[str, _MessageValue]) -> bool:
        """
        Send a message directly to a peer.
        
        Args:
            target_peer_id: Destination node ID.
            message: Dictionary message content.
        """
        if target_peer_id not in self.peers:
            logger.error("Unknown peer: %s", target_peer_id)
            return False

        try:
            socket = await _get_or_create_dealer(self, target_peer_id)
            encoded_msg = dumps_json(message).encode("utf-8")
            await socket.send(encoded_msg)
            return True
        except (NetworkError, OSError, TypeError, ValueError, zmq.ZMQError) as e:
            logger.error("Failed to send to %s: %s", target_peer_id, e)
            return False

    async def broadcast(
        self, message: dict[str, _MessageValue], exclude: list[str] | None = None
    ) -> None:
        """Broadcast message to all registered peers."""
        exclude = exclude or []
        for peer_id in tuple(self.peers):
            if peer_id not in exclude:
                await self.send_direct(peer_id, message)

        # networking helpers are defined as module-level functions below


def _is_valid_replay(
    node: ZmqNode, message_data: Mapping[str, object], buffer: set[tuple[float, str]] | None = None,
) -> bool:
    """
    Check if message is a replay.
    Returns True if valid (not a replay), False otherwise.
    """
    replay_buffer = node.replay_buffer if buffer is None else buffer
    timestamp = message_data.get("timestamp")
    nonce = message_data.get("nonce")

    if timestamp is None:
        logger.warning("Message missing timestamp")
        return False

    if nonce is None:
        logger.warning("Message missing nonce")
        return False

    if not isinstance(nonce, str) or not 0 < len(nonce) <= MAX_NONCE_LENGTH:
        logger.warning("Invalid message nonce")
        return False

    now = time.time()
    if not isinstance(timestamp, (str, int, float, bytes, bytearray)):
        logger.warning("Invalid message timestamp")
        return False
    try:
        ts_val = float(timestamp)
    except (TypeError, ValueError, OverflowError):
        logger.warning("Invalid message timestamp")
        return False

    if not math.isfinite(ts_val) or abs(now - ts_val) > node.replay_tolerance:
        logger.warning(
            "Message timestamp out of tolerance: %s (now=%s)", ts_val, now
        )
        return False

    entry = (ts_val, nonce)
    if entry in replay_buffer:
        logger.warning("Replay detected: %s", nonce)
        return False

    if len(replay_buffer) >= MAX_REPLAY_ENTRIES:
        cutoff = now - node.replay_tolerance
        expired = {e for e in replay_buffer if e[0] < cutoff}
        replay_buffer.difference_update(expired)
        if len(replay_buffer) >= MAX_REPLAY_ENTRIES:
            logger.warning("Replay buffer full; rejecting message")
            return False

    replay_buffer.add(entry)

    return True


async def _get_or_create_dealer(node: ZmqNode, peer_id: str) -> zmq.asyncio.Socket:
    """Get or create a DEALER socket for a peer."""
    if peer_id in node.dealer_pool:
        return node.dealer_pool[peer_id]

    peer_info = node.peers[peer_id]
    address = peer_info["address"]
    peer_public_key: bytes | None = peer_info.get("public_key")

    socket = node.ctx.socket(zmq.DEALER)
    socket.setsockopt(zmq.IDENTITY, node.node_id.encode('utf-8'))

    if node.server_secret and node.server_public and peer_public_key:
        key_len = len(peer_public_key)
        try:
            logger.debug("Setting CURVE keys for peer %s", peer_id)
            socket.setsockopt(zmq.CURVE_SERVERKEY, peer_public_key)
            socket.setsockopt(zmq.CURVE_PUBLICKEY, node.server_public)
            socket.setsockopt(zmq.CURVE_SECRETKEY, node.server_secret)
        except (ValueError, zmq.ZMQError) as e:
            logger.error(
                "Failed to set CURVE keys for %s: %s (key length: %d)",
                peer_id, e, key_len
            )
            raise

    logger.info("Connecting to peer %s at %s", peer_id, address)
    socket.connect(address)

    node.dealer_pool[peer_id] = socket
    return socket


async def _receiver_loop(node: ZmqNode) -> None:
    """
    Main receiver loop for handling incoming messages.
    Continues until the stop event is set.
    """
    while not node.stop_event.is_set():
        try:
            await _receive_once(node)
        except Exception as e:
            should_continue = await _handle_receiver_error(node, e)
            if not should_continue:
                break


async def _receive_once(node: ZmqNode) -> None:
    """Receive a single message and process it."""
    router = node.router
    if router is None:
        raise NetworkError("Router socket is not initialized")
    msg_parts = []
    frame_count: int = 0
    oversized: bool = False
    while True:
        frame = await router.recv()
        frame_count += 1
        if frame_count > 2 or len(frame) > MAX_MESSAGE_BYTES:
            oversized = True
            msg_parts.clear()
        elif not oversized:
            msg_parts.append(frame)
        if not router.getsockopt(zmq.RCVMORE):
            break
    if not oversized:
        await _handle_received_message(node, msg_parts)


async def _handle_receiver_error(node: ZmqNode, e: Exception) -> bool:
    """Handle errors in the receiver loop."""
    if isinstance(e, zmq.ZMQError):
        if not node.stop_event.is_set():
            logger.error("ZMQ Receive error: %s", e)
        return False

    logger.error("Unexpected error in receiver loop: %s", e)
    await asyncio.sleep(1)
    return True


async def _handle_received_message(node: ZmqNode, msg_parts: list[bytes]) -> None:
    """Handle a received message."""
    if len(msg_parts) != 2 or len(msg_parts[0]) > 255 or len(msg_parts[1]) > MAX_MESSAGE_BYTES:
        return

    try:
        sender_id = msg_parts[0].decode('utf-8')
        message_str = msg_parts[-1].decode('utf-8')
        message_data = loads_json(message_str)

        await _process_message_data(node, message_data, sender_id)
    except (UnicodeDecodeError, json.JSONDecodeError):
        logger.warning("Received invalid message format or encoding")
    except Exception as e:
        logger.error("Error processing message parts: %s", e)


async def _process_message_data(
    node: ZmqNode, message_data: JSONValue, sender_id: str,
) -> None:
    """Process received message data."""
    if not isinstance(message_data, dict):
        return
    validator = node._message_validator
    if validator is not None:
        if not validator(message_data, sender_id):
            return
    elif sender_id not in node.peers:
        # Plain transport has no identity verifier; only configured peers enter.
        return
    if sender_id not in node.peer_replay_buffers and len(node.peer_replay_buffers) >= MAX_REPLAY_ENTRIES:
        return
    buffer = node.peer_replay_buffers.setdefault(sender_id, set())
    if not _is_valid_replay(node, message_data, buffer):
        return

    handler = node.message_handler
    if handler is None:
        return

    try:
        if inspect.iscoroutinefunction(handler):
            await handler(message_data, sender_id)
        else:
            handler(message_data, sender_id)
    except Exception as e:
        logger.error("Error in message handler: %s", e)
