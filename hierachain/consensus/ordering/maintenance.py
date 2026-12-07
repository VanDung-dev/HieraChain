"""
Ordering maintenance and emergency operations for the HieraChain ordering service.
"""

import logging
import queue
from _thread import RLock
from typing import TYPE_CHECKING

from hierachain.consensus.ordering.types import OrderingStatus
from hierachain.consensus.ordering.utils import dump_forensic_data

if TYPE_CHECKING:
    from hierachain.consensus.ordering.lifecycle import OrderingLifecycleHost

logger = logging.getLogger(__name__)


class OrderingMaintenance:
    """Handles emergency and maintenance operations for the ordering service"""

    def __init__(self, service: "OrderingLifecycleHost") -> None:
        self.service: OrderingLifecycleHost = service
        self._status_lock: RLock = service._commit_lock

    def lockdown(self, reason: str = "Unspecified maintenance") -> bool:
        """Wait for an in-flight commit, then freeze ordering until resumed."""
        with self._status_lock:
            if self.service.should_stop.is_set():
                return False
            if self.service.status == OrderingStatus.LOCKDOWN:
                return True

            logger.critical("SYSTEM LOCKDOWN INITIATED: %s", reason)
            self.service.status = OrderingStatus.LOCKDOWN

            # Capture current state for forensic analysis
            dump_forensic_data(self.service.pending_events, self.service.event_pool)
            return True

    def resume(self) -> bool:
        """Attempt to resume operations from lockdown/maintenance"""
        with self._status_lock:
            if self.service.should_stop.is_set():
                return False
            if self.service._recovering:
                if self.service.status == OrderingStatus.LOCKDOWN:
                    self.service.status = OrderingStatus.MAINTENANCE
                    return True
                return False
            if self.service.status == OrderingStatus.ACTIVE:
                return True

            logger.info("Resuming ordering operations...")
            self.service.status = OrderingStatus.ACTIVE
            return True

    def flush_pool(self) -> int:
        """Clear all pending events from the pool (emergency use only)"""
        count: int = 0
        while not self.service.event_pool.empty():
            try:
                self.service.event_pool.get_nowait()
                self.service.event_pool.task_done()
                count += 1
            except queue.Empty:
                break
        
        self.service.pending_events.clear()
        logger.warning("Event pool flushed. %d events discarded.", count)
        return count
