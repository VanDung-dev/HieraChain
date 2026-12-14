"""
SubChain class — domain-specific blockchain for HieraChain.
"""

import time
from collections.abc import Mapping
from typing import TYPE_CHECKING

from hierachain.core.utils import create_event

if TYPE_CHECKING:
    from hierachain.hierarchical.sub_chain.base import SubChain


def start_operation(sub_chain: "SubChain",
    entity_id: str,
    operation_type: str,
    details: Mapping[str, object] | None = None,
    transaction_id: str | None = None,
) -> bool:
    event = create_event(
        entity_id=entity_id,
        event_type="operation_start",
        details={
            "operation_type": operation_type,
            "domain_type": sub_chain.domain_type,
            "started_by": sub_chain.name,
            "operation_details": details or {},
            "started_at": time.time()
        }
    )
    if transaction_id is not None:
        event["transaction_id"] = transaction_id
        event["transaction_step"] = "start"

    sub_chain.add_event(event)
    return True

def complete_operation(sub_chain: "SubChain",
    entity_id: str,
    operation_type: str,
    result: Mapping[str, object] | None = None,
    transaction_id: str | None = None,
) -> bool:
    event = create_event(
        entity_id=entity_id,
        event_type="operation_complete",
        details={
            "operation_type": operation_type,
            "domain_type": sub_chain.domain_type,
            "completed_by": sub_chain.name,
            "result": result or {},
            "completed_at": time.time()
        }
    )
    if transaction_id is not None:
        event["transaction_id"] = transaction_id
        event["transaction_step"] = "complete"

    sub_chain.add_event(event)
    sub_chain.completed_operations += 1
    return True

def start_domain_operation(sub_chain: "SubChain",
    entity_id: str,
    operation_type: str,
    details: Mapping[str, object] | None = None,
    transaction_id: str | None = None,
) -> bool:
    return sub_chain.start_operation(
        entity_id, operation_type, details, transaction_id=transaction_id
    )

def complete_domain_operation(sub_chain: "SubChain",
    entity_id: str,
    operation_type: str,
    result: Mapping[str, object] | None = None,
    transaction_id: str | None = None,
) -> bool:
    return sub_chain.complete_operation(
        entity_id, operation_type, result, transaction_id=transaction_id
    )

def _status_update_details(sub_chain: "SubChain",
    old_status: str,
    new_status: str,
    reason: str | None,
    details: Mapping[str, object] | None,
) -> dict[str, object]:
    return {
        "old_status": old_status,
        "new_status": new_status,
        "reason": reason,
        "status_changed_at": time.time(),
        "domain_type": sub_chain.domain_type,
        "updated_by": sub_chain.name,
        "status_details": details or {},
    }

def update_entity_status(sub_chain: "SubChain",
    entity_id: str,
    status: str,
    details: Mapping[str, object] | None = None,
    reason: str | None = None,
) -> bool:
    event = create_event(
        entity_id=entity_id,
        event_type="status_update",
        details=sub_chain._status_update_details(
            "unknown", status, reason, details
        ),
    )

    sub_chain.add_event(event)
    return True
