"""
Compatibility wrappers for Sub-Chain domain operations.
"""

from __future__ import annotations

from collections.abc import Mapping

from hierachain.hierarchical.sub_chain.base import SubChain


def start_operation(
    sub_chain: SubChain,
    entity_id: str,
    operation_type: str,
    details: Mapping[str, object] | None = None,
    transaction_id: str | None = None,
) -> bool:
    return SubChain.start_operation(sub_chain, entity_id, operation_type, details, transaction_id)


def complete_operation(
    sub_chain: SubChain,
    entity_id: str,
    operation_type: str,
    result: Mapping[str, object] | None = None,
    transaction_id: str | None = None,
) -> bool:
    return SubChain.complete_operation(sub_chain, entity_id, operation_type, result, transaction_id)


def start_domain_operation(
    sub_chain: SubChain,
    entity_id: str,
    operation_type: str,
    details: Mapping[str, object] | None = None,
    transaction_id: str | None = None,
) -> bool:
    return SubChain.start_domain_operation(sub_chain, entity_id, operation_type, details, transaction_id)


def complete_domain_operation(
    sub_chain: SubChain,
    entity_id: str,
    operation_type: str,
    result: Mapping[str, object] | None = None,
    transaction_id: str | None = None,
) -> bool:
    return SubChain.complete_domain_operation(sub_chain, entity_id, operation_type, result, transaction_id)


def _status_update_details(
    sub_chain: SubChain,
    old_status: str,
    new_status: str,
    reason: str | None,
    details: Mapping[str, object] | None,
) -> dict[str, object]:
    return SubChain._status_update_details(
        sub_chain, old_status, new_status, reason, details
    )


def update_entity_status(
    sub_chain: SubChain,
    entity_id: str,
    status: str,
    details: Mapping[str, object] | None = None,
    reason: str | None = None,
) -> bool:
    return SubChain.update_entity_status(sub_chain, entity_id, status, details, reason)
