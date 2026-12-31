from __future__ import annotations

import hmac
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, HTTPException, Request, status
from starlette.concurrency import run_in_threadpool

from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.config.secure_logging import SecureLogger
from hierachain.config.settings import get_settings
from hierachain.consensus.pof_config import validators_from_env
from hierachain.consensus.pof_votes import VoteCertificate
from hierachain.core.block import Block

api_logger = SecureLogger("hierachain.api.internal_pof")

if TYPE_CHECKING:
    from hierachain.hierarchical.hierarchy_manager.base import HierarchyManager
    from hierachain.hierarchical.main_chain.federation import FederationRounds

router = APIRouter(prefix="/internal/pof", tags=["internal"])
POF_PATHS = frozenset({
    "/internal/pof/status", "/internal/pof/endorse", "/internal/pof/vote", "/internal/pof/append",
})

_Body = Mapping[str, object]
_Handler = Callable[["FederationRounds", _Body], dict[str, object]]


def _accepted_tokens(own_id: str | None) -> list[str]:
    try:
        validators: Mapping[str, Mapping[str, str]] = validators_from_env()
    except ValueError:
        validators = {}
    tokens: list[str] = [get_settings().POF_TRANSPORT_TOKEN]
    if own_id is None:
        tokens += [entry.get("transport_token", "") for entry in validators.values()]
    else:
        tokens.append(validators.get(own_id, {}).get("transport_token", ""))
    return [token for token in tokens if token]


def _require_token(request: Request, own_id: str | None = None) -> None:
    accepted = _accepted_tokens(own_id)
    if not accepted:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="PoF transport is not configured",
        )
    provided = request.headers.get("X-PoF-Token", "").encode()
    if not any(hmac.compare_digest(provided, token.encode()) for token in accepted):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid PoF transport token")


def _invalid(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=detail)


def _refused(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


def _block(body: _Body) -> Block:
    raw = body.get("block")
    if not isinstance(raw, dict):
        raise _invalid("A block is required")
    try:
        return Block.from_verified_dict(raw)
    except (KeyError, TypeError, ValueError) as exc:
        raise _invalid("Invalid block") from exc


def _number(body: _Body, field: str) -> int:
    value = body.get(field)
    if type(value) is not int or value < 0:
        raise _invalid(f"{field} must be a non-negative integer")
    return value


def _certificate(body: _Body) -> VoteCertificate:
    certificate = VoteCertificate.from_dict(body.get("certificate"))
    if certificate is None:
        raise _invalid("A vote certificate is required")
    return certificate


def _audit(action: str, block: Block, success: bool) -> None:
    api_logger.audit(
        action=action, resource="block", success=success,
        leader_id=block.creator_id or "", block_index=block.index,
    )


async def _answer(request: Request, manager: HierarchyManager, handler: _Handler) -> dict[str, object]:
    _require_token(request)
    try:
        body = await request.json()
    except ValueError as exc:
        raise _invalid("Invalid request body") from exc
    if not isinstance(body, dict):
        raise _invalid("Invalid request body")
    chain = manager.main_chain
    if body.get("chain_name") != chain.name:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown federation chain")
    rounds = manager.federation_rounds
    if rounds is None:
        raise _refused("Chain does not use ProofOfFederation")
    own_id = rounds.own_id()
    if own_id is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="This node has no configured PoF leader identity",
        )
    _require_token(request, own_id)
    return await run_in_threadpool(handler, rounds, body)


def _status(rounds: FederationRounds, body: _Body) -> dict[str, object]:
    return rounds.status(_number(body, "height"))


def _endorse(rounds: FederationRounds, body: _Body) -> dict[str, object]:
    block = _block(body)
    details = rounds.endorse(block, _number(body, "view"), body.get("genesis"))
    _audit("pof_endorse", block, details is not None)
    if details is None:
        raise _refused("PoF endorsement refused")
    return details


def _vote(rounds: FederationRounds, body: _Body) -> dict[str, object]:
    block = _block(body)
    phase = body.get("phase")
    if phase == "prepare":
        signature: str | None = rounds.prepare(
            block, _number(body, "view"), body.get("leader_signature"),
            VoteCertificate.from_dict(body.get("justification")), body.get("genesis"),
        )
    elif phase == "commit":
        signature = rounds.commit(block, _certificate(body), body.get("genesis"))
    else:
        raise _invalid("phase must be prepare or commit")
    _audit(f"pof_{phase}", block, signature is not None)
    if signature is None:
        raise _refused("PoF vote refused")
    return {"signature": signature}


def _append(rounds: FederationRounds, body: _Body) -> dict[str, object]:
    block = _block(body)
    appended = rounds.append(block, _certificate(body), body.get("genesis"))
    _audit("pof_append", block, appended)
    if not appended:
        raise _refused("PoF block refused")
    return {"tip_index": rounds.tip_index()}


@router.post("/status", response_model=None)
async def read_pof_status(
    request: Request, manager: HierarchyManager = Depends(get_hierarchy_manager),
) -> dict[str, object]:
    return await _answer(request, manager, _status)


@router.post("/endorse", response_model=None)
async def endorse_pof(
    request: Request, manager: HierarchyManager = Depends(get_hierarchy_manager),
) -> dict[str, object]:
    return await _answer(request, manager, _endorse)


@router.post("/vote", response_model=None)
async def vote_pof(
    request: Request, manager: HierarchyManager = Depends(get_hierarchy_manager),
) -> dict[str, object]:
    return await _answer(request, manager, _vote)


@router.post("/append", response_model=None)
async def append_pof_block(
    request: Request, manager: HierarchyManager = Depends(get_hierarchy_manager),
) -> dict[str, object]:
    return await _answer(request, manager, _append)
