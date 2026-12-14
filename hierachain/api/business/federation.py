from collections.abc import Callable
from typing import Annotated, TypeVar
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from hierachain.api.ledger.access import authenticated_user_id
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.hierarchical.federation import FederationConflict, FederationUnavailable
from hierachain.hierarchical.federation_records import (
    FederationStatus,
    GrantSpec,
    PublicationSpec,
    ReceiptSpec,
    Revocation,
    SignedFederationRecord,
    SignedUseDecision,
    UseRequest,
)
from hierachain.hierarchical.hierarchy_manager import HierarchyManager
from hierachain.security.secure_logging import SecureLogger
from hierachain.security.verify.api_key_verifier import ResourcePermissionChecker, _get_active_verifier

router = APIRouter(prefix="/federation", tags=["Federation"])
api_logger = SecureLogger("hierachain.api.business.federation")
Manager = Annotated[HierarchyManager, Depends(get_hierarchy_manager)]
Model = TypeVar("Model", SignedFederationRecord, FederationStatus, SignedUseDecision)
NO_STORE = {"Cache-Control": "no-store"}


async def _principal(request: Request, permission: str) -> str:
    verifier = _get_active_verifier(request)
    if verifier is None or not verifier.enabled:
        raise HTTPException(401, "Federation requires authentication", headers=NO_STORE)
    context: dict[str, object] = await verifier(request)
    user_id = authenticated_user_id(context)
    if user_id is None or not ResourcePermissionChecker.has_permission(context, permission):
        raise HTTPException(403, "Federation permission required", headers=NO_STORE)
    return user_id


async def _issuer(request: Request) -> str:
    return await _principal(request, "federation:manage")


async def _recipient(request: Request) -> str:
    return await _principal(request, "federation:access")


Issuer = Annotated[str, Depends(_issuer)]
Recipient = Annotated[str, Depends(_recipient)]


def _respond(response: Response, operation: Callable[[], Model]) -> Model:
    response.headers.update(NO_STORE)
    try:
        return operation()
    except KeyError as exc:
        raise HTTPException(404, "Federation record not found", headers=NO_STORE) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc), headers=NO_STORE) from exc
    except FederationConflict as exc:
        raise HTTPException(409, str(exc), headers=NO_STORE) from exc
    except FederationUnavailable as exc:
        raise HTTPException(503, "Issuer federation state is unavailable", headers=NO_STORE) from exc


def _audit_federation(action: str, user_id: str, success: bool = True) -> None:
    api_logger.audit(action=action, resource="federation", success=success, actor=user_id)


@router.post("/publications")
def publish(spec: PublicationSpec, response: Response, user_id: Issuer, manager: Manager) -> SignedFederationRecord:
    result = _respond(response, lambda: manager.federation.publish(spec, user_id))
    _audit_federation("publish", user_id)
    return result


@router.post("/grants")
def grant(spec: GrantSpec, response: Response, user_id: Issuer, manager: Manager) -> SignedFederationRecord:
    result = _respond(response, lambda: manager.federation.grant(spec, user_id))
    _audit_federation("grant", user_id)
    return result


@router.post("/revocations")
def revoke(spec: Revocation, response: Response, user_id: Issuer, manager: Manager) -> SignedFederationRecord:
    result = _respond(response, lambda: manager.federation.revoke(spec, user_id))
    _audit_federation("revoke", user_id)
    return result


@router.get("/issued-grants/{grant_id}")
def issued_grant(grant_id: UUID, response: Response, user_id: Issuer, manager: Manager) -> FederationStatus:
    return _respond(response, lambda: manager.federation.status(grant_id, user_id, as_issuer=True))


@router.get("/grants/{grant_id}")
def grant_status(grant_id: UUID, response: Response, user_id: Recipient, manager: Manager) -> FederationStatus:
    return _respond(response, lambda: manager.federation.status(grant_id, user_id))


@router.post("/grants/{grant_id}/authorize")
def authorize(
    grant_id: UUID, spec: UseRequest, response: Response, user_id: Recipient, manager: Manager,
) -> SignedUseDecision:
    result = _respond(response, lambda: manager.federation.authorize(grant_id, spec, user_id))
    _audit_federation("authorize", user_id)
    return result


@router.post("/grants/{grant_id}/receipts")
def acknowledge(
    grant_id: UUID, spec: ReceiptSpec, response: Response, user_id: Recipient, manager: Manager,
) -> SignedFederationRecord:
    result = _respond(response, lambda: manager.federation.acknowledge(grant_id, spec, user_id))
    _audit_federation("acknowledge_receipt", user_id)
    return result
