"""API Ledger — entity tracing endpoint.

Trace an entity's events across the main chain and all sub-chains.
"""

from fastapi import APIRouter, Depends

from hierachain.api.ledger.access import authenticated_user_id, enforce_chain_access
from hierachain.api.ledger.chains import validate_chain_exists
from hierachain.api.ledger.depds import get_entity_tracer, get_hierarchy_manager
from hierachain.api.ledger.schemas import EntityTraceResponse
from hierachain.api.storage.endpoint_helpers import (
    is_ipfs_enabled,
    resolve_multiple_events,
)
from hierachain.config.serialization import require_json_string
from hierachain.domains.utils.entity_tracer import EntityTracer
from hierachain.hierarchical.hierarchy_manager import HierarchyManager
from hierachain.security.sanitization import sanitize_string
from hierachain.security.verify.api_key_verifier import require_chain_access

router = APIRouter(tags=["HieraChain"])


def _extract_events_for_specific_chain(
    tracer: EntityTracer,
    safe_entity_id: str,
    chain_name: str
) -> list[dict[str, object]]:
    trace_result = tracer.trace_entity_in_chain(safe_entity_id, chain_name)
    return [{**event, "chain": chain_name} for event in trace_result.get("events", [])]


def _extract_events_across_all_chains(
    tracer: EntityTracer,
    safe_entity_id: str
) -> list[dict[str, object]]:
    trace_result = tracer.trace_entity_across_chains(safe_entity_id)
    events = []
    for chain_events in trace_result.values():
        events.extend(chain_events)
    return events


@router.get(
    "/entities/{entity_id}/trace",
    response_model=EntityTraceResponse,
    dependencies=[Depends(require_chain_access)]
)
async def trace_entity(
    entity_id: str,
    chain_name: str | None = None,
    resolve_cid: bool = False,
    manager: HierarchyManager = Depends(get_hierarchy_manager),
    tracer: EntityTracer = Depends(get_entity_tracer),
    auth_context: dict[str, object] = Depends(require_chain_access),
) -> EntityTraceResponse:
    safe_entity_id = sanitize_string(entity_id)

    if chain_name:
        enforce_chain_access(manager, chain_name, auth_context)
        validate_chain_exists(manager, chain_name)
        events: list[dict[str, object]] = _extract_events_for_specific_chain(tracer, safe_entity_id, chain_name)
    else:
        events = []
        for name in manager.get_all_sub_chains():
            if manager.can_access_chain(name, authenticated_user_id(auth_context), "read"):
                events.extend(_extract_events_for_specific_chain(tracer, safe_entity_id, name))

    if resolve_cid and is_ipfs_enabled():
        events = await resolve_multiple_events(events, resolve=True)

    chain_names = list(dict.fromkeys(require_json_string(event["chain"]) for event in events))

    return EntityTraceResponse(
        entity_id=safe_entity_id,
        chains=chain_names,
        events=events
    )
