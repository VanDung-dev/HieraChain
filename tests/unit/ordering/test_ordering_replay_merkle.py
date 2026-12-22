"""Regression coverage for journal replay block payload integrity."""

import asyncio
import threading
from _thread import RLock
from queue import Queue
from typing import Self, cast

from hierachain.config.serialization import dumps_json, loads_json
from hierachain.config.settings import settings
from hierachain.consensus.ordering.block_builder import BlockBuilder
from hierachain.consensus.ordering.lifecycle import OrderingLifecycleHost
from hierachain.consensus.ordering.processor import OrderingProcessor
from hierachain.consensus.ordering.storage import _block_from_dict
from hierachain.consensus.ordering.types import OrderingStatus, PendingEvent
from hierachain.core.block import Block
from hierachain.core.identity_loader import (
    NodeIdentity,
    load_node_identity,
    load_trusted_block_keys,
)


class _Journal:
    def __init__(self, event: dict[str, object]) -> None:
        self.event: dict[str, object] = event

    def replay(self) -> list[dict[str, object]]:
        return [self.event]

    def log_event(self, _event: dict[str, object]) -> bool:
        return True


class _Metrics:
    def record_certified(self) -> None:
        pass

    def record_rejected(self) -> None:
        pass

    def record_block_created(self, _event_count: int, _latency: float) -> None:
        pass


class _Certifier:
    def validate(
        self,
        _event: PendingEvent,
        *,
        allow_stale_timestamp: bool = False,
    ) -> dict[str, bool]:
        assert allow_stale_timestamp
        return {"valid": True}


class _PostgresLikeStorage:
    """Keep the database JSONB round-trip and run the normal block decoder."""

    def __init__(self) -> None:
        self.storage: Self = self
        self.last_block: Block | None = None
        self.processed_events: dict[str, PendingEvent] = {}
        self.blocks: list[Block] = []

    def get_event_by_id(self, _event_id: str) -> None:
        return None

    def save_block(self, block: Block, _chain_name: str) -> tuple[int, float]:
        row: dict[str, object] = dict(block.to_dict())
        row["events"] = loads_json(dumps_json(row["events"]))
        restored = _block_from_dict(row, load_trusted_block_keys(settings.BLOCK_TRUSTED_KEYS_FILE))
        self.blocks.append(restored)
        self.last_block = restored
        return len(block.events), 0.0


class _ReplayService:
    def __init__(self, storage: _PostgresLikeStorage, event: dict[str, object], node_identity: NodeIdentity) -> None:
        self._commit_lock: RLock = threading.RLock()
        self.should_stop: threading.Event = threading.Event()
        self.event_pool: Queue[PendingEvent] = Queue()
        self.pending_events: dict[str, PendingEvent] = {}
        self.metrics: _Metrics = _Metrics()
        self.storage_handler: _PostgresLikeStorage = storage
        self.config: dict[str, object] = {"chain_name": "recovery-chain", "block_size": 1}
        self.block_builder: BlockBuilder = BlockBuilder(self.config)
        self.certifier: _Certifier = _Certifier()
        self.journal: _Journal = _Journal(event)
        self.commit_queue: Queue[Block] = Queue()
        self.blocks_created: int = 0
        self.status: OrderingStatus = OrderingStatus.MAINTENANCE
        self.node_identity: NodeIdentity = node_identity
        self._unconfirmed_block: Block | None = None
        self._recovery_blocks: list[Block] | None = None
        self._bootstrap_blocks: list[Block] | None = None


def test_journal_replay_block_payload_round_trips_with_postgres_jsonb() -> None:
    event: dict[str, object] = {
        "event_id": "replayed-event-1",
        "entity_id": "entity-1",
        "event": "record_created",
        "timestamp": 1.0,
        "details": {"source": "journal"},
        "data": {"value": 42, "unit": "items"},
    }
    storage = _PostgresLikeStorage()
    node_identity = load_node_identity()
    assert node_identity is not None
    service = _ReplayService(storage, event, node_identity)

    processor = OrderingProcessor(cast(OrderingLifecycleHost, service))
    asyncio.run(processor.recovery.recover_state_async())

    assert len(storage.blocks) == 1
    restored = storage.blocks[0]
    assert restored.to_event_list() == [event]
    assert restored.calculate_merkle_root() == restored.merkle_root
