"""API Ledger — one operation recorded atomically on two sub-chains."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from hierachain.api.ledger.access import enforce_chain_access
from hierachain.api.ledger.chains import validate_chain_exists
from hierachain.api.ledger.operations.entity import Manager, Submitter, request_provenance
from hierachain.api.ledger.operations.schemas import CrossChainOperationRequest, CrossChainOperationResponse
from hierachain.config.secure_logging import SecureLogger
from hierachain.hierarchical.transaction_manager import TransactionConflict
from hierachain.hierarchical.types import CrossChainTransaction
from hierachain.security.sanitization import sanitize_dict, sanitize_string
from hierachain.security.verify.api_key_verifier import require_chain_access, require_event_access

router = APIRouter(prefix="/cross-chain-operations", tags=["HieraChain"])
api_logger = SecureLogger("hierachain.api.ledger.cross_chain")


def _response(record: CrossChainTransaction) -> CrossChainOperationResponse:
    return CrossChainOperationResponse(
        operation_id=record.transaction_id,
        source_chain=record.source_chain,
        destination_chain=record.destination_chain,
        entity_id=str(record.payload.get("entity_id")),
        operation_type=str(record.payload.get("operation_type")),
        state=record.state.value,
        error_message=record.error_message,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


@router.post("", status_code=202)
def start_cross_chain_operation(
    request: CrossChainOperationRequest, user_id: Submitter,
    context: Annotated[dict[str, object], Depends(require_event_access)], manager: Manager,
) -> CrossChainOperationResponse:
    if request.source_chain == request.destination_chain:
        raise HTTPException(422, "Source and destination must be different sub-chains")
    for chain_name in (request.source_chain, request.destination_chain):
        enforce_chain_access(manager, chain_name, context, "write")
        validate_chain_exists(manager, chain_name)
    provenance = request_provenance(request, user_id)
    payload: dict[str, object] = {
        "entity_id": sanitize_string(request.entity_id),
        "operation_type": sanitize_string(request.operation_type),
        "details": {**sanitize_dict(dict(request.details)), **provenance},
    }
    try:
        operation_id = manager.initiate_cross_chain_transaction(
            request.source_chain, request.destination_chain, payload,
            str(request.operation_id) if request.operation_id is not None else None,
        )
    except TransactionConflict as exc:
        raise HTTPException(409, "The operation id is already used for a different request") from exc
    record = manager.transaction_manager.get_transaction(operation_id)
    if record is None:
        raise HTTPException(503, "The cross-chain operation could not be recorded")
    api_logger.audit(
        action="cross_chain_operation", resource="sub_chain", success=record.state.value in ("committed", "in_doubt"),
        actor=user_id, operation_id=operation_id, state=record.state.value,
        source_chain=request.source_chain, destination_chain=request.destination_chain,
    )
    return _response(record)


@router.get("/{operation_id}")
def get_cross_chain_operation(
    operation_id: str, context: Annotated[dict[str, object], Depends(require_chain_access)], manager: Manager,
) -> CrossChainOperationResponse:
    record = manager.transaction_manager.get_transaction(operation_id)
    if record is None:
        raise HTTPException(404, "Cross-chain operation not found")
    for chain_name in (record.source_chain, record.destination_chain):
        enforce_chain_access(manager, chain_name, context)
    return _response(record)
