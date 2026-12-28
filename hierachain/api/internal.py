"""Internal node-to-node endpoints (PoF endorsement and remote anchoring)."""

from __future__ import annotations

import hmac
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse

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
from hierachain.config.settings import get_settings
from hierachain.consensus.proof_of_federation import (
    ProofOfFederation,
    _strip_endorsements,
    _trailing_endorsements,
    validators_from_env,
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


def _pof_transport_entries() -> tuple[str, dict[str, str]]:
    global_token = get_settings().POF_TRANSPORT_TOKEN
    try:
        configured_validators = validators_from_env()
    except ValueError:
        configured_validators = {}
    peer_tokens = {
        leader_id: entry.get("transport_token", "")
        for leader_id, entry in configured_validators.items()
        if entry.get("transport_token", "")
    }
    return global_token, peer_tokens


def _accepted_pof_tokens(
    allowed_leaders: tuple[str, ...] = (),
) -> list[str]:
    global_token, peer_tokens = _pof_transport_entries()
    if not allowed_leaders:
        tokens = [global_token] if global_token else []
        tokens.extend(peer_tokens.values())
        return tokens
    allowed_tokens = [global_token] if global_token else []
    for leader_id in allowed_leaders:
        peer_token = peer_tokens.get(leader_id, "")
        if peer_token:
            allowed_tokens.append(peer_token)
    return allowed_tokens


def _require_pof_transport(
    request: Request,
    unavailable_detail: str,
    allowed_leaders: tuple[str, ...] = (),
) -> None:
    accepted_tokens = _accepted_pof_tokens(allowed_leaders)
    if not accepted_tokens:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=unavailable_detail,
        )
    provided_token = request.headers.get("X-PoF-Token", "")
    if not any(
        hmac.compare_digest(provided_token, accepted) for accepted in accepted_tokens
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid PoF transport token",
        )


def _endorsement_leader_id(block: Block) -> str | None:
    endorsements = _trailing_endorsements(block)
    if not endorsements:
        return None
    leader_id = endorsements[0].get("leader_id")
    return leader_id if isinstance(leader_id, str) and leader_id else None


async def _parse_pof_request(
    request: Request, invalid_detail: str
) -> tuple[dict[str, object], str, Block]:
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=invalid_detail,
        ) from exc
    if not isinstance(body, dict):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=invalid_detail,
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
    return body, chain_name, proposal


def _resolve_pof_chain(
    manager: HierarchyManager, chain_name: str, not_found_detail: str
) -> object:
    if chain_name == manager.main_chain.name:
        chain: object = manager.main_chain
    else:
        chain = manager.get_sub_chain(chain_name)
    if chain is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=not_found_detail,
        )
    return chain


def _require_pof_consensus(chain: object) -> ProofOfFederation:
    consensus = getattr(chain, "consensus", None)
    if not isinstance(consensus, ProofOfFederation):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Chain does not use ProofOfFederation",
        )
    return consensus


def _tip_info(chain: object) -> dict[str, object]:
    blocks = getattr(chain, "chain", None)
    if not isinstance(blocks, list) or not blocks:
        return {"tip_index": -1, "tip_hash": ""}
    tip = blocks[-1]
    if not isinstance(tip, Block):
        return {"tip_index": -1, "tip_hash": ""}
    return {"tip_index": tip.index, "tip_hash": tip.hash}


def _adopt_leader_genesis(
    chain: object, proposal: Block, previous_data: object
) -> Block | None:
    blocks = getattr(chain, "chain", None)
    if not isinstance(blocks, list) or len(blocks) != 1 or not isinstance(previous_data, dict):
        return None
    try:
        candidate = Block.from_dict(previous_data)
    except (KeyError, TypeError, ValueError):
        return None
    if (
        candidate.index != 0
        or candidate.previous_hash not in {"0", "0" * 64}
        or candidate.hash != proposal.previous_hash
        or not candidate.validate_structure()
    ):
        return None
    trusted_keys = getattr(chain, "trusted_public_keys", None)
    if not isinstance(trusted_keys, dict) or not candidate.creator_id:
        return None
    public_key = trusted_keys.get(candidate.creator_id)
    if public_key is None:
        return None
    if not get_block_verifier().verify_block(
        candidate, None, public_key=public_key
    ).is_valid:
        return None

    def _replace() -> Block:
        blocks[0] = candidate
        rebuild = getattr(chain, "_rebuild_event_indexes", None)
        if callable(rebuild):
            rebuild()
        return candidate

    lock = getattr(chain, "lock", None)
    if lock is not None:
        with lock:
            return _replace()
    return _replace()


@router.post("/pof/endorse", response_model=None)
async def endorse_pof(
    request: Request,
    manager: HierarchyManager = Depends(get_hierarchy_manager),
) -> dict[str, object]:
    _require_pof_transport(request, "PoF endorsement transport is not configured")
    body, chain_name, proposal = await _parse_pof_request(
        request, "Invalid endorsement request body"
    )
    chain = _resolve_pof_chain(manager, chain_name, "Unknown chain for PoF endorsement")
    consensus = _require_pof_consensus(chain)
    own_id = consensus.own_leader_id()
    if own_id is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="This node has no configured PoF leader identity",
        )
    requester_id = _endorsement_leader_id(proposal)
    allowed_leaders = (own_id,) if requester_id is None else (own_id, requester_id)
    _require_pof_transport(
        request, "PoF endorsement transport is not configured", allowed_leaders
    )
    previous_block = _previous_block(chain, proposal.index)
    if proposal.index > 0 and previous_block is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="PoF endorsement refused",
        )
    if (
        proposal.index > 0
        and previous_block is not None
        and previous_block.hash != proposal.previous_hash
    ):
        adopted = _adopt_leader_genesis(chain, proposal, body.get("previous_block"))
        if adopted is not None:
            previous_block = adopted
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


@router.post("/pof/append", response_model=None)
async def append_pof_block(
    request: Request,
    manager: HierarchyManager = Depends(get_hierarchy_manager),
) -> dict[str, object] | JSONResponse:
    _require_pof_transport(request, "PoF append transport is not configured")
    _body, chain_name, block = await _parse_pof_request(
        request, "Invalid append request body"
    )
    chain = _resolve_pof_chain(manager, chain_name, "Unknown chain for PoF append")
    consensus = _require_pof_consensus(chain)
    own_id = consensus.own_leader_id()
    requester_id = _endorsement_leader_id(block)
    allowed_leaders = tuple(
        leader_id for leader_id in (own_id, requester_id) if leader_id is not None
    )
    _require_pof_transport(
        request, "PoF append transport is not configured", allowed_leaders
    )
    if chain is not manager.main_chain:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": "PoF block append is supported for MainChain only", **_tip_info(chain)},
        )
    tip_info = _tip_info(chain)
    tip_index = tip_info["tip_index"]
    tip_hash = tip_info["tip_hash"]
    if isinstance(tip_index, int) and block.index == tip_index:
        if block.hash == tip_hash:
            return {"status": "exists", **tip_info}
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": "Conflicting block already exists at this height", **tip_info},
        )
    if (
        not isinstance(tip_index, int)
        or block.index != tip_index + 1
        or block.previous_hash != tip_hash
    ):
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": "Block does not extend the local tip", **tip_info},
        )
    is_valid_new_block = getattr(chain, "is_valid_new_block", None)
    if callable(is_valid_new_block) and not is_valid_new_block(block):
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": "PoF block validation failed", **_tip_info(chain)},
        )
    if getattr(chain, "proof_storage", None) is not None:
        if not chain.persist_main_chain_blocks(block):
            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                content={"detail": "PoF block persistence failed", **_tip_info(chain)},
            )
    add_block = getattr(chain, "add_block", None)
    if not callable(add_block) or not add_block(block):
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": "PoF block validation failed", **_tip_info(chain)},
        )
    api_logger.audit(
        action="pof_append", resource="block", success=True,
        chain_name=chain_name, leader_id=block.creator_id or "",
        block_index=block.index,
    )
    return {"status": "appended", **_tip_info(chain)}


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
                registration_after = registration_getter(sub_chain_name)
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
