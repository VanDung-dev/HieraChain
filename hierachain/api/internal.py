"""Internal node-to-node endpoints (PoF endorsement and remote anchoring)."""

from __future__ import annotations

import hmac
import time
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, HTTPException, Request, status

from hierachain.api.ledger.access import enforce_chain_access
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.cluster.cross_level_sync_types import ProofAnchorConflict
from hierachain.config.settings import get_settings
from hierachain.consensus.ordering.storage import _block_from_dict
from hierachain.consensus.proof_of_federation import (
    ProofOfFederation,
    _strip_endorsements,
)
from hierachain.core.block import Block
from hierachain.core.proof_contract import find_proof_at_index, iter_proof_events, registration_matches
from hierachain.core.utils import sanitize_metadata_for_main_chain
from hierachain.network.remote_anchor import AnchorReceipt, verify_anchor_signature
from hierachain.security.secure_logging import SecureLogger
from hierachain.security.verify.api_key_verifier import require_proof_access
from hierachain.serialization import require_json_int, require_json_object, require_json_string

api_logger = SecureLogger("hierachain.api.internal")

if TYPE_CHECKING:
    from hierachain.hierarchical.hierarchy_manager.base import HierarchyManager
    from hierachain.hierarchical.main_chain.base import MainChain

router = APIRouter(prefix="/internal", tags=["internal"])
anchor_router = APIRouter(prefix="/internal/mainchain", tags=["internal-mainchain"])


def _previous_block(chain: object, index: int) -> Block | None:
    if index <= 0:
        return None
    blocks = getattr(chain, "chain", None)
    if not isinstance(blocks, list) or index - 1 >= len(blocks):
        return None
    previous = blocks[index - 1]
    if not isinstance(previous, Block) or previous.index != index - 1:
        return None
    return previous


@router.post("/pof/endorse", response_model=None)
async def endorse_pof(
    request: Request,
    manager: HierarchyManager = Depends(get_hierarchy_manager),
) -> dict[str, object]:
    token = get_settings().POF_TRANSPORT_TOKEN
    if not token:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="PoF endorsement transport is not configured",
        )
    if not hmac.compare_digest(request.headers.get("X-PoF-Token", ""), token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid PoF transport token",
        )
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid endorsement request body",
        ) from exc
    if not isinstance(body, dict):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid endorsement request body",
        )
    chain_name = body.get("chain_name")
    proposal_data = body.get("block")
    if not isinstance(chain_name, str) or not chain_name or not isinstance(proposal_data, dict):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid endorsement request fields",
        )
    try:
        proposal = Block.from_dict(proposal_data)
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid endorsement proposal block",
        ) from exc

    if chain_name == manager.main_chain.name:
        chain: object = manager.main_chain
    else:
        chain = manager.get_sub_chain(chain_name)
    if chain is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Unknown chain for PoF endorsement",
        )
    consensus = getattr(chain, "consensus", None)
    if not isinstance(consensus, ProofOfFederation):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Chain does not use ProofOfFederation",
        )
    own_id = consensus.own_leader_id()
    if own_id is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="This node has no configured PoF leader identity",
        )
    previous_block = _previous_block(chain, proposal.index)
    if proposal.index > 0 and previous_block is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="PoF endorsement refused",
        )
    if not consensus.verify_endorsement_proposal(proposal, previous_block):
        api_logger.audit(
            action="pof_endorse", resource="endorsement", success=False,
            chain_name=chain_name, leader_id=own_id, block_index=proposal.index,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="PoF endorsement refused",
        )
    unsigned = _strip_endorsements(proposal)
    details = consensus.sign_endorsement(unsigned.hash, own_id, unsigned.index)
    if details is not None:
        api_logger.audit(
            action="pof_endorse", resource="endorsement", success=True,
            chain_name=chain_name, leader_id=own_id, block_index=unsigned.index,
        )
    if details is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="PoF endorsement refused",
        )
    return details


def _anchor_audit(success: bool, sub_chain_name: str, device_id: str, block_index: int) -> None:
    api_logger.audit(
        action="remote_anchor", resource="anchor", success=success,
        chain_name=sub_chain_name, leader_id=device_id, block_index=block_index,
    )


def _bound_device_id(main_chain: MainChain, sub_chain_name: str) -> str:
    registration = main_chain.sub_chain_metadata.get(sub_chain_name)
    if isinstance(registration, dict):
        device_id = registration.get("device_id")
        if isinstance(device_id, str):
            return device_id
    return ""


def _latest_anchor_index(main_chain: MainChain, sub_chain_name: str) -> int | None:
    latest_index: int | None = None
    for event in iter_proof_events(main_chain, sub_chain_name):
        details = event.get("details")
        if event.get("event") != "proof_submission" or not isinstance(details, dict):
            continue
        if details.get("sub_chain_name") != sub_chain_name:
            continue
        metadata = event.get("metadata")
        if isinstance(metadata, dict):
            anchored_index = metadata.get("latest_block_index")
            if isinstance(anchored_index, int) and (
                latest_index is None or anchored_index > latest_index
            ):
                latest_index = anchored_index
    return latest_index


def _receipt_for(
    main_chain: MainChain, sub_chain_name: str, device_id: str, status_text: str, block_index: int,
) -> AnchorReceipt:
    proof_id: str = ""
    proof_hash: str = ""
    event = find_proof_at_index(main_chain, sub_chain_name, block_index)
    if event is not None:
        details = event.get("details")
        if isinstance(details, dict):
            raw_proof_id = details.get("proof_id")
            proof_id = raw_proof_id if isinstance(raw_proof_id, str) else ""
            raw_proof_hash = details.get("proof_hash")
            proof_hash = raw_proof_hash if isinstance(raw_proof_hash, str) else ""
    return AnchorReceipt(
        main_chain_name=main_chain.name,
        sub_chain=sub_chain_name,
        device_id=device_id,
        block_index=block_index,
        proof_id=proof_id,
        proof_hash=proof_hash,
        status=status_text,
    )


@anchor_router.post("/anchors", response_model=None)
async def submit_remote_anchor(
    request: Request,
    context: dict[str, object] = Depends(require_proof_access),
    manager: HierarchyManager = Depends(get_hierarchy_manager),
) -> dict[str, object]:
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid remote anchor body",
        ) from exc
    if not isinstance(body, dict):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid remote anchor body",
        )
    typed: dict[str, object] = {str(key): value for key, value in body.items()}
    try:
        device_id = require_json_string(typed.get("device_id"))
        sub_chain_name = require_json_string(typed.get("sub_chain"))
        domain_type = require_json_string(typed.get("domain_type"))
        block_index = require_json_int(typed.get("block_index"))
        proof_hash = require_json_string(typed.get("proof_hash"))
        merkle_root = require_json_string(typed.get("merkle_root"))
        metadata_raw = require_json_object(typed.get("metadata"))
        block_raw = require_json_object(typed.get("block"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid remote anchor fields",
        ) from exc
    if not device_id or not sub_chain_name or not domain_type or block_index < 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid remote anchor fields",
        )

    enforce_chain_access(manager, sub_chain_name, context, "proofs")
    main_chain = manager.main_chain
    trusted_keys = main_chain.trusted_public_keys
    public_key = trusted_keys.get(device_id)
    if public_key is None:
        _anchor_audit(False, sub_chain_name, device_id, block_index)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Unknown device identity",
        )
    if not verify_anchor_signature(typed, public_key):
        _anchor_audit(False, sub_chain_name, device_id, block_index)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid anchor signature",
        )

    block_data: dict[str, object] = {str(key): value for key, value in block_raw.items()}
    try:
        block = _block_from_dict(block_data, trusted_keys)
    except (KeyError, TypeError, ValueError) as exc:
        _anchor_audit(False, sub_chain_name, device_id, block_index)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Anchor block verification failed",
        ) from exc
    if block.creator_id != device_id:
        _anchor_audit(False, sub_chain_name, device_id, block_index)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Anchor block creator does not match device identity",
        )
    if block.index != block_index or block.hash != proof_hash or block.merkle_root != merkle_root:
        _anchor_audit(False, sub_chain_name, device_id, block_index)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Anchor fields do not match signed block",
        )

    if sub_chain_name in main_chain.registered_sub_chains:
        registration = main_chain.sub_chain_metadata.get(sub_chain_name)
        bound_device = _bound_device_id(main_chain, sub_chain_name)
        if not registration_matches(registration, sub_chain_name, domain_type) or (
            bound_device and bound_device != device_id
        ):
            _anchor_audit(False, sub_chain_name, device_id, block_index)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Sub-chain registration does not match anchor device",
            )
    else:
        registered = main_chain.register_sub_chain(sub_chain_name, {
            "domain_type": domain_type,
            "sub_chain_name": sub_chain_name,
            "device_id": device_id,
            "connected_at": time.time(),
            "capabilities": ["proof_submission"],
        })
        if not registered:
            registration_after = main_chain.sub_chain_metadata.get(sub_chain_name)
            bound_device_after = _bound_device_id(main_chain, sub_chain_name)
            if sub_chain_name not in main_chain.registered_sub_chains or not registration_matches(
                registration_after, sub_chain_name, domain_type
            ) or (bound_device_after and bound_device_after != device_id):
                _anchor_audit(False, sub_chain_name, device_id, block_index)
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Sub-chain registration does not match anchor device",
                )

    existing_event = find_proof_at_index(main_chain, sub_chain_name, block_index)
    if existing_event is not None:
        existing_details = existing_event.get("details")
        if isinstance(existing_details, dict) and existing_details.get("proof_hash") == proof_hash:
            _anchor_audit(True, sub_chain_name, device_id, block_index)
            return dict(_receipt_for(main_chain, sub_chain_name, device_id, "already_anchored", block_index))
        _anchor_audit(False, sub_chain_name, device_id, block_index)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conflicting proof already anchored at this block index",
        )

    latest_index = _latest_anchor_index(main_chain, sub_chain_name)
    if latest_index is not None and block_index < latest_index:
        _anchor_audit(False, sub_chain_name, device_id, block_index)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Stale anchor block index",
        )

    metadata: dict[str, object] = {str(key): value for key, value in metadata_raw.items()}
    sanitized_metadata = sanitize_metadata_for_main_chain(metadata)
    sanitized_metadata["domain_type"] = domain_type
    sanitized_metadata["latest_block_index"] = block.index
    sanitized_metadata["latest_merkle_root"] = block.merkle_root

    zk_proof: bytes | None = None
    zk_raw = typed.get("zk_proof_hex")
    if zk_raw is not None:
        if not isinstance(zk_raw, str):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid remote anchor fields",
            )
        try:
            zk_proof = bytes.fromhex(zk_raw)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid remote anchor fields",
            ) from exc

    try:
        accepted = main_chain.add_proof(
            sub_chain_name=sub_chain_name,
            proof_hash=block.hash,
            metadata=sanitized_metadata,
            zk_proof=zk_proof,
        )
    except ProofAnchorConflict as exc:
        _anchor_audit(False, sub_chain_name, device_id, block_index)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conflicting proof already anchored at this block index",
        ) from exc
    if not accepted:
        _anchor_audit(False, sub_chain_name, device_id, block_index)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Remote anchor rejected by main chain",
        )

    _anchor_audit(True, sub_chain_name, device_id, block_index)
    return dict(_receipt_for(main_chain, sub_chain_name, device_id, "anchored", block_index))


@anchor_router.get("/anchors/{sub_chain_name}/latest", response_model=None)
async def fetch_latest_remote_anchor(
    sub_chain_name: str,
    context: dict[str, object] = Depends(require_proof_access),
    manager: HierarchyManager = Depends(get_hierarchy_manager),
) -> dict[str, object]:
    enforce_chain_access(manager, sub_chain_name, context, "proofs")
    main_chain = manager.main_chain
    latest_index = _latest_anchor_index(main_chain, sub_chain_name)
    if latest_index is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No remote anchor for sub-chain",
        )
    device_id = _bound_device_id(main_chain, sub_chain_name)
    return dict(_receipt_for(
        main_chain, sub_chain_name, device_id, "anchored", latest_index,
    ))
