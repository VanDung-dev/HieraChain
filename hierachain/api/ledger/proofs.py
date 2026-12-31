"""API Ledger — proof submission endpoint.

Submit cryptographic proofs from a sub-chain to the main chain.
"""

from contextlib import nullcontext

from fastapi import APIRouter, Depends, HTTPException, Response, status
from starlette.concurrency import run_in_threadpool

from hierachain.api.ledger.access import require_chain_proof
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.api.ledger.schemas import ProofSubmissionResponse
from hierachain.cluster.cross_level_sync_types import ProofAnchorConflict
from hierachain.config.secure_logging import SecureLogger
from hierachain.hierarchical.hierarchy_manager import HierarchyManager

router = APIRouter(tags=["HieraChain"])
api_logger = SecureLogger("hierachain.api.ledger")


@router.post(
    "/chains/{chain_name}/submit-proof",
    response_model=ProofSubmissionResponse,
    dependencies=[Depends(require_chain_proof)]
)
async def submit_proof(
    chain_name: str, response: Response, manager: HierarchyManager = Depends(get_hierarchy_manager)
) -> ProofSubmissionResponse:
    result = await run_in_threadpool(_submit_proof, chain_name, manager)
    if result.main_chain_block_index is None:
        response.status_code = status.HTTP_202_ACCEPTED
    return result


def _submit_proof(chain_name: str, manager: HierarchyManager) -> ProofSubmissionResponse:
    try:
        sub_chain = manager.get_sub_chain(chain_name)
        if not sub_chain:
            raise HTTPException(
                status_code=404, detail=f"Sub-chain '{chain_name}' not found"
            )

        main_chain = manager.get_main_chain()
        if not main_chain:
            raise HTTPException(
                status_code=500, detail="Main chain not available"
            )

        with getattr(sub_chain, "lock", None) or nullcontext():
            tip = sub_chain.get_latest_block()
            if manager.submit_proof_to_main_chain(chain_name) is not True:
                if main_chain.has_queued_proof(chain_name):
                    return ProofSubmissionResponse(
                        success=True,
                        message=f"Proof from '{chain_name}' is queued until the federation finalizes it",
                        proof_hash=tip.hash,
                        sub_chain_block_index=tip.index,
                    )
                raise HTTPException(
                    status_code=500, detail="Failed to submit proof to main chain"
                )
            proof = main_chain.latest_proof_receipt(chain_name)
            if proof is None:
                raise HTTPException(status_code=500, detail="Durable MainChain proof is unavailable")
            if proof.get("proof_hash") != tip.hash:
                raise ProofAnchorConflict("The durable proof does not match the requested SubChain tip")

        return ProofSubmissionResponse(
            success=True,
            message=f"Proof submitted from '{chain_name}' to main chain",
            proof_id=proof.get("proof_id"),
            proof_hash=proof["proof_hash"],
            main_chain_block_index=proof["block_index"],
            sub_chain_block_index=proof.get("latest_block_index"),
        )
    except ProofAnchorConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as e:
        api_logger.error("Failed to submit proof", error=str(e), chain_name=chain_name)
        raise HTTPException(
            status_code=500,
            detail="Failed to submit proof. An internal error has occurred."
        ) from e
