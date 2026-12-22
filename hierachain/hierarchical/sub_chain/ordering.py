"""
Compatibility wrappers for Sub-Chain ordering synchronization.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from hierachain.hierarchical.sub_chain.base import SubChain

if TYPE_CHECKING:
    from hierachain.core.block import Block


def _short_hash(block: Block) -> str:
    short = getattr(block, "short_hash", None)
    if callable(short):
        return short()
    value = block.hash
    return value[:16]


def _check_divergence_and_rehydrate(
    sub_chain: SubChain, latest_local: Block, latest_db: Block
) -> bool:
    return SubChain._check_divergence_and_rehydrate(sub_chain, latest_local, latest_db)


def _apply_rehydrated_blocks(sub_chain: SubChain, all_blocks: list[Block]) -> None:
    SubChain._apply_rehydrated_blocks(sub_chain, all_blocks)


def _rehydrate_chain_from_ordering_service(
    sub_chain: SubChain, _latest_block_os: Block | None
) -> None:
    SubChain._rehydrate_chain_from_ordering_service(sub_chain, _latest_block_os)


def _sync_chain_for_sub_chain(sub_chain: SubChain) -> None:
    SubChain._sync_chain(sub_chain)


def _discard_rehydrated_blocks_from_queue(sub_chain: SubChain) -> None:
    SubChain._discard_rehydrated_blocks_from_queue(sub_chain)
