"""
Block processing functions for Sub-Chain.
"""

import logging
import time
from typing import TYPE_CHECKING, TypedDict

from hierachain.consensus.ordering.types import OrderingStatus

if TYPE_CHECKING:
    from hierachain.core.block import Block
    from hierachain.hierarchical.sub_chain.base import SubChain

logger = logging.getLogger(__name__)


class FinalizedSubChainBlock(TypedDict):
    block_index: int
    block_hash: str
    events_count: int
    finalized_at: float
    domain_type: str


def _process_and_finalize_single_block(sub_chain: "SubChain", block: "Block") -> bool:
    """Apply an already finalized, signed and persisted ordering block unchanged."""
    with sub_chain.block_processing_lock:
        if sub_chain.add_block(block):
            sub_chain._apply_committed_block(block)
            sub_chain._maybe_write_snapshot(block)
            committed_ids = {
                event.get("event_id")
                for event in block.to_event_list()
                if isinstance(event.get("event_id"), str)
            }
            if committed_ids:
                with sub_chain.lock:
                    sub_chain.pending_events[:] = [
                        pending
                        for pending in sub_chain.pending_events
                        if pending.get("event_id") not in committed_ids
                    ]
            sub_chain.auto_submit_proof_if_needed()
            return True
        sub_chain.ordering_service.status = OrderingStatus.MAINTENANCE
        sub_chain.ordering_service.should_stop.set()
    logger.error("Failed to add ordered block %d", block.index)
    return False


def _finalize_sub_chain_block_for_chain(sub_chain: "SubChain") -> FinalizedSubChainBlock | None:
    """Finalize and return a block for the Main Chain."""
    last_block: Block | None = None

    # Serialize dequeue and application so concurrent flush/consumer calls keep FIFO order.
    with sub_chain.block_processing_lock:
        while True:
            block = sub_chain.ordering_service.get_next_block()
            if not block:
                break
            if not _process_and_finalize_single_block(sub_chain, block):
                break
            last_block = block

    if last_block is None:
        return None

    return {
        "block_index": last_block.index,
        "block_hash": last_block.hash,
        "events_count": len(last_block.events),
        "finalized_at": time.time(),
        "domain_type": sub_chain.domain_type,
    }


def _flush_pending_and_finalize_for_sub_chain(
    sub_chain: "SubChain", timeout: float
) -> FinalizedSubChainBlock | None:
    """Flush pending events and finalize the block."""
    logger.debug("flush_pending_and_finalize for %s", sub_chain.name)
    initial_len = len(sub_chain.chain)
    if not sub_chain.ordering_service.force_block_creation(timeout=timeout):
        return None

    with sub_chain.block_processing_lock:
        result = _finalize_sub_chain_block_for_chain(sub_chain)
        if result is not None:
            sub_chain._write_snapshot_now()
            return result
        if len(sub_chain.chain) <= initial_len:
            return None
        last_block = sub_chain.chain[-1]
        sub_chain._write_snapshot_now()
        return {
            "block_index": last_block.index,
            "block_hash": last_block.hash,
            "events_count": len(last_block.events),
            "finalized_at": time.time(),
            "domain_type": sub_chain.domain_type,
        }


def _consumer_loop(sub_chain: "SubChain") -> None:
    """Background loop to continuously pull and finalize blocks."""
    while sub_chain.running and not sub_chain.is_shutting_down:
        try:
            finalized = sub_chain.finalize_sub_chain_block()
            if finalized is None and sub_chain.ordering_service.status == OrderingStatus.ACTIVE:
                sub_chain.auto_submit_proof_if_needed()
            sub_chain._shutdown_event.wait(0.5)
        except Exception as e:
            logger.error("Error in block consumer loop: %s", e)
            sub_chain._shutdown_event.wait(1.0)
