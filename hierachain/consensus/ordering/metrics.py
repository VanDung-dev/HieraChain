"""
Ordering metrics and statistics for the HieraChain ordering service.
"""

import threading
from _thread import LockType
from typing import TypedDict


class OrderingStatistics(TypedDict):
    events_received: int
    events_certified: int
    events_rejected: int
    blocks_created: int
    average_batch_size: float
    average_processing_time: float
    total_latency: float
    events_committed: int


class OrderingMetrics:
    """Collector for ordering service statistics and metrics"""
    def __init__(self) -> None:
        self.statistics: OrderingStatistics = {
            "events_received": 0,
            "events_certified": 0,
            "events_rejected": 0,
            "blocks_created": 0,
            "average_batch_size": 0.0,
            "average_processing_time": 0.0,
            "total_latency": 0.0,
            "events_committed": 0
        }
        self._lock: LockType = threading.Lock()

    def record_received(self) -> None:
        with self._lock:
            self.statistics["events_received"] += 1

    def record_certified(self) -> None:
        with self._lock:
            self.statistics["events_certified"] += 1

    def record_rejected(self) -> None:
        with self._lock:
            self.statistics["events_rejected"] += 1

    def record_block_created(self, event_count: int, block_latency: float) -> None:
        with self._lock:
            self.statistics["blocks_created"] += 1
            self.statistics["total_latency"] += block_latency
            self.statistics["events_committed"] += event_count

            if self.statistics["events_committed"] > 0:
                self.statistics["average_processing_time"] = (
                    self.statistics["total_latency"] / self.statistics["events_committed"]
                )

            blocks = self.statistics["blocks_created"]
            prev_avg = self.statistics["average_batch_size"]
            total_events = prev_avg * (blocks - 1) + event_count
            self.statistics["average_batch_size"] = total_events / blocks

    def get_stats(self) -> OrderingStatistics:
        with self._lock:
            return self.statistics.copy()
