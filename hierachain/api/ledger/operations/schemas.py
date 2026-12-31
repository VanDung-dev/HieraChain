"""Requests and responses for entity operations on one chain or across two chains."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, JsonValue

from hierachain.api.ledger.schemas import check_event_details


def _checked_details(details: dict[str, JsonValue]) -> dict[str, JsonValue]:
    check_event_details(details)
    return details


Name = Annotated[str, Field(min_length=1, max_length=256)]
Details = Annotated[dict[str, JsonValue], AfterValidator(_checked_details)]


class SignedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sender: str | None = Field(None, description="Public key of the trusted device or node that signs the request")
    signature: str | None = Field(
        None, description="Signature of the submitted fields plus the path identifiers; required in production"
    )


class EntityRegistrationRequest(SignedRequest):
    entity_id: Name
    data: Details = Field(default_factory=dict, description="Initial entity data")


class StartOperationRequest(SignedRequest):
    action: Literal["start_operation"]
    operation_type: Name
    details: Details = Field(default_factory=dict)


class CompleteOperationRequest(SignedRequest):
    action: Literal["complete_operation"]
    operation_type: Name
    details: Details = Field(default_factory=dict, description="Result of the operation")


class ResourceAllocationRequest(SignedRequest):
    action: Literal["allocate_resource"]
    resource_type: Name
    resource_id: Name
    allocation_type: Literal["assigned", "reserved", "released", "transferred"] = "assigned"
    target_entity_id: Name | None = Field(None, description="Entity that receives a transferred resource")
    details: Details = Field(default_factory=dict)


class QualityCheckRequest(SignedRequest):
    action: Literal["quality_check"]
    check_type: Name
    check_result: Literal["passed", "failed", "pending"]
    details: Details = Field(default_factory=dict)


class StatusUpdateRequest(SignedRequest):
    action: Literal["update_status"]
    status: Name
    reason: str | None = Field(None, max_length=500)
    details: Details = Field(default_factory=dict)


class ApprovalRequest(SignedRequest):
    action: Literal["approve"]
    approval_type: Name
    approval_status: Literal["approved", "rejected", "pending"]
    details: Details = Field(default_factory=dict)


EntityActionRequest = Annotated[
    StartOperationRequest | CompleteOperationRequest | ResourceAllocationRequest
    | QualityCheckRequest | StatusUpdateRequest | ApprovalRequest,
    Field(discriminator="action"),
]


class EntityActionResponse(BaseModel):
    success: bool
    message: str
    entity_id: str


class EntityStateResponse(BaseModel):
    chain_name: str
    entity_id: str
    state: dict[str, JsonValue]


class CrossChainOperationRequest(SignedRequest):
    operation_id: UUID | None = Field(None, description="Client-chosen id; repeat it to retry without running twice")
    source_chain: Name
    destination_chain: Name
    entity_id: Name
    operation_type: Name
    details: Details = Field(default_factory=dict)


class CrossChainOperationResponse(BaseModel):
    operation_id: str
    source_chain: str
    destination_chain: str
    entity_id: str
    operation_type: str
    state: str = Field(..., description="committed, rolled_back, failed, or in_doubt while blocks are being confirmed")
    error_message: str | None
    created_at: float
    updated_at: float
