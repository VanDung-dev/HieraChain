"""
ChannelLedger — block storage and event journaling for channels.
"""

import logging
import math
import threading
import time
from _thread import RLock
from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from hashlib import sha256
from itertools import islice
from typing import TypedDict

import pyarrow as pa
import pyarrow.compute as pc

from hierachain.adapters.database.contract import ChannelLedgerStorage
from hierachain.core.block import Block, BlockSnapshot, convert_events_to_arrow
from hierachain.core.block_verifier import get_block_verifier, sign_block
from hierachain.core.event_contract import (
    EventConflictError,
    canonical_event_content,
    validate_event_id,
    validate_storable_event,
)
from hierachain.core.identity_loader import NodeIdentity, block_signer, require_block_identity
from hierachain.hierarchical.channel.query import _filter_block_events
from hierachain.hierarchical.channel.types import ChannelEventStatus

logger = logging.getLogger(__name__)


class ChannelEventConflict(EventConflictError):
    pass


class ChannelLedgerSnapshot(TypedDict):
    blocks: list[BlockSnapshot]
    pending_events: list[dict[str, object]]


def _event_fingerprint(event: Mapping[str, object]) -> bytes:
    return sha256(canonical_event_content(event, ignored_fields=("timestamp", "channel_event"))).digest()


def _index_events(index: dict[str, bytes | None], events: Iterable[Mapping[str, object]]) -> None:
    updates: dict[str, bytes | None] = {}
    for event in events:
        event_id = event.get("event_id")
        if not isinstance(event_id, str) or not event_id.strip():
            continue
        fingerprint = _event_fingerprint(event)
        previous = updates.get(event_id, index.get(event_id, fingerprint))
        updates[event_id] = fingerprint if previous == fingerprint else None
    index.update(updates)


class ChannelLedger:
    node_identity: NodeIdentity
    trusted_public_keys: dict[str, bytes]

    def __init__(
        self,
        node_identity: NodeIdentity | None = None,
        trusted_public_keys: dict[str, bytes] | None = None,
        channel_id: str | None = None,
        lock: RLock | None = None,
    ) -> None:
        self.node_identity, self.trusted_public_keys = require_block_identity(
            node_identity, trusted_public_keys
        )
        self.blocks: list[Block] = []
        self.current_block_events: list[dict[str, object]] = []
        self.height: int = 0
        self.last_block_hash: str = "0"
        self._lock: RLock = threading.RLock() if lock is None else lock
        self._storage: ChannelLedgerStorage | None = None
        self._registry_revision: Callable[[], str | None] | None = None
        self._sequence: int = 0
        self._event_fingerprints: dict[str, bytes | None] = {}
        self.channel_id: str | None = channel_id
        self._on_block_committed: Callable[[int], None] | None = None

    def bind_lock(self, lock: RLock) -> None:
        if lock is None:
            raise ValueError("Channel ledger lock is required")
        self._lock = lock

    def bind_commit_hook(self, hook: Callable[[int], None] | None) -> None:
        self._on_block_committed = hook

    def pending_event_count(self) -> int:
        return len(self.current_block_events)

    def pending_events_snapshot(self) -> list[dict[str, object]]:
        return [dict(event) for event in self.current_block_events]

    def pending_batch_delay(self, timeout: float, now: float) -> float:
        events = self.current_block_events
        timestamp = events[0].get("timestamp") if events else None
        if not isinstance(timestamp, (int, float)) or (
            isinstance(timestamp, float) and not math.isfinite(timestamp)
        ):
            return 0.0
        if timestamp <= now - timeout:
            return 0.0
        return max(0.0, timeout - (now - min(now, timestamp)))

    def finalize_if_full(self, block_size: object) -> bool:
        if (
            isinstance(block_size, int) and not isinstance(block_size, bool)
            and 0 < block_size <= len(self.current_block_events)
        ):
            return self.finalize_block() is not None
        return False

    def mark_seeded(self) -> None:
        if self._sequence not in (0, 1):
            raise RuntimeError("Seeded ledger has an invalid sequence")
        self._sequence = 1

    def storage_identity(self) -> object:
        return self._storage

    def federation_sequence(self) -> int:
        sequence = self._sequence
        if not isinstance(sequence, int) or isinstance(sequence, bool):
            raise RuntimeError("Invalid channel ledger sequence")
        return sequence

    def block_count(self) -> int:
        return len(self.blocks)

    def federation_block_events(self, start: int, skip: int) -> list[list[dict[str, object]]]:
        return [
            block.to_event_list()[skip if index == 0 else 0:]
            for index, block in enumerate(self.blocks[start:])
        ]

    def federation_pending_events(self, skip: int) -> list[dict[str, object]]:
        return [dict(event) for event in self.current_block_events[skip:]]

    def bind_storage(self, storage: object, registry_revision: Callable[[], str | None]) -> None:
        """Use an initialized durable channel stream instead of registry snapshots."""
        if not isinstance(storage, ChannelLedgerStorage):
            raise RuntimeError("Storage does not support durable channel ledgers")
        self._storage = storage
        self._registry_revision = registry_revision

    def refresh(self) -> list[dict[str, object]]:
        """Validate and apply only unseen durable records, returning new accepted events."""
        if self._storage is None:
            return []
        channel_id = self.channel_id
        if channel_id is None:
            raise RuntimeError("A durable channel ledger requires a channel ID")
        with self._lock:
            suffix = self._storage.load_channel_records(channel_id, after_sequence=self._sequence)
            if (
                not isinstance(suffix, dict) or not isinstance(suffix.get("revision"), int)
                or not isinstance(suffix.get("records"), list)
                or suffix["revision"] - self._sequence != len(suffix["records"])
            ):
                raise RuntimeError("Invalid durable channel ledger suffix")
            previous_blocks, previous_pending = self.blocks, self.current_block_events
            previous_fingerprints = self._event_fingerprints
            block_count, pending_count = len(previous_blocks), len(previous_pending)
            previous_sequence, previous_hash = self._sequence, self.last_block_hash
            accepted = []
            indexed_count: int = 0
            try:
                for record in suffix["records"]:
                    accepted.extend(self._replay_record(record))
                    if self._sequence == 0:
                        indexed_count = len(accepted)
                    self._sequence += 1
                _index_events(self._event_fingerprints, islice(accepted, indexed_count, None))
            except Exception:
                # Roll back only newly applied records, without copying old history.
                del previous_blocks[block_count:]
                del previous_pending[pending_count:]
                self.blocks, self.current_block_events = previous_blocks, previous_pending
                self._event_fingerprints = previous_fingerprints
                self.height, self.last_block_hash = block_count, previous_hash
                self._sequence = previous_sequence
                raise
            return accepted

    def _replay_record(self, record: object) -> list[dict[str, object]]:
        if not isinstance(record, dict):
            raise RuntimeError("Invalid durable channel ledger record")
        kind, data = record.get("kind"), record.get("data")
        if kind == "snapshot" and self._sequence == 0:
            if not isinstance(data, dict):
                raise RuntimeError("Invalid channel ledger snapshot")
            self.restore(data)
            return [event for block in self.blocks for event in block.to_event_list()] + list(self.current_block_events)
        if self._sequence == 0:
            raise RuntimeError("Durable channel ledger is missing its initial snapshot")
        if kind == "event":
            self._validate_pending_event(data)
            if not isinstance(data, dict):
                raise RuntimeError("Invalid pending channel event")
            self.current_block_events.append(deepcopy(data))
            return [data]
        if kind == "block":
            try:
                if not isinstance(data, dict):
                    raise TypeError("Invalid channel block data")
                block = Block.from_dict(data)
                self._validate_block(block, self.height, self.blocks[-1] if self.blocks else None)
            except (KeyError, TypeError, ValueError) as exc:
                raise RuntimeError("Invalid signed channel block history") from exc
            if not self.current_block_events or block.to_event_list() != self.current_block_events:
                raise RuntimeError("Channel block does not match durable pending events")
            self.blocks.append(block)
            self.height += 1
            self.last_block_hash = block.hash
            self.current_block_events = []
            if self._on_block_committed is not None:
                self._on_block_committed(self.height)
            return []
        raise RuntimeError("Invalid durable channel ledger record")

    def _validate_pending_event(self, event: object) -> None:
        if (
            not isinstance(event, dict) or not event.get("entity_id") or not event.get("event")
            or (self.channel_id is not None and event.get("channel_id") != self.channel_id)
        ):
            raise RuntimeError("Invalid pending channel event")

    def _validate_block(self, block: Block, index: int, previous: Block | None) -> None:
        public_key = self.trusted_public_keys.get(block.creator_id)
        if (
            block.index != index or (index == 0 and block.previous_hash != "0") or public_key is None
            or not get_block_verifier().verify_block(block, previous, public_key).is_valid
            or (
                self.channel_id is not None
                and any(event.get("channel_id") != self.channel_id for event in block.to_event_list())
            )
        ):
            raise RuntimeError("Invalid signed channel block history")

    def snapshot(self) -> ChannelLedgerSnapshot:
        """Export both committed blocks and accepted events for durable recovery."""
        with self._lock:
            return {
                "blocks": [block.to_dict() for block in self.blocks],
                "pending_events": deepcopy(self.current_block_events),
            }

    def restore(self, snapshot: Mapping[str, object]) -> None:
        """Validate the complete signed history before replacing local state."""
        if not isinstance(snapshot, dict):
            raise RuntimeError("Invalid channel ledger snapshot")
        rows = snapshot.get("blocks")
        pending = snapshot.get("pending_events")
        if not isinstance(rows, list) or not isinstance(pending, list):
            raise RuntimeError("Invalid channel ledger snapshot")
        try:
            blocks = [Block.from_dict(row) for row in rows]
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError("Invalid signed channel block history") from exc
        for index, block in enumerate(blocks):
            previous = blocks[index - 1] if index else None
            self._validate_block(block, index, previous)
        for event in pending:
            self._validate_pending_event(event)
        index: dict[str, bytes | None] = {}
        _index_events(index, (event for block in blocks for event in block.to_event_list()))
        _index_events(index, pending)
        with self._lock:
            self.blocks = blocks
            self.current_block_events = deepcopy(pending)
            self._event_fingerprints = index
            self.height = len(blocks)
            self.last_block_hash = blocks[-1].hash if blocks else "0"

    def _save(self, record: Mapping[str, object]) -> bool:
        """A managed ledger must persist successfully before acknowledging a change."""
        if self._storage is None:
            return True
        channel_id = self.channel_id
        if channel_id is None:
            raise RuntimeError("A durable channel ledger requires a channel ID")
        revision = self._registry_revision() if self._registry_revision is not None else None
        if self._storage.append_channel_record(
            channel_id, record, expected_sequence=self._sequence, expected_registry_revision=revision,
        ) is not True:
            raise RuntimeError("Failed to persist channel ledger")
        self._sequence += 1
        return True

    def add_event(self, event: Mapping[str, object]) -> bool:
        if not isinstance(event, dict):
            logger.warning("ChannelLedger: Rejected event - not a dict")
            return False

        if "entity_id" not in event or not event.get("entity_id"):
            logger.warning("ChannelLedger: Rejected event - missing entity_id")
            return False

        if "event" not in event or not event.get("event"):
            logger.warning("ChannelLedger: Rejected event - missing event type")
            return False

        with self._lock:
            accepted = deepcopy(event)
            if self.channel_id is not None:
                accepted["channel_id"] = self.channel_id
            accepted["timestamp"] = accepted.get("timestamp", time.time())
            accepted["channel_event"] = True
            if self.is_event_retry(accepted):
                return True
            validate_storable_event(accepted)
            event_id = accepted.get("event_id")
            fingerprint = _event_fingerprint(accepted) if event_id is not None else None
            self._save({"kind": "event", "data": accepted})
            self.current_block_events.append(accepted)
            if isinstance(event_id, str):
                self._event_fingerprints[event_id] = fingerprint
            return True

    def is_event_retry(self, event: Mapping[str, object]) -> bool:
        event_id = event.get("event_id")
        if event_id is None:
            return False
        validate_event_id(event_id)
        assert isinstance(event_id, str)
        with self._lock:
            if event_id not in self._event_fingerprints:
                return False
            if self._event_fingerprints[event_id] != _event_fingerprint(event):
                raise ChannelEventConflict("Event ID is already bound to different channel event content")
            return True

    def get_event_status(self, event_id: str) -> ChannelEventStatus | None:
        with self._lock:
            if event_id not in self._event_fingerprints:
                return None
            if any(event.get("event_id") == event_id for event in self.current_block_events):
                return "pending"
            return "ordered"

    def finalize_block(self) -> Block | None:
        with self._lock:
            return self._finalize_block()

    def _finalize_block(self) -> Block | None:
        if not self.current_block_events:
            return None

        table = convert_events_to_arrow(self.current_block_events)

        block = Block(
            index=self.height,
            events=table,
            timestamp=time.time(),
            previous_hash=self.last_block_hash,
        )
        key_id, keypair = block_signer(self.node_identity)
        sign_block(block, key_id, keypair)
        public_key = self.trusted_public_keys[key_id]
        if not get_block_verifier().verify_block(block, public_key=public_key).is_valid:
            raise ValueError("Channel block signature verification failed")

        self._save({"kind": "block", "data": block.to_dict()})
        self.blocks.append(block)
        self.height += 1
        self.last_block_hash = block.hash
        self.current_block_events = []
        if self._on_block_committed is not None:
            self._on_block_committed(self.height)
        return block

    def get_events_by_filter(
        self, filter_func: Callable[[Mapping[str, object]], bool], filter_expr: pc.Expression | None = None
    ) -> list[dict[str, object]]:
        with self._lock:
            events = []
            for block in self.blocks:
                events.extend(_filter_block_events(block, filter_func, filter_expr))
            events.extend(
                event for event in self.current_block_events
                if filter_func(event)
                and (filter_expr is None or self._pending_events_match_expr([event], filter_expr))
            )
            return events

    @staticmethod
    def _pending_events_match_expr(
        events: list[dict[str, object]], filter_expr: pc.Expression,
    ) -> bool:
        try:
            table = convert_events_to_arrow(events)
            return bool(table.filter(filter_expr).num_rows)
        except (pa.ArrowException, TypeError, ValueError) as exc:
            logger.warning("Channel filter does not apply to a pending event: %s", exc)
            return False
