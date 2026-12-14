"""Two-phase-commit participant behavior for :class:`DomainChain`.

Kept as a mixin so the public ``DomainChain`` API is unchanged while the
transaction lifecycle code lives in its own module.
"""

import copy
import logging
import threading
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING

from hierachain.core.event_contract import (
    EventStorageError,
    bound_internal_event_id,
    validate_storable_event,
)
from hierachain.domains.chains.base_chain import BaseChain
from hierachain.domains.chains.tx_manager import TransactionManager
from hierachain.domains.events.base_event import BaseEvent
from hierachain.journal.journal import EventJournal

if TYPE_CHECKING:
    from hierachain.journal.journal import EventJournal

logger = logging.getLogger(__name__)


class TransactionOperationsMixin(BaseChain):
    """Prepare/commit/rollback handling for cross-chain 2PC participants."""

    _tx_manager: TransactionManager
    _tx_commit_lock: threading.RLock

    def shutdown(self) -> None:
        journal = getattr(self, "_reservation_journal", None)
        if journal is not None:
            try:
                journal.close()
            except Exception:
                logger.debug("Could not close 2PC reservation journal for %s", self.name)
            self._reservation_journal = None
        super().shutdown()

    def add_domain_event(
        self,
        event: BaseEvent,
        *,
        transaction_id: str | None = None,
        transaction_step: str | None = None,
    ) -> bool:
        if transaction_id is None or not self._transaction_is_active(transaction_id):
            blocker = self._open_reservation_for_entity(event.entity_id, exclude_tx=transaction_id)
            if blocker is not None:
                logger.warning(
                    "Rejected manual operation on %s: entity reserved by 2PC transaction %s",
                    event.entity_id, blocker,
                )
                return False
        return super().add_domain_event(
            event, transaction_id=transaction_id, transaction_step=transaction_step
        )

    def _ensure_reservation_journal(self) -> "EventJournal | None":
        journal = getattr(self, "_reservation_journal", None)
        if journal is not None:
            return journal
        ordering_journal = getattr(
            getattr(self, "ordering_service", None), "journal", None
        )
        real_ordering_journal = (
            ordering_journal is not None
            and callable(getattr(ordering_journal, "log_event", None))
            and callable(getattr(ordering_journal, "read_since", None))
            and getattr(ordering_journal, "storage_path", None) is not None
        )
        if not real_ordering_journal:
            self._reservation_stub = True
            return None
        try:
            created = EventJournal(
                storage_dir=str(ordering_journal.storage_path),
                active_log_name="tx_reservation_journal.arrow",
            )
        except Exception:
            logger.exception("Could not open 2PC reservation journal for %s", self.name)
            self._reservation_stub = False
            return None
        self._reservation_stub = False
        self._reservation_journal = created
        return created

    def _load_reservations(self) -> bool:
        journal = self._ensure_reservation_journal()
        if journal is None:
            return False
        reservations: dict[str, dict[str, object]] = getattr(self, "_tx_reservations", {})
        read_since = getattr(journal, "read_since", None)
        if not callable(read_since):
            return False
        try:
            records, cursor = read_since(getattr(self, "_tx_reservation_cursor", None))
        except Exception:
            logger.exception("Could not read 2PC reservations for %s", self.name)
            return False
        for record in records:
            if not isinstance(record, dict):
                continue
            tx_id = record.get("transaction_id")
            step = record.get("transaction_step")
            if isinstance(tx_id, str) and step in {"reserve", "release"}:
                state = dict(record)
                state["_open"] = step == "reserve"
                reservations[tx_id] = state
        self._tx_reservations = reservations
        self._tx_reservation_cursor = cursor
        return True

    def _reservation_record(self, transaction_id: str) -> dict[str, object] | None:
        if not self._load_reservations():
            return getattr(self, "_tx_reservations", {}).get(transaction_id)
        return self._tx_reservations.get(transaction_id)

    def _has_reservation(self, transaction_id: str) -> bool:
        return self._reservation_record(transaction_id) is not None

    def _transaction_is_active(self, transaction_id: str) -> bool:
        tx_manager = getattr(self, "_tx_manager", None)
        return (
            (tx_manager is not None and tx_manager.is_prepared(transaction_id))
            or (tx_manager is not None and transaction_id in tx_manager.committed_transactions)
            or self._has_reservation(transaction_id)
        )

    def _open_reservation_for_entity(
        self, entity_id: str, *, exclude_tx: str | None = None
    ) -> str | None:
        tx_manager = getattr(self, "_tx_manager", None)
        pending_by_tx = tx_manager.pending_transactions if tx_manager is not None else {}
        for tx_id, pending in pending_by_tx.items():
            if tx_id == exclude_tx:
                continue
            payload = pending.get("payload")
            if isinstance(payload, dict) and payload.get("entity_id") == entity_id:
                return tx_id
        if not self._load_reservations():
            return None
        markers_loaded = self._load_transaction_event_markers()
        markers = self._transaction_event_markers or {}
        for tx_id, state in self._tx_reservations.items():
            if tx_id == exclude_tx or not state.get("_open"):
                continue
            if state.get("entity_id") != entity_id:
                continue
            if tx_manager is not None and tx_id in tx_manager.committed_transactions:
                continue
            if markers_loaded and (tx_id, "complete") in markers:
                continue
            return tx_id
        return None

    def _reservation_matches(
        self, transaction_id: str, payload: Mapping[str, object], is_source: bool
    ) -> bool | None:
        record = self._reservation_record(transaction_id)
        if record is None:
            return None
        return (
            record.get("entity_id") == payload.get("entity_id")
            and record.get("operation_type") == payload.get("operation_type")
            and record.get("details") == payload.get("details", {})
            and record.get("is_source") is is_source
        )

    def _write_reservation(
        self, transaction_id: str, payload: Mapping[str, object], is_source: bool
    ) -> bool:
        journal = self._ensure_reservation_journal()
        if journal is None:
            return bool(getattr(self, "_reservation_stub", False))
        record: dict[str, object] = {
            "event": "2pc_reservation",
            "event_id": bound_internal_event_id(
                f"2pc-reservation:{self.name}:{transaction_id}"
            ),
            "entity_id": payload.get("entity_id"),
            "operation_type": payload.get("operation_type"),
            "details": copy.deepcopy(payload.get("details", {})),
            "transaction_id": transaction_id,
            "transaction_step": "reserve",
            "is_source": is_source,
            "timestamp": time.time(),
        }
        try:
            written = journal.log_event(record)
        except Exception:
            logger.exception("Could not journal 2PC reservation %s on %s", transaction_id, self.name)
            return False
        if written:
            self._load_reservations()
        return bool(written)

    def _release_reservation(self, transaction_id: str) -> None:
        record = self._reservation_record(transaction_id)
        if record is None:
            return
        journal = self._ensure_reservation_journal()
        if journal is None:
            return
        release = {
            "event": "2pc_reservation",
            "event_id": bound_internal_event_id(f"2pc-release:{self.name}:{transaction_id}"),
            "entity_id": record.get("entity_id"),
            "transaction_id": transaction_id,
            "transaction_step": "release",
            "timestamp": time.time(),
        }
        try:
            if journal.log_event(release):
                self._load_reservations()
        except Exception:
            logger.warning("Could not journal 2PC reservation release for %s", transaction_id)

    def prepare_transaction(
        self,
        transaction_id: str,
        payload: Mapping[str, object],
        is_source: bool = True
    ) -> bool:
        """Prepare once under the participant commit lock."""
        with self._tx_commit_lock:
            return self._prepare_transaction_locked(
                transaction_id, payload, is_source
            )

    def _prepare_transaction_locked(
        self,
        transaction_id: str,
        payload: Mapping[str, object],
        is_source: bool,
    ) -> bool:
        """
        Phase 1: Prepare for a cross-chain transaction.

        Args:
            transaction_id: Unique transaction identifier.
            payload: Transaction details.
            is_source: True if this is the source chain.

        Returns:
            True if prepared successfully.
        """
        if transaction_id in self._tx_manager.committed_transactions:
            return True

        try:
            payload_snapshot = copy.deepcopy(payload)
        except (copy.Error, RecursionError, TypeError):
            return False
        if not isinstance(payload_snapshot, dict):
            return False

        if self._tx_manager.is_prepared(transaction_id):
            pending = self._tx_manager.pending_transactions.get(transaction_id)
            return (
                pending is not None
                and pending.get("payload") == payload_snapshot
                and pending.get("is_source") is is_source
            )

        entity_id = payload_snapshot.get("entity_id")
        if not isinstance(entity_id, str):
            return False

        operation_type = payload_snapshot.get("operation_type")
        if not isinstance(operation_type, str):
            return False

        details = payload_snapshot.get("details", {})
        if not isinstance(details, dict):
            return False

        reservation_match = self._reservation_matches(transaction_id, payload_snapshot, is_source)
        if reservation_match is not None:
            if not reservation_match:
                return False
            return self._tx_manager.store_pending(
                transaction_id, payload_snapshot, is_source
            )
        if self._open_reservation_for_entity(entity_id, exclude_tx=transaction_id) is not None:
            return False

        try:
            validate_storable_event({
                "entity_id": entity_id, "event": "operation_start", "details": details,
                "operation_type": operation_type,
            })
        except EventStorageError:
            return False

        if not self._validate_transaction_payload(entity_id, operation_type, details):
            return False

        if not self._write_reservation(transaction_id, payload_snapshot, is_source):
            return False
        return self._tx_manager.store_pending(
            transaction_id, payload_snapshot, is_source
        )

    def recover_committed_transaction(
        self,
        transaction_id: str,
        payload: Mapping[str, object],
        is_source: bool = True,
    ) -> bool:
        """Restore participant input after the coordinator's durable COMMIT decision."""
        with self._tx_commit_lock:
            if transaction_id in self._tx_manager.committed_transactions:
                return True

            try:
                payload_snapshot = copy.deepcopy(payload)
            except (copy.Error, RecursionError, TypeError):
                return False
            if not isinstance(payload_snapshot, dict):
                return False

            pending = self._tx_manager.pending_transactions.get(transaction_id)
            if pending is not None:
                if (
                    pending.get("payload") != payload_snapshot
                    or pending.get("is_source") is not is_source
                ):
                    return False
                return self._tx_manager.mark_recovery_commit(transaction_id)

            if not self._load_transaction_event_markers():
                return False

            entity_id = payload_snapshot.get("entity_id")
            operation_type = payload_snapshot.get("operation_type")
            details = payload_snapshot.get("details", {})
            if (
                not isinstance(entity_id, str)
                or not isinstance(operation_type, str)
                or not isinstance(details, dict)
            ):
                return False

            markers = self._transaction_event_markers
            if markers is None:
                return False
            if all(
                (transaction_id, step) in markers
                for step in ("start", "complete")
            ):
                return True

            self._tx_manager.store_pending(
                transaction_id,
                payload_snapshot,
                is_source,
                recovery_commit=True,
            )
            return True

    def _validate_transaction_payload(
        self,
        entity_id: str,
        operation_type: str,
        details: Mapping[str, object],
    ) -> bool:
        """Validate domain rules and operation data for a 2PC prepare."""
        validation_op = f"prepare_{operation_type}"
        if not self.validate_domain_rules(entity_id, validation_op):
            return False
        return self.validate_domain_operation(entity_id, operation_type, details)

    def commit_transaction(self, transaction_id: str) -> bool:
        """
        Phase 2: Commit the transaction.

        Args:
            transaction_id: Transaction ID to commit.

        Returns:
            True if committed successfully.
        """
        with self._tx_commit_lock:
            if transaction_id in self._tx_manager.committed_transactions:
                return True

            pending_data = self._tx_manager.pending_transactions.get(transaction_id)
            if pending_data is None:
                if not self._load_transaction_event_markers():
                    return False
                markers: dict[tuple[str, str], dict[str, object] | None] | None = self._transaction_event_markers
                if markers is None:
                    return False
                if all(
                    (transaction_id, step) in markers
                    for step in ("start", "complete")
                ):
                    if not self._transaction_events_ordered(transaction_id):
                        return False
                    self._tx_manager.mark_committed(transaction_id)
                    return True
                return False

            if not self._execute_commit(
                transaction_id, pending_data, reserved=self._has_reservation(transaction_id)
            ):
                return False

            if not callable(getattr(self.ordering_service.journal, "read_since", None)):
                self._transaction_event_markers = None
            if not self._load_transaction_event_markers():
                return False
            markers = self._transaction_event_markers
            if markers is None or not all(
                isinstance(markers.get((transaction_id, step)), dict)
                for step in ("start", "complete")
            ):
                self._transaction_event_markers = None
                return False
            if not self._transaction_events_ordered(transaction_id):
                return False

            self._tx_manager.pop_pending(transaction_id)
            self._tx_manager.mark_committed(transaction_id)
            return True

    def _load_transaction_event_markers(self) -> bool:
        """Load durable 2PC event markers once so participant retries are idempotent."""
        journal = getattr(getattr(self, "ordering_service", None), "journal", None)
        replay = getattr(journal, "replay", None)
        if not callable(replay):
            return False

        read_since = getattr(journal, "read_since", None)
        if self._transaction_event_markers is not None and not callable(read_since):
            return True
        markers: dict[tuple[str, str], dict[str, object] | None] = self._transaction_event_markers or {}
        try:
            if callable(read_since):
                cursor = (
                    getattr(self, "_transaction_journal_cursor", None)
                    if self._transaction_event_markers is not None else None
                )
                events, cursor = read_since(cursor)
            else:
                events, cursor = replay(), None
            for event in events:
                if not isinstance(event, dict):
                    continue
                tx_id = event.get("transaction_id")
                step = event.get("transaction_step")
                if isinstance(tx_id, str) and step in {"start", "complete"}:
                    markers[(tx_id, step)] = event
        except (OSError, RuntimeError, TypeError, ValueError):
            logger.exception("Could not read transaction markers from %s journal", self.name)
            return False

        self._transaction_event_markers = markers
        self._transaction_journal_cursor = cursor
        return True

    def _transaction_events_ordered(self, transaction_id: str) -> bool:
        markers = self._transaction_event_markers
        if markers is None:
            return False

        for step in ("start", "complete"):
            event = markers.get((transaction_id, step))
            if not isinstance(event, dict) or not self._reconcile_journal_event(event):
                return False
            if not self.ordering_service.is_journal_event_ordered(event):
                return False
        return True

    def _reconcile_journal_event(self, event: Mapping[str, object]) -> bool:
        reconcile = getattr(
            getattr(self, "ordering_service", None),
            "reconcile_journal_event",
            None,
        )
        if not callable(reconcile):
            return False
        try:
            return reconcile(event) == event.get("event_id")
        except Exception:
            logger.exception(
                "Could not reconcile transaction event on %s", self.name
            )
            return False

    def _execute_commit(
        self, transaction_id: str, pending_data: Mapping[str, object], *, reserved: bool = False
    ) -> bool:
        """Execute the on-chain operations for a 2PC commit."""
        if not self._load_transaction_event_markers():
            return False

        payload = pending_data["payload"]
        if not isinstance(payload, Mapping):
            return False
        entity_id = payload.get("entity_id")
        operation_type = payload.get("operation_type")
        details = payload.get("details", {})
        if not isinstance(entity_id, str) or not isinstance(operation_type, str) or not isinstance(details, Mapping):
            return False

        try:
            markers = self._transaction_event_markers
            assert markers is not None
            recovery_commit = bool(pending_data.get("recovery_commit", False)) or reserved

            start_key = (transaction_id, "start")
            if start_key in markers:
                start_event = markers[start_key]
                if start_event is not None and not self._reconcile_journal_event(start_event):
                    self._transaction_event_markers = None
                    return False
            else:
                if recovery_commit:
                    success: bool = self.start_operation(
                        entity_id,
                        operation_type,
                        details,
                        transaction_id=transaction_id,
                    )
                else:
                    success = self.start_domain_operation(
                        entity_id,
                        operation_type,
                        details,
                        transaction_id=transaction_id,
                    )
                if not success:
                    self._transaction_event_markers = None
                    return False
                markers[start_key] = None

            complete_key = (transaction_id, "complete")
            if complete_key in markers:
                event = markers[complete_key]
                if event is not None and not self._reconcile_journal_event(event):
                    self._transaction_event_markers = None
                    return False
            else:
                if recovery_commit:
                    success = self.complete_operation(
                        entity_id,
                        operation_type,
                        {"status": "committed", "tx_id": transaction_id},
                        transaction_id=transaction_id,
                    )
                else:
                    success = self.complete_domain_operation(
                        entity_id,
                        operation_type,
                        {"status": "committed", "tx_id": transaction_id},
                        transaction_id=transaction_id,
                    )
                if not success:
                    self._transaction_event_markers = None
                    return False
                markers[complete_key] = None
            return True
        except Exception:
            self._transaction_event_markers = None
            logger.exception(
                "Could not submit transaction %s events to %s",
                transaction_id,
                self.name,
            )
            return False

    def rollback_transaction(self, transaction_id: str) -> bool:
        """
        Phase 2 (Alternative): Rollback the transaction.

        Args:
            transaction_id: Transaction ID to rollback.

        Returns:
            True if rolled back successfully.
        """
        with self._tx_commit_lock:
            if transaction_id in self._tx_manager.committed_transactions:
                return False
            rolled_back = self._tx_manager.rollback(transaction_id)
            if rolled_back:
                self._release_reservation(transaction_id)
            return rolled_back
