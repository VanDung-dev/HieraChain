"""
Compatibility wrappers for Sub-Chain proof submission.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING

from hierachain.hierarchical.sub_chain.base import SubChain

if TYPE_CHECKING:
    from hierachain.core.block import Block
    from hierachain.hierarchical.main_chain.base import MainChain
    from hierachain.network.remote_anchor import RemoteMainChainClient







def _submit_proof_for_sub_chain(
    sub_chain: SubChain,
    main_chain: MainChain,
    metadata_filter: Callable[[SubChain], Mapping[str, object]] | None,
    zk_proof: bytes | None = None,
    *,
    allow_replacement: bool = False,
) -> bool:
    return SubChain._submit_proof_for_sub_chain(
        sub_chain, main_chain, metadata_filter, zk_proof, allow_replacement=allow_replacement
    )

def _queue_remote_acknowledgement(
    sub_chain: SubChain, main_chain_name: str, block: Block, zk_proof_included: bool,
) -> None:
    SubChain._queue_remote_acknowledgement(sub_chain, main_chain_name, block, zk_proof_included)

def _submit_proof_to_remote_main(
    sub_chain: SubChain,
    client: RemoteMainChainClient,
    metadata_filter: Callable[[SubChain], Mapping[str, object]] | None = None,
    zk_proof: bytes | None = None,
) -> bool:
    return SubChain._submit_proof_to_remote_main(sub_chain, client, metadata_filter, zk_proof)

def _update_local_state_after_proof(
    sub_chain: SubChain,
    main_chain: MainChain,
    latest_block: Block,
    zk_proof: bytes | None
) -> None:
    SubChain._update_local_state_after_proof(sub_chain, main_chain, latest_block, zk_proof, now=time.time())

def _queue_proof_acknowledgement(
    sub_chain: SubChain, main_chain: MainChain, block: Block, zk_proof_included: bool,
) -> None:
    SubChain._queue_proof_acknowledgement(sub_chain, main_chain, block, zk_proof_included)

def _reconcile_proof_acknowledgements(sub_chain: SubChain, *, force: bool = True) -> None:
    SubChain._reconcile_proof_acknowledgements(sub_chain, force=force)

def _restore_proof_acknowledgements(sub_chain: SubChain, main_chain: MainChain) -> None:
    SubChain._restore_proof_acknowledgements(sub_chain, main_chain)

def _connect_sub_chain_to_main(sub_chain: SubChain, main_chain: MainChain) -> bool:
    return SubChain._connect_sub_chain_to_main(sub_chain, main_chain)

def _restore_proof_schedule(sub_chain: SubChain, main_chain: MainChain) -> bool:
    return SubChain._restore_proof_schedule(sub_chain, main_chain)


def _has_connection_event(sub_chain: SubChain, main_name: str) -> bool:
    return SubChain._has_connection_event(sub_chain, main_name)
