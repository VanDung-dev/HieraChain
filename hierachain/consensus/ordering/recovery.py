"""
Ordering state recovery from the event journal for the HieraChain
ordering service.
"""

import logging
import time
from hashlib import sha256
from typing import TYPE_CHECKING, Protocol

from hierachain.adapters.database.postgres_adapter import PostgresAdapter
from hierachain.consensus.ordering.idempotency import (
    admitted_at_from_journal,
    event_body_from_journal,
    event_content_fingerprint,
    get_ordered_event,
)
from hierachain.consensus.ordering.types import (
    BLOCK_CUT_EVENT,
    REJECTED_EVENT,
    EventStatus,
    PendingEvent,
)
from hierachain.consensus.ordering.types import OrderingLifecycleHost
from hierachain.consensus.ordering.utils import generate_event_id, make_serializable
from hierachain.core.event_contract import EventStorageError, validate_storable_event

if TYPE_CHECKING:
    from hierachain.consensus.ordering.storage import OrderingRejections
    from hierachain.journal.journal import EventJournal


class ReplayProcessor(Protocol):
    block_manager: object

    def _reject_event(self, event: PendingEvent, *, persist: bool) -> None:
        ...

    async def process_replayed_event(self, pending_event: PendingEvent) -> None:
        ...

logger = logging.getLogger(__name__)


def _fingerprint(event: dict[str, object]) -> bytes:
    return sha256(event_content_fingerprint(event)).digest()


def _get_event_id(event_data: dict[str, object]) -> str:
    """Extract event ID from event data"""
    return generate_event_id(event_data, _journal_channel_id(event_data))


def _journal_channel_id(event_data: dict[str, object]) -> str:
    channel_id = event_data.get("channel_id", "recovery")
    if not isinstance(channel_id, str):
        raise ValueError("Invalid channel ID in the ordering journal")
    return channel_id


def _is_block_cut_marker(event_data: dict[str, object]) -> bool:
    """Check if event is a system block cut marker"""
    return event_data.get("event") == BLOCK_CUT_EVENT and not event_data.get("event_id")


def _extract_block_index(event_data: dict[str, object]) -> int | None:
    """Extract block index from block cut marker event data"""
    details = event_data.get("details", {})
    block_index_raw: object = details.get("block_index") if isinstance(details, dict) else None

    if not isinstance(block_index_raw, (str, int, float, bytes, bytearray)):
        return None

    try:
        return int(block_index_raw)
    except (ValueError, TypeError) as e:
        logger.warning("Invalid block_index in marker: %s", e)
        return None


class OrderingRecovery:
    """Handles state recovery from the event journal"""
    def __init__(self, service: OrderingLifecycleHost, processor: ReplayProcessor) -> None:
        self.service: OrderingLifecycleHost = service
        self.processor: ReplayProcessor = processor
        self.journal: EventJournal = service.journal
        self.block_manager = processor.block_manager
        self.rejections: OrderingRejections | None = getattr(service, "rejections", None)
        self._committed_fingerprints: dict[str, bytes] = {}
        self._replayed_fingerprints: dict[str, tuple[str, bytes]] = {}
        self._tombstoned_ids: set[str] = set()

    async def recover_state_async(self) -> None:
        """Recover state from the event journal by replaying events"""
        logger.info(
            "Recovering state from the event journal... Skipping blocks < %s",
            self.service.blocks_created
        )
        
        if self.rejections is not None:
            self.rejections.restore()
        count, skipped_events = await self._replay_journal_events()
        
        # Finalize recovery
        await self.block_manager.check_timeout_block_creation(force=True)
        logger.info(
            "Journal recovery complete. Restored %s events, "
            "skipped %s journal records.",
            count, skipped_events
        )

    async def _replay_journal_events(self) -> tuple[int, int]:
        """Replay all events from journal, returning (restored_count, skipped_count)"""
        count: int = 0
        skipped_events: int = 0
        
        recovery_blocks = self.service._recovery_blocks
        try:
            if recovery_blocks is not None:
                for block in recovery_blocks:
                    for event in block.to_event_list():
                        event_id = event.get("event_id")
                        if isinstance(event_id, str) and event_id:
                            fingerprint = _fingerprint(event)
                            if self._committed_fingerprints.setdefault(event_id, fingerprint) != fingerprint:
                                raise ValueError(f"Conflicting content for ordered event {event_id}")
            entries = list(self.journal.replay())
            self._tombstoned_ids = {
                entity_id
                for entry in entries
                if isinstance(entry, dict)
                and entry.get("event") == REJECTED_EVENT
                and isinstance(entity_id := entry.get("entity_id"), str)
                and entity_id
            }
            for event_data in entries:
                result = await self._process_single_journal_entry(event_data)
                if result == "restored":
                    count += 1
                elif result == "skipped":
                    skipped_events += 1
            if recovery_blocks is not None:
                self.service._recovery_blocks = None
        finally:
            self._committed_fingerprints.clear()
            self._replayed_fingerprints.clear()
            self._tombstoned_ids.clear()

        return count, skipped_events

    async def _process_single_journal_entry(self, event_data: dict[str, object] | None) -> str:
        """
        Process a single journal entry.
        Returns: "restored" or "skipped"; failures raise with event context.
        """
        event_id: str = "unknown"
        try:
            if event_data is None:
                raise ValueError("Null event entry in journal")

            event_data = make_serializable(event_data)
            raw_event_id = event_data.get("event_id")
            if raw_event_id and not isinstance(raw_event_id, str):
                raise ValueError("Invalid event ID in the ordering journal")
            event_id = raw_event_id if isinstance(raw_event_id, str) and raw_event_id else _get_event_id(event_data)
            
            # Handle block cut marker
            if _is_block_cut_marker(event_data):
                await self._handle_block_cut_marker_async(event_data)
                return "skipped"

            if event_data.get("event") == REJECTED_EVENT:
                return "skipped"
            if event_id in self._tombstoned_ids:
                logger.warning("Skipping tombstoned poison event %s during recovery", event_id)
                return "skipped"

            committed = self._committed_fingerprints.get(event_id)
            if committed is not None:
                if committed != _fingerprint(event_data):
                    raise ValueError("Ordering journal content conflicts with the stored block")
                return "skipped"

            channel_id = _journal_channel_id(event_data)
            previous = self._replayed_fingerprints.get(event_id)
            if previous is not None:
                fingerprint = _fingerprint(event_data)
                if previous != (channel_id, fingerprint):
                    raise ValueError("Conflicting content for one event ID in the ordering journal")
                return "skipped"
            if self.rejections is not None and self.rejections.contains(event_id, channel_id):
                return "skipped"

            if self._is_event_already_stored(event_id, event_data):
                return "skipped"
            
            restored = await self._replay_event(event_data, event_id)
            self._replayed_fingerprints[event_id] = (channel_id, _fingerprint(event_data))
            return "restored" if restored else "skipped"
            
        except Exception as e:
            logger.error("Failed to recover event %s: %s", event_id, e)
            raise RuntimeError(
                f"Journal recovery failed for event {event_id}"
            ) from e

    def _is_event_already_stored(self, event_id: str, event_data: dict[str, object]) -> bool:
        """Check if event already exists in storage"""
        stored = get_ordered_event(self.service, event_id)
        chain_name = self.service.config.get("chain_name")
        if stored is None or (chain_name is not None and stored.get("chain_name") != chain_name):
            return False
        stored_data = stored.get("data")
        if (
            not isinstance(stored_data, dict)
            or stored_data.get("event_id") != event_id
            or _fingerprint(stored_data) != _fingerprint(event_data)
        ):
            raise ValueError("Ordering journal content conflicts with the stored block")
        return True

    async def _replay_event(self, event_data: dict[str, object], event_id: str) -> bool:
        """Replay a single event through the processor"""
        channel_id = _journal_channel_id(event_data)
        admitted_at = admitted_at_from_journal(event_data)
        content = event_body_from_journal(event_data) if admitted_at is not None else dict(event_data)
        content["event_id"] = event_id
        
        pending_event = PendingEvent(
            event_id=event_id,
            event_data=content,
            channel_id=channel_id,
            submitter_org="recovery",
            received_at=time.time(),
            status=EventStatus.PENDING,
            admitted_at=admitted_at,
        )
        if isinstance(self.service.storage_handler.storage, PostgresAdapter):
            try:
                validate_storable_event(pending_event.event_data)
            except EventStorageError as exc:
                logger.warning("Rejecting journal event %s: %s", event_id, exc)
                self.processor._reject_event(pending_event, persist=True)
                return False
        await self.processor.process_replayed_event(pending_event)
        return pending_event.status is not EventStatus.REJECTED

    async def _handle_block_cut_marker_async(self, event_data: dict[str, object]) -> None:
        """Handle block cut markers during recovery"""
        block_index = _extract_block_index(event_data)
        
        if block_index is None:
            return
            
        if block_index < self.service.blocks_created:
            logger.debug(
                "Recovery: Skipping already committed block #%s",
                block_index
            )
            return
        
        await self.block_manager.check_timeout_block_creation(force=True)
