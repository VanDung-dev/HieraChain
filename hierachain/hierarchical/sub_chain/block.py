"""
Compatibility wrappers for Sub-Chain block processing.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from hierachain.hierarchical.sub_chain.base import FinalizedSubChainBlock, SubChain

if TYPE_CHECKING:
    from hierachain.core.block import Block


def _process_and_finalize_single_block(sub_chain: SubChain, block: Block) -> bool:
    return SubChain._process_and_finalize_single_block(sub_chain, block)


def _finalize_sub_chain_block_for_chain(sub_chain: SubChain) -> FinalizedSubChainBlock | None:
    return SubChain._finalize_sub_chain_block_for_chain(sub_chain)


def _flush_pending_and_finalize_for_sub_chain(
    sub_chain: SubChain, timeout: float
) -> FinalizedSubChainBlock | None:
    return SubChain._flush_pending_and_finalize_for_sub_chain(sub_chain, timeout)


def _consumer_loop(sub_chain: SubChain) -> None:
    SubChain._run_consumer_loop(sub_chain)
