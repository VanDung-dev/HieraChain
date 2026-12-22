"""
Ordering storage handler for the HieraChain ordering service.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Iterable, Mapping
from contextlib import closing
from typing import TYPE_CHECKING, cast

from hierachain.adapters.database.base.sql_adapter import SQLBase
from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter
from hierachain.config.settings import settings
from hierachain.config.storage import resolve_storage
from hierachain.consensus.ordering.types import REJECTED_EVENT, PendingEvent
from hierachain.core.block import Block
from hierachain.core.block_verifier import get_block_verifier
from hierachain.core.identity_loader import load_trusted_block_keys
from hierachain.journal.journal import EventJournal

if TYPE_CHECKING:
    from hierachain.adapters.database.postgres_adapter import PostgresAdapter
    from hierachain.adapters.database.redis_ledger import RedisLedgerAdapter

logger = logging.getLogger(__name__)


def _verify_chain_links(blocks: list[Block]) -> None:
    """Verify that each block's previous_hash matches the preceding block's hash."""
    for i in range(1, len(blocks)):
        if blocks[i].previous_hash != blocks[i - 1].hash:
            raise ValueError(
                f"Chain link BROKEN at block={blocks[i].index} "
                f"previous_hash={blocks[i].previous_hash[:16]} "
                f"expected={blocks[i - 1].hash[:16]}"
            )


def _block_from_dict(
    data: Mapping[str, object], trusted_public_keys: dict[str, bytes]
) -> Block:
    """Create a verified Block from persisted data and check its signature."""
    block = Block.from_verified_dict(data)
    public_key = trusted_public_keys.get(block.creator_id)
    if not get_block_verifier().verify_block_signature(block, public_key=public_key).is_valid:
        raise ValueError(f"Block signature invalid or untrusted: index={block.index}")
    return block


def latest_block_of(handler: object) -> Block | None:
    getter = getattr(handler, "latest_block", None)
    return cast(Block | None, getter()) if callable(getter) else getattr(handler, "last_block", None)


def record_processed_event(handler: object, event: PendingEvent) -> None:
    recorder = getattr(handler, "record_processed", None)
    if callable(recorder):
        recorder(event)
        return
    processed = getattr(handler, "processed_events")
    processed[event.event_id] = event


def processed_event(handler: object, event_id: str) -> PendingEvent | None:
    getter = getattr(handler, "get_processed", None)
    if callable(getter):
        return cast(PendingEvent | None, getter(event_id))
    processed = getattr(handler, "processed_events")
    return cast(PendingEvent | None, processed.get(event_id))


def has_processed_event(handler: object, event_id: str) -> bool:
    checker = getattr(handler, "has_processed", None)
    if callable(checker):
        return bool(checker(event_id))
    processed = getattr(handler, "processed_events")
    return event_id in processed


def clear_processed_events(handler: object) -> None:
    clearer = getattr(handler, "clear_processed", None)
    if callable(clearer):
        clearer()
        return
    processed = getattr(handler, "processed_events")
    processed.clear()


class OrderingStorageHandler:
    """Manages persistent storage and caching for blocks and events"""
    def __init__(self, config: Mapping[str, object]) -> None:
        self.config: Mapping[str, object] = config
        trusted_public_keys = cast(dict[str, bytes] | None, config.get("trusted_public_keys"))
        self.trusted_public_keys: dict[str, bytes] = (
            trusted_public_keys
            if trusted_public_keys is not None
            else load_trusted_block_keys(settings.BLOCK_TRUSTED_KEYS_FILE)
        )
        self.storage: SQLiteAdapter | PostgresAdapter | RedisLedgerAdapter = self._create_storage()
        self._memory_snapshot: bytes | None = None
        cache_size = cast(int, config.get("block_cache_size", 100))
        self.block_history: deque[Block] = deque(maxlen=cache_size)
        self.last_block: Block | None = None
        self.processed_events: dict[str, PendingEvent] = {}
        self.chain_name: str | None = cast(str | None, config.get("chain_name"))
        self._ordered_event_ids: set[str] | None = set() if self._storage_location()[0] == "redis" else None

    def _storage_location(self) -> tuple[str, str]:
        backend = cast(str, self.config.get("storage_backend") or "").strip().lower()
        db_url = cast(str, self.config.get("db_url") or "")
        return resolve_storage(backend, db_url)

    def _create_storage(self) -> SQLiteAdapter | PostgresAdapter | RedisLedgerAdapter:
        backend, database_location = self._storage_location()
        if backend == "redis":
            from hierachain.adapters.database.redis_ledger import RedisLedgerAdapter

            return RedisLedgerAdapter()
        if backend == "postgres":
            from hierachain.adapters.database.postgres_adapter import PostgresAdapter

            return PostgresAdapter(database_url=database_location)
        return SQLiteAdapter(database_path=database_location)

    def reopen(self) -> None:
        storage = self._create_storage()
        try:
            if isinstance(storage, SQLiteAdapter) and self._memory_snapshot is not None:
                storage.restore_memory(self._memory_snapshot)
        except Exception:
            storage.close()
            raise
        self.storage = storage
        self._memory_snapshot = None

    def restore_verified_history(self, blocks: list[Block], confirmed_count: int | None = None) -> None:
        count = len(blocks) if confirmed_count is None else confirmed_count
        self.last_block = blocks[count - 1] if count and count <= len(blocks) else None
        self.block_history.clear()

    def latest_block(self) -> Block | None:
        return self.last_block

    def clear_block_history(self) -> None:
        self.block_history.clear()

    def history_blocks(self) -> list[Block]:
        return list(self.block_history)

    def replace_block_history(self, blocks: deque[Block]) -> None:
        self.block_history = blocks

    def record_processed(self, event: PendingEvent) -> None:
        self.processed_events[event.event_id] = event

    def get_processed(self, event_id: str) -> PendingEvent | None:
        return self.processed_events.get(event_id)

    def has_processed(self, event_id: str) -> bool:
        return event_id in self.processed_events

    def clear_processed(self) -> None:
        self.processed_events.clear()

    def index_verified_events(self, blocks: list[Block]) -> None:
        if self._ordered_event_ids is not None:
            self._ordered_event_ids = {
                event_id
                for block in blocks
                for event in block.to_event_list()
                if isinstance(event_id := event.get("event_id"), str)
            }

    def may_have_ordered_event(self, event_id: str) -> bool:
        return self._ordered_event_ids is None or event_id in self._ordered_event_ids

    def save_block(self, block: Block, chain_name: str | None) -> tuple[int, float]:
        public_key = self.trusted_public_keys.get(block.creator_id)
        if not get_block_verifier().verify_block(block, public_key=public_key).is_valid:
            raise ValueError(f"Refusing to persist unsigned or untrusted block {block.index}")
        block_data = {
            "index": block.index,
            "hash": block.hash,
            "previous_hash": block.previous_hash,
            "timestamp": block.timestamp,
            "nonce": block.nonce,
            "events": block.to_event_list(),
            "metadata": {
                "merkle_root": block.merkle_root,
                "creator_id": block.creator_id,
                "signature": block.signature,
            },
            "merkle_root": block.merkle_root,
            "chain_name": chain_name
        }
        if not self.storage.save_block(block_data):
            raise RuntimeError(
                f"Storage adapter rejected block {block.index} for chain {chain_name}"
            )

        if self._ordered_event_ids is not None:
            self._ordered_event_ids.update(
                event_id for event in block_data["events"] if isinstance(event_id := event.get("event_id"), str)
            )

        for cached_index, cached_block in enumerate(self.block_history):
            if cached_block.index == block.index:
                self.block_history[cached_index] = block
                break
        else:
            if not self.block_history or block.index > self.block_history[-1].index:
                self.block_history.append(block)
        if self.last_block is None or block.index >= self.last_block.index:
            self.last_block = block
        
        # Consume timing state only for events in the persisted block.
        current_time = time.time()
        block_latency: float = 0.0
        for event in block_data["events"]:
            event_id: object = event.get("event_id")
            if isinstance(event_id, str):
                pending = self.processed_events.pop(event_id, None)
                if pending is not None:
                    block_latency += current_time - pending.received_at
        return len(block_data["events"]), block_latency

    def get_blocks(self, start_index: int) -> list[Block]:
        start_index = max(start_index, 0)
        if self.block_history and start_index >= self.block_history[0].index:
            offset = start_index - self.block_history[0].index
            return list(self.block_history)[offset:]
        return self._load_from_db(start_index)

    def _load_from_db(self, start_index: int) -> list[Block]:
        if isinstance(self.storage, SQLBase):
            with closing(self.storage.iter_blocks_from_index(start_index, self.chain_name)) as rows:
                return self._load_verified_rows(rows, start_index)
        rows = self.storage.get_blocks_from_index(start_index, chain_name=self.chain_name)
        return self._load_verified_rows(rows, start_index)

    def _load_verified_rows(self, rows: Iterable[Mapping[str, object]], start_index: int) -> list[Block]:
        blocks = []
        for expected_index, data in enumerate(rows, start=start_index):
            if data["index"] != expected_index:
                raise ValueError(f"Persisted chain has a gap at block {expected_index}")
            blocks.append(_block_from_dict(data, self.trusted_public_keys))

        # Verify chain integrity: every block's previous_hash must match
        # the preceding block's hash
        if len(blocks) > 1 and start_index == 0:
            _verify_chain_links(blocks)

        return blocks

    def get_blocks_from_db(self, start_index: int) -> list[Block]:
        """Always load from DB, bypassing in-memory cache.
        
        Used during rehydration to ensure we get the persisted state
        rather than any in-memory blocks that may have diverged.
        """
        start_index = max(start_index, 0)
        return self._load_from_db(start_index)

    def get_latest_block_from_db(self) -> Block | None:
        """Retrieve the latest block for this chain from DB."""
        data = self.storage.get_latest_block(chain_name=self.chain_name)
        if not data:
            return None
        return _block_from_dict(data, self.trusted_public_keys)

    def close(self) -> None:
        try:
            if isinstance(self.storage, SQLiteAdapter) and self.storage.database_path == ":memory:":
                snapshot = self.storage.snapshot_memory()
                if snapshot is not None:
                    self._memory_snapshot = snapshot
        finally:
            self.storage.close()


class OrderingRejections:
    def __init__(self, journal: EventJournal) -> None:
        self.journal: EventJournal = journal
        self._channels_by_event: dict[str, str] = {}

    def restore(self) -> None:
        channels_by_event: dict[str, str] = {}
        for record in self.journal.replay():
            event_id = record.get("entity_id")
            channel_id = record.get("channel_id")
            if (
                record.get("event") != REJECTED_EVENT
                or not isinstance(event_id, str) or not event_id
                or not isinstance(channel_id, str)
                or channels_by_event.get(event_id, channel_id) != channel_id
            ):
                raise ValueError("Invalid ordering rejection journal record")
            channels_by_event[event_id] = channel_id
        self._channels_by_event = channels_by_event

    def contains(self, event_id: str, channel_id: str | None = None) -> bool:
        stored_channel = self._channels_by_event.get(event_id)
        if stored_channel is None:
            return False
        if channel_id is not None and stored_channel != channel_id:
            raise ValueError(f"Event ID {event_id} is already bound to a different channel")
        return True

    def record(self, event: PendingEvent) -> None:
        if self.contains(event.event_id, event.channel_id):
            return
        result = self.journal.log_event({
            "entity_id": event.event_id,
            "event": REJECTED_EVENT,
            "timestamp": time.time(),
            "channel_id": event.channel_id,
        })
        if result is not True:
            raise RuntimeError(f"Could not persist rejection for event {event.event_id}")
        self._channels_by_event[event.event_id] = event.channel_id

    def close(self) -> None:
        self.journal.close()
