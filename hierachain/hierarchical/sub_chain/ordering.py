"""
Ordering service rehydration and sync functions for Sub-Chain.
"""

import logging
from queue import Empty
from typing import TYPE_CHECKING, cast

from hierachain.consensus.ordering.storage import _verify_chain_links
from hierachain.core.block import Block
from hierachain.core.blockchain import Blockchain
from hierachain.hierarchical.sub_chain.snapshot import read_snapshot, verify_snapshot
from hierachain.state.world_state import EntityState

if TYPE_CHECKING:
    from hierachain.hierarchical.sub_chain.base import SubChain

logger = logging.getLogger(__name__)


def _check_divergence_and_rehydrate(
    sub_chain: "SubChain", latest_local: Block, latest_db: Block
) -> bool:
    """Check for state divergence between local and database. Returns True if rehydrate is needed."""
    if latest_local.index > latest_db.index:
        local_at_db_tip = next(
            (block for block in getattr(sub_chain, "chain", []) if block.index == latest_db.index),
            None,
        )
        if local_at_db_tip is None or local_at_db_tip.hash != latest_db.hash:
            logger.warning(
                "Chain %s has divergent state! DB index: %d, DB hash: %s, local hash: %s. Will rehydrate.",
                sub_chain.name,
                latest_db.index,
                latest_db.hash[:16] if latest_db.hash else "None",
                local_at_db_tip.hash[:16] if local_at_db_tip and local_at_db_tip.hash else "None",
            )
            return True
        logger.info(
            "Chain %s already up to date with more blocks. Local index: %d, DB index: %d",
            sub_chain.name, latest_local.index, latest_db.index,
        )
        return False

    if latest_local.index == latest_db.index:
        local_hash = latest_local.hash
        db_hash = latest_db.hash
        if local_hash == db_hash:
            logger.info(
                "Chain %s already up to date. Local index: %d, hash: %s",
                sub_chain.name, latest_local.index, local_hash[:16] if local_hash else "None",
            )
            return False
        logger.warning(
            "Chain %s has divergent block at index %d! Local hash: %s, DB hash: %s. Rehydrating.",
            sub_chain.name, latest_local.index,
            local_hash[:16] if local_hash else "None",
            db_hash[:16] if db_hash else "None"
        )
        return True

    return True


def _snapshot_tip(
    chain_name: str, blocks: list[Block], public_key_hex: str
) -> tuple[str, int, dict[str, EntityState]] | None:
    snapshot = read_snapshot(chain_name)
    if snapshot is None or snapshot.get("version") != 1:
        return None
    if snapshot.get("chain_name") != chain_name or not verify_snapshot(snapshot, public_key_hex):
        logger.warning("Discarding unsigned or invalid snapshot for chain %s", chain_name)
        return None
    tip_index = snapshot.get("tip_index")
    tip_hash = snapshot.get("tip_hash")
    states = snapshot.get("world_state")
    if (
        type(tip_index) is not int
        or not isinstance(tip_hash, str)
        or not isinstance(states, dict)
        or any(not isinstance(state, dict) for state in states.values())
        or not 0 <= tip_index < len(blocks)
    ):
        return None
    block = blocks[tip_index]
    if block.index != tip_index or block.hash != tip_hash:
        return None
    return tip_hash, tip_index, cast(dict[str, EntityState], states)


def _apply_rehydrated_blocks(sub_chain: "SubChain", all_blocks: list[Block]) -> None:
    """Refresh local state from blocks verified by the ordering storage handler."""
    if all_blocks and (
        all_blocks[0].previous_hash != "0"
        or any(type(block.index) is not int or block.index != index for index, block in enumerate(all_blocks))
    ):
        raise ValueError(f"Chain {sub_chain.name} has an invalid block sequence during rehydration")
    _verify_chain_links(all_blocks)
    snapshot_tip = _snapshot_tip(
        sub_chain.name, all_blocks,
        sub_chain.node_identity.block_signing_keypair.public_key,
    )
    with sub_chain.lock:
        sub_chain.chain.clear()
        sub_chain.world_state.clear()
        for block in all_blocks:
            sub_chain.chain.append(block)
        if snapshot_tip is not None:
            tip_hash, tip_index, states = snapshot_tip
            sub_chain.world_state.restore(states, tip_index, tip_hash)
            for block in all_blocks[tip_index + 1:]:
                sub_chain.world_state.apply_block(block)
        else:
            for block in all_blocks:
                sub_chain.world_state.apply_block(block)
        Blockchain._rebuild_event_indexes(sub_chain)


def _rehydrate_chain_from_ordering_service(
    sub_chain: "SubChain", _latest_block_os: Block | None
) -> None:
    """Rehydrate the local chain from the Ordering Service."""
    all_blocks: list[Block] | None = sub_chain.ordering_service.take_bootstrap_blocks()
    if all_blocks is None:
        all_blocks = sub_chain.ordering_service.storage_handler.get_blocks_from_db(start_index=0)

    if not all_blocks:
        return

    latest_local = sub_chain.get_latest_block()
    latest_db = all_blocks[-1]

    should_rehydrate = _check_divergence_and_rehydrate(sub_chain, latest_local, latest_db)
    if not should_rehydrate:
        return

    _apply_rehydrated_blocks(sub_chain, all_blocks)

    logger.info(
        "Rehydrated %d blocks from Ordering Service. Latest index: %d",
        len(all_blocks), all_blocks[-1].index if all_blocks else 0,
    )


def _sync_chain_for_sub_chain(sub_chain: "SubChain") -> None:
    """Synchronize local chain with Ordering Service (Rehydration)."""
    _rehydrate_chain_from_ordering_service(sub_chain, None)
    _discard_rehydrated_blocks_from_queue(sub_chain)


def _discard_rehydrated_blocks_from_queue(sub_chain: "SubChain") -> None:
    """Drop queued blocks already present in the rehydrated chain."""
    # Called from SubChain.__init__ before registration or consumer startup, so
    # no caller can submit new events while this startup queue is reconciled.
    queue = sub_chain.ordering_service.commit_queue
    rehydrated_hashes = {block.index: block.hash for block in sub_chain.chain}
    pending_blocks = []
    conflicting_indexes = []

    while True:
        try:
            block = queue.get_nowait()
        except Empty:
            break

        queue.task_done()
        if block.index not in rehydrated_hashes:
            pending_blocks.append(block)
        elif block.hash != rehydrated_hashes[block.index]:
            pending_blocks.append(block)
            conflicting_indexes.append(block.index)

    for block in pending_blocks:
        queue.put(block)

    if conflicting_indexes:
        raise ValueError(
            "Queued ordering blocks conflict with rehydrated blocks: "
            f"{conflicting_indexes}"
        )
