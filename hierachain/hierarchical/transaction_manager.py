"""
Cross-chain transaction coordinator with a durable 2PC decision journal.

The coordinator's journal is separate from each OrderingService event journal:
its records must never be replayed as ledger events.
"""

import copy
import logging
import threading
import time
import uuid
from _thread import LockType, RLock
from collections.abc import Callable, Iterable, Mapping
from typing import Protocol, TypeGuard, cast, runtime_checkable

from hierachain.config.settings import settings
from hierachain.hierarchical.types import CrossChainState, CrossChainTransaction
from hierachain.journal.journal import EventJournal

# Backward-compat re-exports
CrossChainTransaction = CrossChainTransaction
TransactionState = CrossChainState
TransactionJournal = EventJournal

logger = logging.getLogger(__name__)
_JOURNAL_EVENT = "cross_chain_2pc"
_UNRESOLVED_PHASES = {"begin", "prepared", "abort_pending", "commit", "commit_unknown"}
_COMMIT_PHASES = {"commit", "commit_unknown"}


@runtime_checkable
class TransactionParticipant(Protocol):
    def prepare_transaction(self, tx_id: str, payload: dict[str, object], /, *, is_source: bool) -> bool:
        ...

    def commit_transaction(self, tx_id: str, /) -> bool:
        ...

    def rollback_transaction(self, tx_id: str, /) -> bool:
        ...


class TransactionJournalReader(Protocol):
    def log_event(self, record: Mapping[str, object], /) -> bool:
        ...

    def replay(self) -> Iterable[dict[str, object]]:
        ...

    def close(self) -> None:
        ...


class _TransactionHierarchy(Protocol):
    def get_sub_chain(self, name: str, /) -> object:
        ...


class _RecoverParticipant(Protocol):
    def __call__(self, tx_id: str, payload: dict[str, object], /, *, is_source: bool) -> bool:
        ...


def _supports_2pc(chain: object) -> TypeGuard[TransactionParticipant]:
    """Return whether a chain can participate in the transaction protocol."""
    return isinstance(chain, TransactionParticipant)


class TransactionConflict(ValueError):
    pass


class CrossChainTransactionManager:
    """Coordinates cross-chain transactions using durable forward recovery."""

    def __init__(self, hierarchy_manager: object, journal: object = None) -> None:
        self.hierarchy_manager: _TransactionHierarchy = cast(_TransactionHierarchy, hierarchy_manager)
        self._transactions: dict[str, CrossChainTransaction] = {}
        self._phases: dict[str, str] = {}
        self._journal_cursor: tuple[int, int] | None = None
        self._durable_records: dict[str, dict[str, object]] = {}
        self._journal_lock: RLock = threading.RLock()
        self._activity_lock: LockType = threading.Lock()
        self._active_owners: dict[str, int] = {}
        self._recovery_lock: LockType = threading.Lock()
        self._recovery_enabled: bool = False
        self._recovery_stop: threading.Event = threading.Event()
        self._recovery_ready: threading.Event = threading.Event()
        self._recovery_thread: threading.Thread | None = None
        self.journal: TransactionJournalReader = (
            cast(TransactionJournalReader, journal)
            if journal else TransactionJournal(storage_dir="transactions", active_log_name="cross_chain_2pc.arrow")
        )
        try:
            self._load_journal()
        except Exception:
            if journal is None:
                self.journal.close()
            raise

    def enable_recovery(self) -> None:
        with self._recovery_lock:
            self._recovery_enabled = True
        self._schedule_recovery()

    def _has_unresolved_work(self) -> bool:
        return any(phase in _UNRESOLVED_PHASES for phase in tuple(self._phases.values()))

    def _schedule_recovery(self) -> None:
        with self._recovery_lock:
            if not self._recovery_enabled or self._recovery_stop.is_set() or not self._has_unresolved_work():
                return
            if self._recovery_thread is None:
                self._recovery_thread = threading.Thread(target=self._recover_until_resolved, daemon=True)
                self._recovery_thread.start()
            self._recovery_ready.set()

    def _recover_until_resolved(self) -> None:
        while not self._recovery_stop.is_set():
            self._recovery_ready.wait()
            self._recovery_ready.clear()
            while self._has_unresolved_work() and not self._recovery_stop.wait(1.0):
                try:
                    self.retry_pending()
                except Exception:
                    logger.exception("Could not reconcile pending cross-chain decisions")

    def close(self) -> None:
        with self._recovery_lock:
            self._recovery_stop.set()
            self._recovery_ready.set()
            recovery_thread = self._recovery_thread
        if recovery_thread is not None:
            recovery_thread.join(timeout=10)
            if recovery_thread.is_alive():
                logger.warning("2PC recovery thread did not stop within 10s during close")
        self.journal.close()

    def _journal_record(self, transaction: CrossChainTransaction, phase: str) -> bool:
        record: dict[str, object] = {
            "entity_id": transaction.transaction_id,
            "event": _JOURNAL_EVENT,
            "timestamp": time.time(),
            "tx_id": transaction.transaction_id,
            "phase": phase,
            "source_chain": transaction.source_chain,
            "destination_chain": transaction.destination_chain,
            "payload": transaction.payload,
            "created_at": transaction.created_at,
            "updated_at": time.time(),
            "error_message": transaction.error_message,
        }
        if phase == "committed":
            record["blocks_confirmed"] = True
        with self._journal_lock:
            try:
                persisted = self.journal.log_event(record)
            except Exception:
                logger.exception("Could not persist 2PC phase %s for %s", phase, transaction.transaction_id)
                return False
            if persisted is not True:
                return False
            try:
                durable = self._read_latest_records().get(transaction.transaction_id)
            except Exception:
                logger.exception("Could not read back 2PC phase %s for %s", phase, transaction.transaction_id)
                return False
        if durable is None or any(
            durable.get(key) != record.get(key)
            for key in ("phase", "source_chain", "destination_chain", "payload", "blocks_confirmed")
        ):
            return False
        self._phases[transaction.transaction_id] = phase
        return True

    def _read_latest_records(self) -> dict[str, dict[str, object]]:
        latest: dict[str, dict[str, object]] = {}
        records: Iterable[dict[str, object]]
        cursor: tuple[int, int] | None
        with self._journal_lock:
            read_since: Callable[
                [tuple[int, int] | None], tuple[Iterable[dict[str, object]], tuple[int, int]],
            ] | None = getattr(self.journal, "read_since", None)
            if callable(read_since):
                records, cursor = read_since(self._journal_cursor)
                latest = self._durable_records
            else:
                records = self.journal.replay()
                cursor = None
            for record in records:
                if not isinstance(record, dict) or record.get("event") != _JOURNAL_EVENT:
                    continue
                tx_id = record.get("tx_id")
                phase = record.get("phase")
                if isinstance(tx_id, str) and isinstance(phase, str):
                    latest[tx_id] = record
            self._journal_cursor = cursor
            self._durable_records = latest
        return latest

    def _load_journal(self) -> None:
        try:
            records = self._read_latest_records()
        except Exception as exc:
            raise RuntimeError("Could not recover the cross-chain event journal") from exc

        for tx_id, record in records.items():
            source = record.get("source_chain")
            destination = record.get("destination_chain")
            payload = record.get("payload")
            if not isinstance(source, str) or not isinstance(destination, str) or not isinstance(payload, dict):
                raise RuntimeError(f"Invalid durable 2PC record for transaction {tx_id}")

            phase: str = cast(str, record["phase"])
            if phase == "committed" and record.get("blocks_confirmed") is not True:
                phase = "commit"
            if phase == "committed":
                state: CrossChainState = CrossChainState.COMMITTED
            elif phase == "rolled_back":
                state = CrossChainState.ROLLED_BACK
            elif phase == "failed":
                state = CrossChainState.FAILED
            else:
                state = CrossChainState.IN_DOUBT

            transaction = CrossChainTransaction(
                transaction_id=tx_id,
                source_chain=source,
                destination_chain=destination,
                payload=payload,
                state=state,
                created_at=cast(float, record.get("created_at", record.get("timestamp", time.time()))),
                updated_at=cast(float, record.get("updated_at", record.get("timestamp", time.time()))),
                error_message=cast(str | None, record.get("error_message")),
            )
            self._transactions[tx_id] = transaction
            self._phases[tx_id] = phase

    def _get_participants(
        self, transaction: CrossChainTransaction
    ) -> tuple[TransactionParticipant, TransactionParticipant] | None:
        source = self.hierarchy_manager.get_sub_chain(transaction.source_chain)
        destination = self.hierarchy_manager.get_sub_chain(transaction.destination_chain)
        if not _supports_2pc(source) or not _supports_2pc(destination):
            return None
        return source, destination

    def _set_state(self, transaction: CrossChainTransaction, state: CrossChainState) -> None:
        transaction.state = state
        transaction.updated_at = time.time()

    def _claim_transaction(self, tx_id: str) -> bool:
        """Claim one transaction so execution and recovery cannot overlap."""
        with self._activity_lock:
            if tx_id in self._active_owners:
                return False
            self._active_owners[tx_id] = threading.get_ident()
            return True

    def _release_transaction(self, tx_id: str) -> None:
        """Release a transaction claim owned by the current thread."""
        with self._activity_lock:
            if self._active_owners.get(tx_id) == threading.get_ident():
                del self._active_owners[tx_id]

    def _abort_before_decision(
        self,
        transaction: CrossChainTransaction,
        source_chain: TransactionParticipant,
        dest_chain: TransactionParticipant,
    ) -> bool:
        tx_id = transaction.transaction_id
        if self._phases.get(tx_id) in _COMMIT_PHASES:
            self._set_state(transaction, CrossChainState.IN_DOUBT)
            logger.warning("2PC abort refused after a possible COMMIT decision for %s", tx_id)
            return False

        self._set_state(transaction, CrossChainState.IN_DOUBT)
        # This record is advisory; the durable absence of a COMMIT decision is
        # what makes abort the safe recovery action.
        if self._phases.get(tx_id) != "abort_pending":
            self._journal_record(transaction, "abort_pending")

        failures: list[str] = []
        for chain_name, chain in (
            (transaction.source_chain, source_chain),
            (transaction.destination_chain, dest_chain),
        ):
            try:
                if chain.rollback_transaction(tx_id) is not True:
                    failures.append(f"{chain_name} did not acknowledge rollback")
            except Exception as exc:
                failures.append(f"{chain_name} rollback failed: {exc}")

        if failures:
            transaction.error_message = "; ".join(
                part for part in (transaction.error_message, *failures) if part
            )
            self._set_state(transaction, CrossChainState.IN_DOUBT)
            return False

        if not self._journal_record(transaction, "rolled_back"):
            return False
        self._set_state(transaction, CrossChainState.ROLLED_BACK)
        return True

    def _prepare_participants(
        self,
        transaction: CrossChainTransaction,
        source_chain: TransactionParticipant,
        dest_chain: TransactionParticipant,
    ) -> bool:
        tx_id = transaction.transaction_id
        try:
            if source_chain.prepare_transaction(tx_id, copy.deepcopy(transaction.payload), is_source=True) is not True:
                raise RuntimeError(f"Source chain {transaction.source_chain} failed to prepare")
            if dest_chain.prepare_transaction(tx_id, copy.deepcopy(transaction.payload), is_source=False) is not True:
                raise RuntimeError(f"Destination chain {transaction.destination_chain} failed to prepare")
        except Exception as exc:
            logger.warning("2PC prepare failed for %s: %s", tx_id, exc)
            transaction.error_message = str(exc)
            self._abort_before_decision(transaction, source_chain, dest_chain)
            return False

        self._set_state(transaction, CrossChainState.PREPARED)
        if not self._journal_record(transaction, "prepared"):
            transaction.error_message = "Could not persist prepared phase"
            self._abort_before_decision(transaction, source_chain, dest_chain)
            return False
        return True

    def _commit_forward(
        self,
        transaction: CrossChainTransaction,
        source_chain: TransactionParticipant,
        dest_chain: TransactionParticipant,
        *,
        restore_committed_state: bool = False,
    ) -> bool:
        tx_id = transaction.transaction_id
        if restore_committed_state:
            try:
                for chain_name, chain, is_source in (
                    (transaction.source_chain, source_chain, True),
                    (transaction.destination_chain, dest_chain, False),
                ):
                    recover: _RecoverParticipant | None = getattr(chain, "recover_committed_transaction", None)
                    if not callable(recover):
                        raise RuntimeError(
                            f"{chain_name} does not support committed-transaction recovery"
                        )
                    if recover(tx_id, copy.deepcopy(transaction.payload), is_source=is_source) is not True:
                        raise RuntimeError(
                            f"{chain_name} could not restore committed transaction state"
                        )
            except Exception as exc:
                transaction.error_message = f"Forward recovery is waiting for prepared participants: {exc}"
                self._set_state(transaction, CrossChainState.IN_DOUBT)
                logger.warning("2PC forward recovery is waiting for %s: %s", tx_id, exc)
                return False

        failures: list[str] = []
        for chain_name, chain in (
            (transaction.source_chain, source_chain),
            (transaction.destination_chain, dest_chain),
        ):
            try:
                if chain.commit_transaction(tx_id) is not True:
                    failures.append(f"{chain_name} has not confirmed both events in blocks")
            except Exception as exc:
                failures.append(f"{chain_name} commit failed: {exc}")

        if failures:
            transaction.error_message = "; ".join(failures)
            self._set_state(transaction, CrossChainState.IN_DOUBT)
            logger.info("2PC commit decision %s remains in doubt: %s", tx_id, transaction.error_message)
            return False

        transaction.error_message = None
        if not self._journal_record(transaction, "committed"):
            transaction.error_message = "Both participants committed, but the terminal acknowledgment was not persisted"
            self._set_state(transaction, CrossChainState.IN_DOUBT)
            return False
        self._set_state(transaction, CrossChainState.COMMITTED)
        return True

    def _execute_2pc(self, transaction: CrossChainTransaction) -> bool:
        tx_id = transaction.transaction_id
        if not self._claim_transaction(tx_id):
            return False
        try:
            return self._execute_2pc_owned(transaction)
        finally:
            self._release_transaction(tx_id)

    def _execute_2pc_owned(self, transaction: CrossChainTransaction) -> bool:
        source_chain = self.hierarchy_manager.get_sub_chain(transaction.source_chain)
        dest_chain = self.hierarchy_manager.get_sub_chain(transaction.destination_chain)
        if not _supports_2pc(source_chain) or not _supports_2pc(dest_chain):
            transaction.error_message = "Source or destination is not a registered 2PC participant"
            self._set_state(transaction, CrossChainState.FAILED)
            return False

        if not self._journal_record(transaction, "begin"):
            transaction.error_message = "Could not persist transaction before prepare"
            self._set_state(transaction, CrossChainState.FAILED)
            return False

        if not self._prepare_participants(transaction, source_chain, dest_chain):
            return False

        # The fsynced decision is the point after which rollback is forbidden.
        if not self._journal_record(transaction, "commit"):
            transaction.error_message = "Could not confirm durable COMMIT decision"
            self._phases[transaction.transaction_id] = "commit_unknown"
            self._set_state(transaction, CrossChainState.IN_DOUBT)
            return False

        self._set_state(transaction, CrossChainState.IN_DOUBT)
        return self._commit_forward(transaction, source_chain, dest_chain)

    def _refresh_unknown_decision(self, tx_id: str) -> None:
        try:
            records = self._read_latest_records()
        except Exception:
            logger.exception("Could not resolve ambiguous 2PC journal writes")
            return
        record = records.get(tx_id)
        durable_phase = record.get("phase") if record is not None else None
        if isinstance(durable_phase, str):
            self._phases[tx_id] = durable_phase

    def _prune_resolved(self, now: float | None = None) -> None:
        """Drop terminal transactions older than the configured retention."""
        ttl = settings.CROSS_CHAIN_TRANSACTION_TTL_SECONDS
        if ttl <= 0:
            return
        cutoff = (now if now is not None else time.time()) - ttl
        with self._activity_lock:
            with self._journal_lock:
                for tx_id, transaction in list(self._transactions.items()):
                    if self._phases.get(tx_id) in _UNRESOLVED_PHASES:
                        continue
                    if tx_id in self._active_owners:
                        continue
                    if transaction.updated_at >= cutoff:
                        continue
                    del self._transactions[tx_id]
                    self._phases.pop(tx_id, None)
                    self._durable_records.pop(tx_id, None)

    def retry_pending(self) -> None:
        """Retry unresolved aborts or durable COMMIT decisions when chains are live."""
        self._prune_resolved()
        for tx_id, transaction in list(self._transactions.items()):
            if self._phases.get(tx_id) not in _UNRESOLVED_PHASES or not self._claim_transaction(tx_id):
                continue
            try:
                phase: str | None = self._phases.get(tx_id)
                if phase == "commit_unknown":
                    self._refresh_unknown_decision(tx_id)
                    phase = self._phases.get(tx_id)
                if phase not in _UNRESOLVED_PHASES:
                    continue
                participants = self._get_participants(transaction)
                if participants is None:
                    continue
                source_chain, dest_chain = participants
                if phase in _COMMIT_PHASES:
                    if phase == "commit_unknown":
                        continue
                    self._commit_forward(
                        transaction,
                        source_chain,
                        dest_chain,
                        restore_committed_state=True,
                    )
                else:
                    self._abort_before_decision(transaction, source_chain, dest_chain)
            finally:
                self._release_transaction(tx_id)

    def initiate_transaction(
        self,
        source_chain_name: str,
        dest_chain_name: str,
        payload: Mapping[str, object],
        tx_id: str | None = None,
    ) -> str:
        """Start a transaction and return its identifier."""
        self._prune_resolved()
        tx_id = tx_id or uuid.uuid4().hex
        transaction = CrossChainTransaction(
            transaction_id=tx_id,
            source_chain=source_chain_name,
            destination_chain=dest_chain_name,
            payload=copy.deepcopy(dict(payload)),
        )
        existing = self._transactions.setdefault(tx_id, transaction)
        if existing is not transaction:
            if (existing.source_chain, existing.destination_chain, existing.payload) != (
                transaction.source_chain, transaction.destination_chain, transaction.payload,
            ):
                raise TransactionConflict(f"Transaction {tx_id} already has different content")
            return tx_id
        try:
            self._execute_2pc(transaction)
        finally:
            if self._phases.get(tx_id) in _UNRESOLVED_PHASES:
                self._schedule_recovery()
        return tx_id

    def get_transaction(self, tx_id: str) -> CrossChainTransaction | None:
        """Return the in-memory or recovered transaction state."""
        return copy.deepcopy(self._transactions.get(tx_id))

    @property
    def transactions(self) -> dict[str, CrossChainTransaction]:
        return copy.deepcopy(self._transactions.copy())

    def requires_2pc_participant(self, chain_name: str) -> bool:
        """Whether an unresolved durable decision needs this chain rebound as DomainChain."""
        return any(
            self._phases.get(tx_id) in _UNRESOLVED_PHASES
            and chain_name in {transaction.source_chain, transaction.destination_chain}
            for tx_id, transaction in self._transactions.copy().items()
        )
