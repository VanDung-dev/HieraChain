"""API business — endorsed writes and reads of private channel data."""

from typing import Annotated

from fastapi import APIRouter, Path, Response

from hierachain.api.business.channel_access import Caller, channel_errors
from hierachain.api.business.schemas import (
    PrivateDataEndorsementRequest,
    PrivateDataResponse,
    PrivateDataWriteRequest,
)
from hierachain.config.secure_logging import SecureLogger

router = APIRouter(
    prefix="/channels/{channel_id}/organizations/{org_id}/private-collections/{collection}/data/{key}",
    tags=["HieraChain-business"],
)
api_logger = SecureLogger("hierachain.api.business.private_data")

_MISSING = "Private data not found"
DataKey = Annotated[str, Path(min_length=1, max_length=256)]


def _audit(action: str, caller: Caller, org_id: str, collection: str) -> None:
    api_logger.audit(
        action=action, resource="private_data", success=True, actor=caller.user_id,
        channel_id=caller.channel.channel_id, org_id=org_id, collection_name=collection,
    )


@router.put("")
def write_private_data(
    org_id: str, collection: str, key: DataKey, request: PrivateDataWriteRequest, caller: Caller, response: Response,
) -> PrivateDataResponse:
    with channel_errors(_MISSING):
        record = caller.channel.write_private_data(collection, key, request.value, org_id, caller.user_id)
    _audit("write", caller, org_id, collection)
    response.headers["Cache-Control"] = "no-store"
    return PrivateDataResponse.model_validate(record)


@router.post("/endorsements")
def endorse_private_data(
    org_id: str, collection: str, key: DataKey, request: PrivateDataEndorsementRequest, caller: Caller,
    response: Response,
) -> PrivateDataResponse:
    with channel_errors(_MISSING):
        record = caller.channel.endorse_private_data(collection, key, request.value_hash, org_id, caller.user_id)
    _audit("endorse", caller, org_id, collection)
    response.headers["Cache-Control"] = "no-store"
    return PrivateDataResponse.model_validate(record)


@router.get("")
def read_private_data(
    org_id: str, collection: str, key: DataKey, caller: Caller, response: Response,
) -> PrivateDataResponse:
    with channel_errors(_MISSING):
        record = caller.channel.read_private_data(collection, key, org_id, caller.user_id)
    _audit("read", caller, org_id, collection)
    response.headers["Cache-Control"] = "no-store"
    return PrivateDataResponse.model_validate(record)
