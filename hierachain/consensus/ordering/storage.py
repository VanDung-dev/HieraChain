"""
Ordering storage handler for the HieraChain ordering service.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from contextlib import closing
from typing import TYPE_CHECKING, cast

from hierachain.adapters.database.base.sql_adapter import SQLBase
from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter
from hierachain.config.settings import settings
from hierachain.config.storage import resolve_storage
from hierachain.consensus.ordering.types import PendingEvent
from hierachain.core.block import Block, convert_events_to_arrow
from hierachain.security.identity_loader import load_trusted_block_keys
from hierachain.security.verify.block_verifier import get_block_verifier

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
    """Create a Block from dictionary data with hash verification."""
    block = object.__new__(Block)
    block.index = cast(int, data["index"])
    block.timestamp = cast(float, data["timestamp"])
    block.previous_hash = cast(str, data["previous_hash"])
    block.nonce = cast(int, data.get("nonce", 0))
    block.creator_id = cast(str | None, data.get("creator_id"))
    block.signature = cast(str | None, data.get("signature"))
    block.merkle_root = cast(str, data.get("merkle_root") or "")
    block._events = convert_events_to_arrow(cast(Sequence[Mapping[str, object]], data["events"]))

    calculated_merkle_root = block.calculate_merkle_root()
    if block.merkle_root != calculated_merkle_root:
        raise ValueError(
            f"Block Merkle root MISMATCH! block={block.index} "
            f"stored={block.merkle_root[:16]} "
            f"computed={calculated_merkle_root[:16]}"
        )

    # Recompute hash and compare with stored hash.
    # Verify the header only after checking the events against their Merkle root.
    stored_hash = cast(str, data["hash"])
    computed_hash = block.calculate_hash()
    if stored_hash != computed_hash:
        raise ValueError(
            f"Block hash MISMATCH! block={block.index} "
            f"stored={stored_hash[:16]} computed={computed_hash[:16]}"
        )
    block.hash = stored_hash
    public_key = trusted_public_keys.get(block.creator_id)
    if not get_block_verifier().verify_block_signature(block, public_key=public_key).is_valid:
        raise ValueError(f"Block signature invalid or untrusted: index={block.index}")
    return block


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
