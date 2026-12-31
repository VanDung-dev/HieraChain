"""
Block builder for the HieraChain ordering service.
"""

import threading
import time
from _thread import RLock
from collections.abc import Mapping
from typing import cast

from hierachain.consensus.ordering.types import PendingEvent


class BlockBuilder:
    """Builds blocks from ordered events"""
    
    def __init__(self, config: Mapping[str, object]) -> None:
        self.config: Mapping[str, object] = config
        self.block_size: int = cast(int, config.get("block_size", 100))
        self.batch_timeout: float = cast(float, config.get("batch_timeout", 0.5))
        self.current_batch: list[PendingEvent] = []
        self.current_batch_ids: set[str] = set()
        self.batch_start_time: float = time.time()
        self._lock: RLock = threading.RLock()

    def add_event(self, event: PendingEvent) -> list[dict[str, object]] | None:
        """Add event to current batch."""
        with self._lock:
            if event.event_id in self.current_batch_ids:
                return None

            if not self.current_batch:
                self.batch_start_time = time.time()

            self.current_batch.append(event)
            self.current_batch_ids.add(event.event_id)

            if self.is_batch_ready():
                return self._finalize_batch()

            return None

    def force_create_block(self) -> list[dict[str, object]] | None:
        """Force creation of block from current batch"""
        with self._lock:
            return self._finalize_batch()
    
    def is_batch_ready(self) -> bool:
        """Check if current batch is ready for block creation"""
        with self._lock:
            if not self.current_batch:
                return False
            if len(self.current_batch) >= self.block_size:
                return True
            if (time.time() - self.batch_start_time) >= self.batch_timeout:
                return True
            return False

    def _finalize_batch(self) -> list[dict[str, object]] | None:
        """Return current batch event data and reset"""
        with self._lock:
            if not self.current_batch:
                return None
            events_list = [pending.event_data for pending in self.current_batch]
            self.current_batch.clear()
            self.current_batch_ids.clear()
            self.batch_start_time = time.time()
            return events_list
