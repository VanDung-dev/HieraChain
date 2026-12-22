"""
Merkle Tree implementation for HieraChain Ledger.

Provides Merkle Tree construction, hash computation, and standalone
picklable hash functions for multiprocessing support.
"""

import hashlib
from collections.abc import Mapping, Sequence
from typing import TypeVar

from hierachain.config.serialization import dumps_canonical_json

_Value = TypeVar("_Value")


def serialize_event_payload(event: Mapping[str, object]) -> bytes:
    """Serialize the semantic event fields used in both storage and Merkle leaves."""
    payload = {}
    for key, value in event.items():
        if isinstance(value, (bytes, bytearray)):
            continue
        if key == "details" and isinstance(value, list):
            try:
                value = dict(value)
            except (TypeError, ValueError):
                pass
        payload[key] = value
    return dumps_canonical_json(payload)


def compute_hash_standalone(data_string: str) -> str:
    return hashlib.sha256(data_string.encode()).hexdigest()


def compute_leaves_from_events_standalone(events: Sequence[Mapping[str, object]]) -> list[str]:
    leaves = []
    for event in events:
        data_bytes = serialize_event_payload(event)
        leaves.append(hashlib.sha256(data_bytes).hexdigest())
    return leaves


def generate_hash(data: str | dict[str, _Value]) -> str:
    if isinstance(data, dict):
        data_bytes = dumps_canonical_json(data)
        return hashlib.sha256(data_bytes).hexdigest()
    else:
        return compute_hash_standalone(str(data))


class MerkleTree:
    __slots__ = ('leaves', 'root')

    def __init__(
        self,
        data_list: Sequence[str | dict[str, _Value]] | None = None,
        leaves: list[str] | None = None
    ) -> None:
        if leaves is not None:
            self.leaves: list[str] = leaves
        elif data_list is not None:
            self.leaves = [generate_hash(data) for data in data_list]
        else:
            self.leaves = []
        self.root: str = self._build_tree(self.leaves)

    @staticmethod
    def _build_tree(nodes: list[str]) -> str:
        if not nodes:
            return hashlib.sha256(b"").hexdigest()
        
        current_level: list[str] = nodes
        while len(current_level) > 1:
            new_level = []
            for i in range(0, len(current_level), 2):
                if i + 1 < len(current_level):
                    left = current_level[i]
                    right = current_level[i+1]
                    combined = b"\x01" + left.encode() + right.encode()
                    new_level.append(hashlib.sha256(combined).hexdigest())
                else:
                    new_level.append(current_level[i])
            current_level = new_level
            
        return current_level[0]

    def get_root(self) -> str:
        return self.root
