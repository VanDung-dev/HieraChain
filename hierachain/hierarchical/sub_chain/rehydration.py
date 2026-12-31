"""Decide what a sub-chain restores from its ordering service at startup."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from queue import Empty, Queue
from typing import cast

from hierachain.core.block import Block
from hierachain.hierarchical.sub_chain.snapshot import read_snapshot, verify_snapshot
from hierachain.hierarchical.world_state import EntityState

logger = logging.getLogger(__name__)


def needs_rehydration(chain_name: str, local: Sequence[Block], stored_tip: Block) -> bool:
    """Whether the local chain lacks the stored tip or disagrees with it."""
    match = next((block for block in reversed(local) if block.index == stored_tip.index), None)
    if match is not None and match.hash == stored_tip.hash:
        logger.info(
            "Chain %s already up to date. Local index: %d, DB index: %d",
            chain_name, local[-1].index, stored_tip.index,
        )
        return False
    if local[-1].index >= stored_tip.index:
        logger.warning(
            "Chain %s has divergent state! DB index: %d, DB hash: %s, local hash: %s. Will rehydrate.",
            chain_name, stored_tip.index, stored_tip.hash, match.hash if match else None,
        )
    return True


def trusted_snapshot(
    chain_name: str, blocks: Sequence[Block], public_key_hex: str
) -> tuple[str, int, dict[str, EntityState]] | None:
    """Return the tip hash, tip index and states of a signed snapshot that matches the blocks."""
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


def drop_applied_blocks(queue: Queue[Block], chain: Sequence[Block]) -> None:
    """Drop queued blocks already present in the rehydrated chain."""
    # Runs before registration or consumer startup, so no caller can submit
    # new events while this startup queue is reconciled.
    applied = {block.index: block.hash for block in chain}
    remaining: list[Block] = []
    while True:
        try:
            block = queue.get_nowait()
        except Empty:
            break
        queue.task_done()
        if applied.get(block.index) != block.hash:
            remaining.append(block)

    for block in remaining:
        queue.put(block)

    conflicts = [block.index for block in remaining if block.index in applied]
    if conflicts:
        raise ValueError(f"Queued ordering blocks conflict with rehydrated blocks: {conflicts}")
