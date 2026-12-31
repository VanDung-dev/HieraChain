"""Internal node-to-node endpoints for remote anchoring."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, HTTPException, Request, status
from starlette.concurrency import run_in_threadpool

from hierachain.api.ledger.access import enforce_chain_access
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.cluster.cross_level_sync_types import ProofAnchorConflict
from hierachain.config.secure_logging import SecureLogger
from hierachain.config.serialization import (
    require_json_float,
    require_json_int,
    require_json_object,
    require_json_string,
)
from hierachain.core.block import Block
from hierachain.core.block_verifier import get_block_verifier
from hierachain.core.proof_contract import find_proof_at_index, iter_proof_events, registration_matches
from hierachain.core.utils import sanitize_metadata_for_main_chain
from hierachain.network.remote_anchor import AnchorReceipt, _public_key_hex, verify_anchor_signature
from hierachain.security.verify.api_key_verifier import require_proof_access

api_logger = SecureLogger("hierachain.api.internal")

if TYPE_CHECKING:
    from hierachain.hierarchical.hierarchy_manager.base import HierarchyManager
    from hierachain.hierarchical.main_chain.base import MainChain

anchor_router = APIRouter(prefix="/internal/mainchain", tags=["internal-mainchain"])


def _anchor_audit(success: bool, sub_chain_name: str, device_id: str, block_index: int) -> None:
    api_logger.audit(
        action="remote_anchor", resource="anchor", success=success,
        chain_name=sub_chain_name, leader_id=device_id, block_index=block_index,
    )


def _bound_device_id(main_chain: MainChain, sub_chain_name: str) -> str:
    registration = main_chain.sub_chain_registration(sub_chain_name)
    if isinstance(registration, dict):
        device_id = registration.get("device_id")
        if isinstance(device_id, str):
            return device_id
    return ""


def _latest_anchor_index(main_chain: MainChain, sub_chain_name: str) -> int | None:
    for event in iter_proof_events(main_chain, sub_chain_name):
        details = event.get("details")
        if event.get("event") != "proof_submission" or not isinstance(details, dict):
            continue
        if details.get("sub_chain_name") != sub_chain_name:
            continue
        metadata = event.get("metadata")
        if isinstance(metadata, dict):
            anchored_index = metadata.get("latest_block_index")
            if isinstance(anchored_index, int):
                return anchored_index
    return None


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


def _anchored_block_header(data: Mapping[str, object], trusted_keys: Mapping[str, bytes]) -> Block:
    block = Block(
        index=require_json_int(data["index"]),
        events=[],
        timestamp=require_json_float(data["timestamp"]),
        previous_hash=require_json_string(data["previous_hash"]),
        nonce=require_json_int(data["nonce"]),
        merkle_root=require_json_string(data["merkle_root"]),
        creator_id=require_json_string(data["creator_id"]),
        signature=require_json_string(data["signature"]),
    )
    public_key = trusted_keys.get(require_json_string(data["creator_id"]))
    if block.hash != data["hash"]:
        raise ValueError("Anchored block hash mismatch")
    if not get_block_verifier().verify_block_signature(block, public_key=public_key).is_valid:
        raise ValueError("Anchored block signature is invalid")
    return block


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
    return await run_in_threadpool(_accept_remote_anchor, typed, context, manager)


def _accept_remote_anchor(
    typed: Mapping[str, object], context: dict[str, object], manager: HierarchyManager,
) -> dict[str, object]:
    try:
        device_id = require_json_string(typed.get("device_id"))
        sub_chain_name = require_json_string(typed.get("sub_chain"))
        domain_type = require_json_string(typed.get("domain_type"))
        block_index = require_json_int(typed.get("block_index"))
        proof_hash = require_json_string(typed.get("proof_hash"))
        merkle_root = require_json_string(typed.get("merkle_root"))
        metadata_raw = require_json_object(typed.get("metadata"))
        block_raw = require_json_object(typed.get("block"))
        if typed.get("zk_proof_hex") is not None:
            raise ValueError("Zero-knowledge proofs are not supported")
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
        block = _anchored_block_header(block_data, trusted_keys)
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
    with main_chain.lock:
        return _record_remote_anchor(
            main_chain, sub_chain_name, domain_type, device_id, public_key, block,
            metadata_raw,
        )


def _record_remote_anchor(
    main_chain: MainChain,
    sub_chain_name: str,
    domain_type: str,
    device_id: str,
    public_key: bytes,
    block: Block,
    metadata_raw: Mapping[str, object],
) -> dict[str, object]:
    block_index = block.index
    proof_hash = block.hash
    if sub_chain_name in main_chain.registered_sub_chains:
        registration = main_chain.sub_chain_registration(sub_chain_name)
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
        anchor_metadata: dict[str, object] = {
            "domain_type": domain_type,
            "sub_chain_name": sub_chain_name,
            "device_id": device_id,
            "connected_at": time.time(),
            "capabilities": ["proof_submission"],
        }
        try:
            anchor_metadata["public_key"] = _public_key_hex(public_key)
        except (TypeError, ValueError):
            pass
        registered = main_chain.register_sub_chain(sub_chain_name, anchor_metadata)
        if not registered:
            registration_getter = getattr(main_chain, "sub_chain_registration", None)
            if callable(registration_getter):
                registration_after: object = registration_getter(sub_chain_name)
            else:
                registrations = getattr(main_chain, "sub_chain_metadata", {})
                registration_after = (
                    registrations.get(sub_chain_name) if isinstance(registrations, dict) else None
                )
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

    try:
        accepted = main_chain.add_proof(
            sub_chain_name=sub_chain_name,
            proof_hash=block.hash,
            metadata=sanitized_metadata,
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
def fetch_latest_remote_anchor(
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
