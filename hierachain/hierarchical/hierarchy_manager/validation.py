"""
Cross-chain consistency validation for HierarchyManager.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from contextlib import nullcontext
from typing import TYPE_CHECKING, NotRequired, TypedDict

from hierachain.core.block_verifier import BlockVerifier, get_block_verifier
from hierachain.core.blockchain import Blockchain
from hierachain.core.proof_contract import proof_covered_block

if TYPE_CHECKING:
    from hierachain.hierarchical.hierarchy_manager.contracts import HierarchyHost
    from hierachain.hierarchical.main_chain.base import MainChain
    from hierachain.hierarchical.sub_chain.base import SubChain

logger = logging.getLogger(__name__)


class ChainBlockVerification(TypedDict):
    valid: bool
    message: str


class ProofConsistency(TypedDict):
    consistent: bool
    tip_anchored: bool
    pending: bool
    reason: str | None
    chain_height: int
    last_block_index: int | None
    latest_proof_hash: NotRequired[str | None]
    latest_block_hash: NotRequired[str | None]
    latest_proof_block_index: NotRequired[int | None]


class CrossChainConsistency(TypedDict):
    timestamp: float
    main_chain_valid: bool
    overall_consistent: bool
    block_verification: dict[str, ChainBlockVerification]
    sub_chain_validation: dict[str, bool]
    proof_consistency: dict[str, ProofConsistency]


def _verify_chain_blocks(verifier: BlockVerifier, _name: str, chain: Blockchain) -> ChainBlockVerification:
    """Verify chain blocks using the provided verifier."""
    result = verifier.verify_chain(chain.chain, chain.trusted_public_keys)
    return {"valid": result.is_valid, "message": result.message}


def _validate_all_sub_chains(
    sub_chains: Mapping[str, SubChain], verifier: BlockVerifier
) -> tuple[dict[str, bool], dict[str, ChainBlockVerification], bool]:
    """Perform validation for all sub-chains."""
    sub_validation = {}
    block_verification = {}
    consistent: bool = True

    for name, chain in sub_chains.items():
        is_valid = chain.is_chain_valid()
        sub_validation[name] = is_valid
        sub_res = _verify_chain_blocks(verifier, name, chain)
        block_verification[name] = sub_res

        if not is_valid or not sub_res["valid"]:
            consistent = False
            logger.warning("Sub-chain %s verification failed", name)

    return sub_validation, block_verification, consistent


def _compute_proof_consistency(
    main_chain: MainChain, sub_chains: Mapping[str, SubChain]
) -> dict[str, ProofConsistency]:
    """Compute proof consistency between main chain and sub-chains."""
    consistency_report: dict[str, ProofConsistency] = {}
    for name, chain in sub_chains.items():
        with getattr(chain, "lock", None) or nullcontext():
            latest_block = chain.get_latest_block()
            receipt_getter = getattr(main_chain, "latest_proof_receipt", None)
            if callable(receipt_getter):
                latest_proof = receipt_getter(name)
            else:
                latest_proofs = getattr(main_chain, "latest_proofs", {})
                latest_proof = latest_proofs.get(name) if isinstance(latest_proofs, Mapping) else None
            chain_height = len(chain.chain)
            block_index = latest_block.index if latest_block else None

            def submission_is_due() -> bool:
                should_submit = getattr(chain, "should_submit_proof", None)
                if not callable(should_submit):
                    return True
                try:
                    return bool(should_submit())
                except Exception:
                    logger.exception("Could not determine proof schedule for %s", name)
                    return True

            if not latest_proof:
                pending: bool = latest_block is not None and not submission_is_due()
                consistency_report[name] = {
                    "consistent": False,
                    "tip_anchored": False,
                    "pending": pending,
                    "reason": (
                        "No proof submitted yet; the current tip is within the "
                        "configured submission interval"
                        if pending
                        else "No proof submitted for the current Sub-Chain tip"
                    ),
                    "chain_height": chain_height,
                    "last_block_index": block_index,
                }
                continue

            proof_hash = latest_proof.get("proof_hash")
            matches_tip = (
                latest_block is not None
                and isinstance(proof_hash, str)
                and proof_hash == latest_block.hash
            )
            anchored_index = latest_proof.get("latest_block_index")
            tip_advanced = (
                isinstance(anchored_index, int)
                and not isinstance(anchored_index, bool)
                and isinstance(block_index, int)
                and block_index > anchored_index
            )
            covers_events = proof_covered_block(chain, latest_proof) is not None
            pending = not covers_events and tip_advanced and not submission_is_due()
            consistency_report[name] = {
                "consistent": covers_events,
                "tip_anchored": matches_tip,
                "pending": pending,
                "reason": (
                    None
                    if covers_events
                    else (
                        "The Sub-Chain tip advanced and its next proof is not yet due"
                        if pending
                        else "The latest MainChain proof does not match the current "
                        "Sub-Chain tip"
                    )
                ),
                "latest_proof_hash": proof_hash,
                "latest_block_hash": latest_block.hash if latest_block else None,
                "latest_proof_block_index": anchored_index,
                "chain_height": chain_height,
                "last_block_index": block_index,
            }

    return consistency_report


def _validate_cross_chain_consistency(manager: HierarchyHost) -> CrossChainConsistency:
    """Validate cross-chain consistency."""
    verifier = get_block_verifier()
    timestamp = time.time()
    main_chain_valid = manager.main_chain.is_chain_valid()
    main_res = _verify_chain_blocks(verifier, "main_chain", manager.main_chain)
    sub_val, block_ver, sub_consistent = _validate_all_sub_chains(
        manager.sub_chains, verifier
    )
    proof_consistency = _compute_proof_consistency(
        manager.main_chain, manager.sub_chains
    )
    return {
        "timestamp": timestamp,
        "main_chain_valid": main_chain_valid,
        "overall_consistent": (
            main_res["valid"] and sub_consistent and all(proof["consistent"] for proof in proof_consistency.values())
        ),
        "block_verification": {"main_chain": main_res, **block_ver},
        "sub_chain_validation": sub_val,
        "proof_consistency": proof_consistency,
    }
