"""
Unit tests for ZMQ transport layer replay protection mechanism.

Tests cover validation of message timestamps, nonce uniqueness and automatic
cleanup of expired entries from the replay buffer.
"""

import time
import uuid

import pytest

from hierachain.network import ZmqNode


@pytest.fixture
def node():
    node = ZmqNode("test_node", 5000)
    return node

def test_valid_fresh_message(node) -> None:
    msg = {
        "timestamp": time.time(),
        "nonce": str(uuid.uuid4()),
        "content": "hello"
    }
    assert node._is_valid_replay(msg)
    assert len(node.replay_buffer) == 1

def test_missing_timestamp(node) -> None:
    msg = {
        "nonce": str(uuid.uuid4()),
        "content": "hello"
    }
    assert not node._is_valid_replay(msg)

def test_missing_nonce(node) -> None:
    msg = {
        "timestamp": time.time(),
        "content": "hello"
    }
    assert not node._is_valid_replay(msg)

def test_duplicate_nonce(node) -> None:
    nonce = str(uuid.uuid4())
    msg = {
        "timestamp": time.time(),
        "nonce": nonce,
        "content": "hello"
    }
    # First send is valid
    assert node._is_valid_replay(msg)

    # Second send with same nonce is invalid
    assert not node._is_valid_replay(msg)

def test_old_message_rejection(node) -> None:
    old_time = time.time() - (node.replay_tolerance + 10)
    msg = {
        "timestamp": old_time,
        "nonce": str(uuid.uuid4()),
        "content": "old"
    }
    assert not node._is_valid_replay(msg)

def test_future_message_rejection(node) -> None:
    # Assuming tolerance applies to future too (abs check)
    future_time = time.time() + (node.replay_tolerance + 10)
    msg = {
        "timestamp": future_time,
        "nonce": str(uuid.uuid4()),
        "content": "future"
    }
    assert not node._is_valid_replay(msg)

def test_buffer_cleanup(node) -> None:
    old_ts = time.time() - (node.replay_tolerance + 10)
    old_entry = (old_ts, "old_nonce")
    node.replay_buffer.add(old_entry)

    for i in range(1002):
        msg = {"timestamp": time.time(), "nonce": f"new_{i}"}
        node._is_valid_replay(msg)

    assert old_entry not in node.replay_buffer
