"""
Tests for data consistency in the Block class.

This test suite is designed to ensure that the Block class handles data
correctly and consistently.
"""

import os
import sys

import pyarrow as pa

from hierachain.core import Block
from tests.support.clock import FIXED_NOW

# Ensure project root is in path
sys.path.append(os.getcwd())


def create_test_block() -> Block:
    events = [
        {
            "entity_id": "test_entity_1",
            "event": "creation",
            "timestamp": FIXED_NOW,
            "details": {"foo": "bar"}
        },
        {
            "entity_id": "test_entity_1",
            "event": "update",
            "timestamp": FIXED_NOW,
            "details": {"foo": "baz"},
            "updates": {"status": "updated"}
        }
    ]
    return Block(index=1, events=events, previous_hash="0"*64)

def test_block_arrow_interop() -> None:
    """Test that Block correctly converts Arrow data to python dicts."""
    block = create_test_block()
    
    assert isinstance(block._events, pa.Table)
    
    events_list = block.to_event_list()
    assert isinstance(events_list, list)
    assert len(events_list) == 2
    assert isinstance(events_list[0], dict)
    assert events_list[0]['entity_id'] == "test_entity_1"

