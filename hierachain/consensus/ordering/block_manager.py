"""
Block builder for the HieraChain ordering service.
"""

import asyncio
import logging
import time
from _thread import RLock
from collections.abc import Mapping
from queue import Queue
from typing import TYPE_CHECKING, SupportsFloat, SupportsIndex

from hierachain.consensus.ordering.types import BLOCK_CUT_EVENT, OrderingPausedError, OrderingStatus
from hierachain.core.block import Block
from hierachain.security.identity_loader import block_signer
from hierachain.security.verify.block_verifier import sign_block

if TYPE_CHECKING:
    from hierachain.consensus.ordering.block_builder import BlockBuilder
    from hierachain.consensus.ordering.lifecycle import OrderingLifecycleHost
    from hierachain.consensus.ordering.metrics import OrderingMetrics
    from hierachain.consensus.ordering.storage import OrderingStorageHandler
    from hierachain.journal.journal import EventJournal

logger = logging.getLogger(__name__)


def _configured_block_spacing(config: Mapping[str, object]) -> float:
    try:
        value = config.get("block_spacing") or 0.0
        if not isinstance(value, (str, bytes, bytearray, SupportsFloat, SupportsIndex)):
            return 0.0
        spacing = float(value)
    except (AttributeError, TypeError, ValueError):
        return 0.0
    return spacing if spacing > 0 else 0.0


class OrderingBlockManager:
    """Manages block creation, hashing, and committing to storage"""
    def __init__(self, service: "OrderingLifecycleHost") -> None:
        self.service: OrderingLifecycleHost = service
        self.storage_handler: OrderingStorageHandler = service.storage_handler
        self.block_builder: BlockBuilder = service.block_builder
        self.metrics: OrderingMetrics = service.metrics
        self.journal: EventJournal = service.journal
        self.commit_queue: Queue[Block] = service.commit_queue
        self.config: Mapping[str, object] = service.config
        
        # Serialize persistence with lockdown and status transitions.
        self._block_index_lock: RLock = service._commit_lock
        self.block_spacing: float = _configured_block_spacing(self.config)
        self._spacing_lock: asyncio.Lock = asyncio.Lock()

    async def create_block_async(self, events: list[dict[str, object]]) -> None:
        """Create a block asynchronously by offloading Merkle tree calculation."""
        if not events:
            return

        block = await asyncio.to_thread(Block, index=0, events=events)
        # Spacing belongs to block creation, so wait before taking the commit lock.
        async with self._spacing_lock:
            await self._wait_for_block_spacing()
            while not self.service.should_stop.is_set():
                try:
                    await asyncio.to_thread(self.commit_block, block)
                except OrderingPausedError:
                    # Keep the cut batch intact while maintenance freezes commits.
                    await asyncio.sleep(0.05)
                else:
                    return
        raise RuntimeError("Ordering service is stopping")

    async def _wait_for_block_spacing(self) -> None:
        if self.block_spacing <= 0:
            return
        previous_block = self.storage_handler.last_block
        if previous_block is None:
            return
        delay = previous_block.timestamp + self.block_spacing - time.time()
        if delay > 0:
            await asyncio.to_thread(self.service.should_stop.wait, delay)

    def _require_commit_allowed(self) -> None:
        if self.service.status == OrderingStatus.LOCKDOWN:
            raise OrderingPausedError("Ordering service is in lockdown")
        if self.service.should_stop.is_set() or self.service.status in (
            OrderingStatus.SHUTDOWN, OrderingStatus.ERROR,
        ):
            raise RuntimeError("Ordering service is stopping or unavailable")

    def commit_block(self, block: Block) -> None:
        """Commit a completed block to the commit queue and persistent storage"""
        
        # Use lock to ensure thread-safe block index assignment
        with self._block_index_lock:
            self._require_commit_allowed()
            try:
                previous_block = self.storage_handler.last_block
                block.index = self.service.blocks_created
                block.previous_hash = previous_block.hash if previous_block else "0"
                key_id, keypair = block_signer(self.service.node_identity)
                block.creator_id = key_id
                block.hash = block.calculate_hash()
                finalizer = getattr(self.service, "block_finalizer", None)
                if finalizer is not None:
                    block = finalizer(block, previous_block)
                self._require_commit_allowed()
                sign_block(block, key_id, keypair)
                self.service._unconfirmed_block = block
                self._persist_and_publish(block)
                
                if self.service.status == OrderingStatus.ACTIVE:
                    system_event = {
                        "event": BLOCK_CUT_EVENT,
                        "entity_id": "SYSTEM",
                        "timestamp": time.time(),
                        "details": {"block_index": block.index, "block_hash": block.hash}
                    }
                    self.journal.log_event(system_event)

            except Exception as e:
                logger.error("Failed to commit block #%d: %s", block.index, e)
                if self.service.status not in (
                    OrderingStatus.LOCKDOWN, OrderingStatus.SHUTDOWN, OrderingStatus.ERROR,
                ):
                    self.service.status = OrderingStatus.MAINTENANCE
                raise

    def _persist_and_publish(self, block: Block) -> None:
        chain_name = self.config.get("chain_name")
        if chain_name is not None and not isinstance(chain_name, str):
            raise TypeError("Ordering chain_name must be a string")
        tip = self.storage_handler.last_block
        if tip is not None and block.index == tip.index:
            if tip.hash != block.hash:
                raise RuntimeError(
                    f"Refusing to publish divergent block at index {block.index}"
                )
            self.service._unconfirmed_block = None
            return
        if tip is not None and block.index < tip.index:
            raise RuntimeError(
                f"Refusing to publish stale block {block.index} behind tip {tip.index}"
            )
        event_count, block_latency = self.storage_handler.save_block(block, chain_name)
        bootstrap = self.service._bootstrap_blocks
        if bootstrap is not None:
            bootstrap.append(block)
        self.commit_queue.put(block)
        self.service.blocks_created += 1
        self.service._unconfirmed_block = None
        self.metrics.record_block_created(event_count, block_latency)
        logger.info("Block #%d committed with %d events", block.index, event_count)

    async def recover_unconfirmed_block(self, block: Block) -> None:
        while True:
            try:
                with self._block_index_lock:
                    self._require_commit_allowed()
                    self._persist_and_publish(block)
                return
            except OrderingPausedError:
                await asyncio.sleep(0.05)

    async def check_timeout_block_creation(self, force: bool = False) -> None:
        """Check if block needs to be created due to timeout or forced"""
        if force or self.is_block_timeout():
            raw_block_data = self.block_builder.force_create_block()
            if raw_block_data:
                await self.create_block_async(raw_block_data)

    def is_block_timeout(self) -> bool:
        """Check if block timeout occurred in block builder"""
        return self.block_builder.is_batch_ready()
