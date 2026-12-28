"""
World State tracking for HieraChain Ledger.

Tracks current entity states by ingesting finalized blocks.
Provides entity queries and a diagnostic Merkle root of the current projection.
Cross-level proofs commit the latest block's event Merkle root instead.
"""

import logging
import threading
from _thread import LockType
from collections import deque
from collections.abc import Iterable, Mapping
from copy import deepcopy
from typing import Protocol, TypedDict

from hierachain.core.merkle_tree import MerkleTree

logger = logging.getLogger(__name__)


class EntityState(TypedDict):
    entity_id: str
    last_event: object
    last_timestamp: object
    last_details: object
    event_count: int


class _EventBlock(Protocol):
    def to_event_list(self) -> Iterable[Mapping[str, object]]:
        ...


class WorldState:
    MAX_APPLIED_BLOCK_HISTORY = 4096

    """
    Tracks current state of entities after block processing.

    Updated automatically when blocks are finalized via apply_block().
    The projection root is separate from the block event root anchored by proofs.
    Callers rebuilding a projection must clear it and apply each block once.
    """

    def __init__(self) -> None:
        self._states: dict[str, EntityState] = {}
        self._applied_blocks: set[tuple[int, str]] = set()
        self._applied_block_order: deque[tuple[int, str]] = deque()
        self._lock: LockType = threading.Lock()

    def apply_block(self, block: _EventBlock) -> None:
        events = block.to_event_list()
        block_hash = getattr(block, "hash", None)
        block_key = (
            (getattr(block, "index", -1), block_hash)
            if isinstance(block_hash, str) and block_hash
            else None
        )
        with self._lock:
            if block_key is not None and block_key in self._applied_blocks:
                return
            for event in events:
                entity_id = event.get("entity_id")
                if not isinstance(entity_id, str):
                    continue
                current = self._states.get(entity_id)
                self._states[entity_id] = self._compute_new_state(entity_id, current, event)
            if block_key is not None and block_key not in self._applied_blocks:
                self._applied_blocks.add(block_key)
                self._applied_block_order.append(block_key)
                while len(self._applied_block_order) > self.MAX_APPLIED_BLOCK_HISTORY:
                    self._applied_blocks.discard(self._applied_block_order.popleft())

    def get_entity_state(self, entity_id: str) -> EntityState | None:
        """Return an independent snapshot for one entity."""
        with self._lock:
            state = self._states.get(entity_id)
            return deepcopy(state) if state is not None else None

    def get_all_states(self) -> dict[str, EntityState]:
        """Return an independent snapshot of all entity states."""
        with self._lock:
            return deepcopy(self._states)

    def get_state_root(self) -> str:
        """Return the entity projection root; this is not the cross-level proof root."""
        with self._lock:
            if not self._states:
                return "0" * 64
            snapshot = dict(self._states)
        sorted_items = sorted(snapshot.items())
        leaves = [
            {"entity_id": eid, **state}
            for eid, state in sorted_items
        ]
        return MerkleTree(leaves).get_root()

    def state_count(self) -> int:
        with self._lock:
            return len(self._states)

    def restore(
        self, states: Mapping[str, EntityState], tip_index: int, tip_hash: str
    ) -> None:
        with self._lock:
            self._states = deepcopy(dict(states))
            self._applied_blocks = {(tip_index, tip_hash)} if tip_hash else set()
            self._applied_block_order = deque(self._applied_blocks)

    def clear(self) -> None:
        with self._lock:
            self._states.clear()
            self._applied_blocks.clear()
            self._applied_block_order.clear()

    @staticmethod
    def _compute_new_state(
        entity_id: str,
        current: EntityState | None,
        event: Mapping[str, object],
    ) -> EntityState:
        return {
            "entity_id": entity_id,
            "last_event": event.get("event"),
            "last_timestamp": event.get("timestamp"),
            "last_details": deepcopy(event.get("details")),
            "event_count": 1 if current is None else current["event_count"] + 1,
        }
