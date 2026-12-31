from typing import Literal, TypedDict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from hierachain.api.ledger.access import authenticated_user_id
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.config.secure_logging import SecureLogger
from hierachain.config.settings import get_settings
from hierachain.hierarchical.hierarchy_manager import HierarchyManager
from hierachain.security.verify.api_key_verifier import (
    ResourcePermissionChecker,
    require_chain_access,
)

router = APIRouter(tags=["HieraChain"])
api_logger = SecureLogger("hierachain.api.ledger")


ChainPermission = Literal["read", "write", "proofs"]


class ChainAccessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    permissions: list[ChainPermission] = Field(min_length=1)


class ChainOrganizations(TypedDict):
    chain_name: str
    managed: bool
    organizations: dict[str, list[str]]


class ChainOrganizationUpdate(TypedDict):
    success: bool
    chain_name: str
    org_id: str


class ChainOrganizationAssignment(ChainOrganizationUpdate):
    permissions: list[ChainPermission]


def _auth_disabled() -> bool:
    return not get_settings().AUTH_ENABLED


def require_chain_management(
    context: dict[str, object] = Depends(require_chain_access),
) -> dict[str, object]:
    if authenticated_user_id(context) is None or not ResourcePermissionChecker.has_permission(
        context, "chains:manage"
    ):
        raise HTTPException(
            status_code=403, detail="Chain assignments require chains:manage permission"
        )
    return context


def require_chain_creation(context: dict[str, object] = Depends(require_chain_access)) -> dict[str, object]:
    return context if _auth_disabled() and not context else require_chain_management(context)


@router.get("/chains/{chain_name}/organizations", dependencies=[Depends(require_chain_management)], response_model=None)
def get_chain_organizations(
    chain_name: str, manager: HierarchyManager = Depends(get_hierarchy_manager),
) -> ChainOrganizations:
    if manager.get_sub_chain(chain_name) is None:
        raise HTTPException(status_code=404, detail="Sub-chain not found")
    grants = manager.get_chain_access(chain_name)
    return {"chain_name": chain_name, "managed": grants is not None, "organizations": grants or {}}


@router.put(
    "/chains/{chain_name}/organizations/{org_id}", dependencies=[Depends(require_chain_management)], response_model=None
)
def assign_chain_organization(
    chain_name: str, org_id: str, request: ChainAccessRequest,
    auth_context: dict[str, object] = Depends(require_chain_management),
    manager: HierarchyManager = Depends(get_hierarchy_manager),
) -> ChainOrganizationAssignment:
    if not manager.assign_organization_to_chain(org_id, chain_name, permissions=list(request.permissions)):
        raise HTTPException(status_code=404, detail="Organization or sub-chain not found")
    api_logger.audit(
        action="assign_chain_organization", resource="chain_access", success=True,
        actor=authenticated_user_id(auth_context), chain_name=chain_name, org_id=org_id,
        permissions=list(request.permissions),
    )
    return {"success": True, "chain_name": chain_name, "org_id": org_id, "permissions": request.permissions}


@router.delete(
    "/chains/{chain_name}/organizations/{org_id}", dependencies=[Depends(require_chain_management)], response_model=None
)
def revoke_chain_organization(
    chain_name: str, org_id: str,
    auth_context: dict[str, object] = Depends(require_chain_management),
    manager: HierarchyManager = Depends(get_hierarchy_manager),
) -> ChainOrganizationUpdate:
    if not manager.revoke_organization_from_chain(org_id, chain_name):
        raise HTTPException(status_code=404, detail="Chain assignment not found")
    api_logger.audit(
        action="revoke_chain_organization", resource="chain_access", success=True,
        actor=authenticated_user_id(auth_context), chain_name=chain_name, org_id=org_id,
    )
    return {"success": True, "chain_name": chain_name, "org_id": org_id}
