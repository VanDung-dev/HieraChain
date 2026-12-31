"""API Ledger — entity registration and domain operations with rule checks."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException

from hierachain.api.ledger.access import authenticated_user_id, require_chain_read, require_chain_write
from hierachain.api.ledger.chains import validate_chain_exists
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.api.ledger.operations.schemas import (
    ApprovalRequest,
    CompleteOperationRequest,
    EntityActionRequest,
    EntityActionResponse,
    EntityRegistrationRequest,
    EntityStateResponse,
    QualityCheckRequest,
    ResourceAllocationRequest,
    SignedRequest,
    StartOperationRequest,
)
from hierachain.api.ledger.request_signature import verify_signed_payload
from hierachain.config.secure_logging import SecureLogger
from hierachain.consensus.ordering.types import OrderingBackpressureError, OrderingUnavailableError
from hierachain.domains.chains.domain_chain import DomainChain
from hierachain.hierarchical.hierarchy_manager import HierarchyManager
from hierachain.security.sanitization import sanitize_dict, sanitize_string
from hierachain.security.verify.api_key_verifier import require_event_access

router = APIRouter(prefix="/chains/{chain_name}/entities", tags=["HieraChain"])
api_logger = SecureLogger("hierachain.api.ledger.operations")

Manager = Annotated[HierarchyManager, Depends(get_hierarchy_manager)]


def submitter_id(context: Annotated[dict[str, object], Depends(require_event_access)]) -> str:
    user_id = authenticated_user_id(context)
    if user_id is None:
        raise HTTPException(403, "Authenticated user is not registered")
    return user_id


Submitter = Annotated[str, Depends(submitter_id)]


def request_provenance(request: SignedRequest, user_id: str, **scope: str) -> dict[str, object]:
    payload: dict[str, object] = {**request.model_dump(mode="json", exclude_unset=True, exclude_none=True), **scope}
    verify_signed_payload(payload)
    provenance: dict[str, object] = {"submitted_by": user_id}
    if request.signature:
        provenance["signed_request"] = {
            "signed_by": payload.pop("sender"), "signature": payload.pop("signature"), "content": payload,
        }
    return provenance


@contextmanager
def submission_errors() -> Iterator[None]:
    try:
        yield
    except (OrderingBackpressureError, OrderingUnavailableError) as exc:
        raise HTTPException(503, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _domain_chain(manager: HierarchyManager, chain_name: str) -> DomainChain:
    chain = validate_chain_exists(manager, chain_name)
    if not isinstance(chain, DomainChain):
        raise HTTPException(409, f"Sub-chain '{chain_name}' does not support entity operations")
    if not chain.domain_projection_healthy:
        raise HTTPException(503, f"Entity state of sub-chain '{chain_name}' is unavailable")
    return chain


@router.post("", status_code=202, dependencies=[Depends(require_chain_write)])
def register_entity(
    chain_name: str, request: EntityRegistrationRequest, user_id: Submitter, manager: Manager,
) -> EntityActionResponse:
    chain = _domain_chain(manager, chain_name)
    provenance = request_provenance(request, user_id, chain_name=chain_name)
    entity_id = sanitize_string(request.entity_id)
    if chain.get_entity_info(entity_id) is not None:
        raise HTTPException(409, f"Entity '{entity_id}' is already registered")
    with submission_errors():
        if not chain.register_entity(entity_id, sanitize_dict(dict(request.data)), provenance):
            raise HTTPException(409, f"Entity '{entity_id}' could not be registered")
    api_logger.audit(
        action="register_entity", resource="sub_chain", success=True,
        actor=user_id, chain_name=chain_name, entity_id=entity_id,
    )
    return EntityActionResponse(
        success=True, message="Registration queued; the entity is visible once its block is committed",
        entity_id=entity_id,
    )


@router.get("/{entity_id}", dependencies=[Depends(require_chain_read)])
def get_entity(chain_name: str, entity_id: str, manager: Manager) -> EntityStateResponse:
    state = _domain_chain(manager, chain_name).get_entity_info(sanitize_string(entity_id))
    if state is None:
        raise HTTPException(404, f"Entity '{entity_id}' not found")
    return EntityStateResponse.model_validate({"chain_name": chain_name, "entity_id": entity_id, "state": state})


@router.post("/{entity_id}/actions", status_code=202, dependencies=[Depends(require_chain_write)])
def submit_entity_action(
    chain_name: str, entity_id: str, request: Annotated[EntityActionRequest, Body(discriminator="action")],
    user_id: Submitter, manager: Manager,
) -> EntityActionResponse:
    chain = _domain_chain(manager, chain_name)
    provenance = request_provenance(request, user_id, chain_name=chain_name, entity_id=entity_id)
    safe_entity_id = sanitize_string(entity_id)
    if chain.get_entity_info(safe_entity_id) is None:
        raise HTTPException(404, f"Entity '{entity_id}' not found")
    details = {**sanitize_dict(dict(request.details)), **provenance}
    with submission_errors():
        accepted = _action(chain, safe_entity_id, request, details, user_id)()
    if not accepted:
        raise HTTPException(409, f"'{request.action}' does not fit the current state or rules of the entity")
    api_logger.audit(
        action=request.action, resource="sub_chain", success=True,
        actor=user_id, chain_name=chain_name, entity_id=safe_entity_id,
    )
    return EntityActionResponse(success=True, message=f"'{request.action}' queued", entity_id=safe_entity_id)


def _action(
    chain: DomainChain, entity_id: str, request: EntityActionRequest, details: dict[str, object], user_id: str,
) -> Callable[[], bool]:
    if isinstance(request, StartOperationRequest):
        return lambda: chain.start_domain_operation(entity_id, sanitize_string(request.operation_type), details)
    if isinstance(request, CompleteOperationRequest):
        return lambda: chain.complete_domain_operation(entity_id, sanitize_string(request.operation_type), details)
    if isinstance(request, ResourceAllocationRequest):
        if request.target_entity_id is not None:
            details["target_entity_id"] = sanitize_string(request.target_entity_id)
        return lambda: chain.allocate_resource(
            entity_id, sanitize_string(request.resource_type), sanitize_string(request.resource_id),
            request.allocation_type, details,
        )
    if isinstance(request, QualityCheckRequest):
        return lambda: chain.perform_quality_check(
            entity_id, sanitize_string(request.check_type), request.check_result, user_id, details,
        )
    if isinstance(request, ApprovalRequest):
        return lambda: chain.process_approval(
            entity_id, sanitize_string(request.approval_type), request.approval_status, user_id, details,
        )
    reason = sanitize_string(request.reason) if request.reason is not None else None
    return lambda: chain.update_entity_status(entity_id, sanitize_string(request.status), details, reason)
