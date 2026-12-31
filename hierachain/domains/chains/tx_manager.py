"""
Two-phase-commit (2PC) transaction manager for HieraChain Ledger.
"""

import copy
import logging
import time
from collections import deque
from collections.abc import Mapping
from typing import TypedDict

logger = logging.getLogger(__name__)


class PendingTransaction(TypedDict):
    payload: dict[str, object]
    is_source: bool
    recovery_commit: bool
    timestamp: float


class TransactionManager:
    MAX_COMMITTED_HISTORY = 4096

    """Manages two-phase-commit (2PC) transaction lifecycle."""

    def __init__(self) -> None:
        self._pending: dict[str, PendingTransaction] = {}
        self._committed: set[str] = set()
        self._committed_order: deque[str] = deque()

    @property
    def pending_transactions(self) -> dict[str, PendingTransaction]:
        """Return a detached snapshot of pending transactions."""
        return copy.deepcopy(self._pending)

    @property
    def committed_transactions(self) -> set[str]:
        """Transaction IDs committed by this participant in the current process."""
        return set(self._committed)

    def is_committed(self, transaction_id: str) -> bool:
        return transaction_id in self._committed

    def mark_committed(self, transaction_id: str) -> None:
        """Remember a successful commit so repeated acknowledgments are idempotent."""
        if transaction_id in self._committed:
            return
        self._committed.add(transaction_id)
        self._committed_order.append(transaction_id)
        while len(self._committed_order) > self.MAX_COMMITTED_HISTORY:
            self._committed.discard(self._committed_order.popleft())

    def is_prepared(self, transaction_id: str) -> bool:
        return transaction_id in self._pending

    def store_pending(
        self,
        transaction_id: str,
        payload: Mapping[str, object],
        is_source: bool,
        recovery_commit: bool = False,
    ) -> bool:
        """Store an isolated snapshot of a prepared transaction."""
        try:
            payload_snapshot = copy.deepcopy(dict(payload))
        except Exception:
            logger.exception("Could not store prepared transaction %s", transaction_id)
            return False
        self._pending[transaction_id] = {
            "payload": payload_snapshot,
            "is_source": is_source,
            "recovery_commit": recovery_commit,
            "timestamp": time.time(),
        }
        return True

    def mark_recovery_commit(self, transaction_id: str) -> bool:
        """Mark a stored prepare for recovery after a durable COMMIT decision."""
        pending = self._pending.get(transaction_id)
        if pending is None:
            return False
        pending["recovery_commit"] = True
        return True

    def pop_pending(self, transaction_id: str) -> PendingTransaction | None:
        """Remove and return the pending transaction data."""
        return self._pending.pop(transaction_id, None)

    def rollback(self, transaction_id: str) -> bool:
        """Discard prepared state; an absent prepare is an idempotent no-op."""
        if transaction_id in self._committed:
            return False
        self._pending.pop(transaction_id, None)
        return True
