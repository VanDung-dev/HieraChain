"""API Ledger — event submission endpoint.

Add business events to a sub-chain with optional off-chain
(IPFS) storage for large payloads.
"""

import re
import time
from typing import Annotated, cast

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from starlette.concurrency import run_in_threadpool

from hierachain.api.ledger.access import authenticated_user_id, require_chain_read, require_chain_write
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.api.ledger.request_signature import verify_signed_payload
from hierachain.api.ledger.schemas import (
    ChannelEventStatusResponse,
    EventRequest,
    EventResponse,
    EventStatusResponse,
    PayloadUploadRequest,
    PayloadUploadResponse,
)
from hierachain.api.storage.endpoint_helpers import get_ipfs_client, is_ipfs_enabled, process_event_details
from hierachain.api.storage.ipfs_client import IPFSError
from hierachain.api.storage.utils import CIDFields
from hierachain.api.websocket.manager import ws_manager
from hierachain.config.secure_logging import SecureLogger
from hierachain.config.settings import get_settings
from hierachain.consensus.ordering.types import OrderingBackpressureError, OrderingStatus, OrderingUnavailableError
from hierachain.core.event_contract import EventConflictError, new_event_id, validate_event_id
from hierachain.hierarchical.channel.types import ChannelEventResult
from hierachain.hierarchical.hierarchy_manager import HierarchyManager
from hierachain.security.verify.api_key_verifier import require_chain_access, require_event_access
from hierachain.security.verify.signature_verifier import normalize_ledger_event_fields

router = APIRouter(tags=["HieraChain"])
api_logger = SecureLogger("hierachain.api.ledger")

def _verify_request_signature(event_request: EventRequest) -> None:
    verify_signed_payload(event_request.model_dump(exclude_none=True))


def _auth_disabled() -> bool:
    return not get_settings().AUTH_ENABLED


def _resolve_submitter(auth_context: dict[str, object], fallback: str | None = None) -> str:
    user_id = auth_context.get("user_id")
    if isinstance(user_id, str) and user_id.strip():
        return user_id
    if _auth_disabled():
        if isinstance(fallback, str) and fallback.strip():
            return fallback
        return "anonymous"
    raise HTTPException(status_code=403, detail="Authenticated user is not registered")


def _build_event_data(
    event_request: EventRequest,
    inline_details: dict[str, object] | None,
    cid_info: CIDFields | None,
    submitted_by: str | None = None,
) -> dict[str, object]:
    fields = normalize_ledger_event_fields({
        "entity_id": event_request.entity_id,
        "event_type": event_request.event_type,
        "details": inline_details,
    })

    event: dict[str, object] = {
        "entity_id": fields["entity_id"],
        "event": fields["event_type"],
        "event_type": fields["event_type"],
        "timestamp": (
            event_request.timestamp
            if event_request.timestamp is not None else time.time()
        ),
        "submitted_by": submitted_by or event_request.sender,
        "sender": event_request.sender,
        "signature": event_request.signature,
    }
    if event_request.event_id is not None:
        event["event_id"] = event_request.event_id

    if event_request.signature:
        event["signature_content"] = event_request.model_dump(
            exclude_none=True, exclude={"sender", "signature"}
        )

    if cid_info:
        event["details_cid"] = cid_info["cid"]
        event["details_nonce"] = cid_info["nonce"]
        if cid_info.get("metadata") is not None:
            event["details_metadata"] = cid_info["metadata"]
    elif event_request.details is not None or not event_request.signature:
        event["details"] = fields["details"] or {}

    return event


def _log_event_success(
    chain_name: str,
    safe_entity_id: str,
    cid_info: CIDFields | None
) -> None:
    if cid_info:
        api_logger.info(
            "Event using off-chain storage",
            chain_name=chain_name,
            cid=cid_info["cid"],
            entity_id=safe_entity_id
        )

    api_logger.audit(
        action="add_event",
        resource="sub_chain",
        success=True,
        chain_name=chain_name,
        entity_id=safe_entity_id,
        storage_type="offchain" if cid_info else "onchain"
    )


@router.post(
    "/chains/{chain_name}/events",
    response_model=EventResponse,
    dependencies=[Depends(require_chain_write)]
)
async def add_event(
    chain_name: str,
    event_request: EventRequest,
    background_tasks: BackgroundTasks,
    auth_context: dict[str, object] = Depends(require_event_access),
    manager: HierarchyManager = Depends(get_hierarchy_manager)
) -> EventResponse:
    if not re.match(r"^[a-zA-Z0-9_-]+$", chain_name):
        raise HTTPException(
            status_code=400,
            detail="Invalid sub-chain name format. Only alphanumeric, dashes, and underscores are allowed."
        )

    sub_chain = manager.get_sub_chain(chain_name)
    if not sub_chain:
        raise HTTPException(
            status_code=404, detail=f"Sub-chain '{chain_name}' not found"
        )

    _verify_request_signature(event_request)
    submitted_by = _resolve_submitter(auth_context, event_request.sender)

    inline_details, cid_info = process_event_details(
        event_request,
        background_tasks=background_tasks
    )

    event = _build_event_data(event_request, inline_details, cid_info, submitted_by)

    try:
        result = await run_in_threadpool(sub_chain.add_event_result, event)
    except OrderingBackpressureError as exc:
        raise HTTPException(status_code=503, detail={
            "message": str(exc), "event_id": exc.event_id, "journaled": exc.journaled,
        }) from exc
    except OrderingUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except EventConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    _log_event_success(chain_name, cast(str, event["entity_id"]), cid_info)
    event_id = result.event_id
    if result.newly_journaled:
        await ws_manager.broadcast_event(chain_name, {**event, "event_id": event_id})

    return EventResponse(
        success=True,
        message=f"Event queued for chain '{chain_name}'" + (
            " (off-chain storage)" if cid_info else ""
        ),
        event_id=event_id
    )


@router.post(
    "/chains/{chain_name}/payloads",
    response_model=PayloadUploadResponse,
    status_code=201,
    dependencies=[Depends(require_chain_write)],
)
def upload_payload(
    chain_name: str, payload: PayloadUploadRequest, manager: HierarchyManager = Depends(get_hierarchy_manager),
) -> PayloadUploadResponse:
    if manager.get_sub_chain(chain_name) is None:
        raise HTTPException(status_code=404, detail=f"Sub-chain '{chain_name}' not found")
    if not is_ipfs_enabled():
        raise HTTPException(status_code=503, detail="IPFS storage is not enabled")
    try:
        cid, nonce = get_ipfs_client().upload_json(payload.details, payload.metadata)
    except IPFSError as exc:
        api_logger.error("Could not store payload in IPFS", chain_name=chain_name, error=str(exc))
        raise HTTPException(status_code=503, detail="IPFS storage is unavailable") from exc
    api_logger.audit(
        action="upload_payload", resource="sub_chain", success=True, chain_name=chain_name, cid=cid,
    )
    return PayloadUploadResponse(
        details_cid=cid, details_nonce=nonce, details_metadata=payload.metadata or None,
    )


@router.get(
    "/chains/{chain_name}/events/status",
    response_model=EventStatusResponse,
    dependencies=[Depends(require_chain_read)],
)
def get_chain_event_status(
    chain_name: str,
    event_id: Annotated[str, Query(min_length=1)],
    manager: HierarchyManager = Depends(get_hierarchy_manager),
) -> EventStatusResponse:
    try:
        validate_event_id(event_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    chain = manager.get_sub_chain(chain_name)
    if chain is None:
        raise HTTPException(status_code=404, detail=f"Sub-chain '{chain_name}' not found")

    ordering_service = chain.ordering_service
    result = ordering_service.get_event_status(event_id, require_durable_rejection=True)
    if result is None:
        if ordering_service.status not in (OrderingStatus.ACTIVE, OrderingStatus.LOCKDOWN):
            raise HTTPException(status_code=503, detail="Event status is temporarily unavailable")
        raise HTTPException(status_code=404, detail="Event not found")

    return EventStatusResponse(chain_name=chain_name, event_id=event_id, status=result["status"])


@router.post(
    "/channels/{channel_id}/organizations/{org_id}/events",
    response_model=EventResponse,
)
async def add_channel_event(
    channel_id: str,
    org_id: str,
    event_request: EventRequest,
    background_tasks: BackgroundTasks,
    auth_context: dict[str, object] = Depends(require_event_access),
    manager: HierarchyManager = Depends(get_hierarchy_manager),
) -> EventResponse:
    channel = await run_in_threadpool(manager.get_channel, channel_id)
    if channel is None:
        raise HTTPException(status_code=404, detail=f"Channel '{channel_id}' not found")

    user_id: object = auth_context.get("user_id")
    if not (isinstance(user_id, str) and user_id.strip()):
        if _auth_disabled():
            fallback = event_request.sender
            user_id = fallback if isinstance(fallback, str) and fallback.strip() else "anonymous"
        else:
            raise HTTPException(status_code=403, detail="Authenticated user is not registered")

    _verify_request_signature(event_request)

    inline_details, cid_info = process_event_details(
        event_request,
        background_tasks=background_tasks,
    )
    event = _build_event_data(event_request, inline_details, cid_info, user_id)
    event_id = event_request.event_id if event_request.event_id is not None else new_event_id()
    event["event_id"] = event_id

    try:
        result = await run_in_threadpool(
            channel.submit_event_result, event, org_id, submitter_user_id=user_id,
        )
    except EventConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        api_logger.error("Channel event persistence failed", channel_id=channel_id)
        raise HTTPException(status_code=503, detail="Channel event could not be persisted") from exc
    if result is ChannelEventResult.DENIED:
        raise HTTPException(
            status_code=403,
            detail="User is not authorized to submit events to this channel",
        )

    api_logger.audit(
        action="add_event",
        resource="channel",
        success=True,
        channel_id=channel_id,
        org_id=org_id,
        entity_id=event["entity_id"],
    )
    if result is ChannelEventResult.ACCEPTED:
        await ws_manager.broadcast_channel_event(channel_id, event)
    return EventResponse(
        success=True,
        message=f"Event queued for channel '{channel_id}'",
        event_id=event_id,
    )


@router.get("/channels/{channel_id}/events/status", response_model=ChannelEventStatusResponse)
def get_channel_event_status(
    channel_id: str,
    event_id: Annotated[str, Query(min_length=1)],
    auth_context: dict[str, object] = Depends(require_chain_access),
    manager: HierarchyManager = Depends(get_hierarchy_manager),
) -> ChannelEventStatusResponse:
    channel = manager.get_channel(channel_id)
    if channel is None:
        raise HTTPException(status_code=404, detail=f"Channel '{channel_id}' not found")
    try:
        validate_event_id(event_id)
        status = channel.get_event_status(event_id, authenticated_user_id(auth_context))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="Event status is temporarily unavailable") from exc
    if status is None:
        raise HTTPException(status_code=404, detail="Event not found")
    return ChannelEventStatusResponse(channel_id=channel_id, event_id=event_id, status=status)
