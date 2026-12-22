"""
Entity Tracer for HieraChain Ledger.

This module provides comprehensive entity tracing capabilities across
the HieraChain system, allowing tracking of entities
across multiple Sub-Chains while maintaining Ledger guidelines.
"""

import time
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Literal, NotRequired, TypedDict
from typing import Protocol

from hierachain.core.event_contract import event_timestamp
from hierachain.domains.utils.lifecycle import (
    ChainTraceDetails,
    CrossChainInteractions,
    LifecycleStage,
    StatusTransition,
    _analyze_cross_chain_interactions,
    _analyze_status_transitions,
    _identify_lifecycle_stages,
    event_details,
)


class _TraceChain(Protocol):
    def get_entity_history(self, entity_id: str) -> list[dict[str, object]]:
        ...


class _TraceHost(Protocol):
    """Thin structural host contract used by EntityTracer."""

    @property
    def sub_chains(self) -> Mapping[str, _TraceChain]:
        ...

    def get_sub_chain(self, name: str) -> _TraceChain | None:
        ...

    def trace_entity_across_chains(
        self, entity_id: str
    ) -> Mapping[str, list[dict[str, object]]]: ...


class _MissingTrace(TypedDict):
    entity_id: str
    found: Literal[False]
    chains: list[str]
    total_events: int
    first_seen: None
    last_seen: None


class _EntityTrace(TypedDict):
    entity_id: str
    found: Literal[True]
    chains: list[str]
    total_events: int
    first_seen: float | None
    last_seen: float | None
    chain_details: dict[str, ChainTraceDetails]
    traced_at: float


class _EntityLifecycle(_EntityTrace):
    lifecycle_stages: list[LifecycleStage]
    lifecycle_duration: float
    status_transitions: list[StatusTransition]
    cross_chain_interactions: CrossChainInteractions
    current_status: str | None
    active_chains: int


class _ActivitySummary(TypedDict):
    total_events: int
    active_chains: int
    lifecycle_duration: float
    last_activity: float | None


class _PerformanceSummary(TypedDict):
    entity_id: str
    found: bool
    performance_metrics: NotRequired[dict[str, float]]
    activity_summary: NotRequired[_ActivitySummary]


class _ChainTrace(TypedDict):
    entity_id: str
    chain: str
    found: bool
    events: list[dict[str, object]]
    total_events: NotRequired[int]
    error: NotRequired[str]


def _get_current_status(events: Sequence[Mapping[str, object]]) -> str | None:
    """Get the current status of an entity from its events."""
    # Find the most recent status update
    status_events = [e for e in events if e.get("event") == "status_update"]
    if status_events:
        latest_status_event = max(status_events, key=event_timestamp)
        status = event_details(latest_status_event).get("new_status")
        return status if isinstance(status, str) else None

    # If no status updates, check for registration
    registration_events = [e for e in events if e.get("event") == "entity_registration"]
    if registration_events:
        return "registered"

    return None


def _extract_relationships_from_event(
    event: Mapping[str, object],
    related_entities: dict[str, list[str]]
) -> None:
    """Extract entity relationships from a single event."""
    event_type = event.get("event")
    if not isinstance(event_type, str):
        return

    # Map event types to relationship categories and detail keys
    rel_map = {
        "resource_assigned": ("shared_resources", "resource_id"),
        "approval": ("approvers", "approver_id"),
        "quality_check": ("inspectors", "inspector_id"),
        "operation_start": ("processors", "processor_id"),
        "operation_complete": ("processors", "processor_id")
    }

    if event_type in rel_map:
        category, detail_key = rel_map[event_type]
        entity_id = event_details(event).get(detail_key)
        if isinstance(entity_id, str) and entity_id:
            related_entities[category].append(entity_id)


def _filter_and_deduplicate_relationships(
    related_entities: dict[str, list[str]],
    relationship_types: list[str] | None
) -> dict[str, list[str]]:
    """Deduplicate and optionally filter relationship types."""
    processed = {}

    # Deduplicate
    for rel_type, entities in related_entities.items():
        if not relationship_types or rel_type in relationship_types:
            processed[rel_type] = list(set(entities))

    return processed


def _handle_quality_counter(
    details: Mapping[str, object],
    counters: dict[str, int]
) -> None:
    """Handle quality check counters."""
    counters["quality_checks"] += 1
    if details.get("check_result") == "passed":
        counters["quality_passed"] += 1


def _handle_approval_counter(
    details: Mapping[str, object],
    counters: dict[str, int]
) -> None:
    """Handle approval counters."""
    counters["approvals"] += 1
    if details.get("approval_status") == "approved":
        counters["approvals_granted"] += 1


def _handle_compliance_counter(
    details: Mapping[str, object],
    counters: dict[str, int]
) -> None:
    """Handle compliance counters."""
    counters["compliance_checks"] += 1
    if details.get("compliance_status") == "non_compliant":
        counters["compliance_violations"] += 1


def _update_performance_counters(
    event: Mapping[str, object],
    counters: dict[str, int]
) -> None:
    """Update performance counters based on event type."""
    event_type = event.get("event")

    if event_type == "operation_start":
        counters["total_operations"] += 1
    elif event_type == "operation_complete":
        counters["completed_operations"] += 1
    elif event_type == "quality_check":
        _handle_quality_counter(event_details(event), counters)
    elif event_type == "approval":
        _handle_approval_counter(event_details(event), counters)
    elif event_type == "compliance_check":
        _handle_compliance_counter(event_details(event), counters)


def _calculate_performance_metrics(c: dict[str, int]) -> dict[str, float]:
    """Calculate rates and ratios from performance counters."""
    return {
        "total_operations": c["total_operations"],
        "completed_operations": c["completed_operations"],
        "completion_rate": c["completed_operations"] / max(c["total_operations"], 1),
        "quality_checks": c["quality_checks"],
        "quality_pass_rate": c["quality_passed"] / max(c["quality_checks"], 1),
        "approvals": c["approvals"],
        "approval_rate": c["approvals_granted"] / max(c["approvals"], 1),
        "compliance_checks": c["compliance_checks"],
        "compliance_violations": c["compliance_violations"],
        "compliance_rate": (
            (c["compliance_checks"] - c["compliance_violations"]) /
            max(c["compliance_checks"], 1)
        )
    }


class EntityTracer:
    """
    Entity tracing utility for the HieraChain Ledger.

    This class provides comprehensive entity tracking capabilities:
    - Trace entities across multiple Sub-Chains
    - Generate entity lifecycle reports
    - Analyze cross-chain entity interactions
    - Provide entity performance metrics
    - Maintain entity relationship mapping
    """

    def __init__(self, hierarchy_manager: _TraceHost) -> None:
        """
        Initialize the Entity Tracer.

        Args:
            hierarchy_manager: Host providing sub-chain access for tracing
        """
        self.hierarchy_manager: _TraceHost = hierarchy_manager

    def trace_entity(
        self,
        entity_id: str,
        include_details: bool = True
    ) -> _EntityTrace | _MissingTrace:
        """
        Trace an entity across all Sub-Chains in the hierarchy.

        Args:
            entity_id: Entity identifier to trace
            include_details: Whether to include detailed event information

        Returns:
            Comprehensive entity trace information
        """
        # Get entity trace from hierarchy manager
        entity_trace = self.hierarchy_manager.trace_entity_across_chains(entity_id)

        if not entity_trace:
            return {
                "entity_id": entity_id,
                "found": False,
                "chains": [],
                "total_events": 0,
                "first_seen": None,
                "last_seen": None
            }

        # Analyze the trace
        total_events: int = 0
        first_seen: float = float('inf')
        last_seen: float = 0.0
        chain_summaries: dict[str, ChainTraceDetails] = {}

        for chain_name, events in entity_trace.items():
            total_events += len(events)

            if events:
                chain_first = min(event_timestamp(event) for event in events)
                chain_last = max(event_timestamp(event) for event in events)

                first_seen = min(first_seen, chain_first)
                last_seen = max(last_seen, chain_last)

                # Create chain summary
                event_types = list(set(event.get("event") for event in events))
                chain_summaries[chain_name] = {
                    "total_events": len(events),
                    "event_types": event_types,
                    "first_event": chain_first,
                    "last_event": chain_last,
                    "events": events if include_details else []
                }

        return {
            "entity_id": entity_id,
            "found": True,
            "chains": list(entity_trace.keys()),
            "total_events": total_events,
            "first_seen": first_seen if first_seen != float('inf') else None,
            "last_seen": last_seen if last_seen > 0 else None,
            "chain_details": chain_summaries,
            "traced_at": time.time()
        }

    def get_entity_lifecycle(
        self,
        entity_id: str
    ) -> _EntityLifecycle | _MissingTrace:
        """
        Get comprehensive lifecycle information for an entity.

        Args:
            entity_id: Entity identifier

        Returns:
            Entity lifecycle information
        """
        trace = self.trace_entity(entity_id, include_details=True)

        if not trace["found"]:
            return trace

        # Analyze lifecycle stages
        all_events: list[dict[str, object]] = []
        for chain_details in trace["chain_details"].values():
            all_events.extend(chain_details["events"])

        # Sort events by timestamp
        all_events.sort(key=event_timestamp)

        # Identify lifecycle stages
        lifecycle_stages = _identify_lifecycle_stages(all_events)

        # Calculate lifecycle metrics
        duration = (
            trace["last_seen"] - trace["first_seen"]
            if trace["first_seen"] and trace["last_seen"] else 0
        )

        # Analyze status transitions
        status_transitions = _analyze_status_transitions(all_events)

        # Identify cross-chain interactions
        cross_chain_interactions = _analyze_cross_chain_interactions(
            trace["chain_details"]
        )

        return {
            **trace,
            "lifecycle_stages": lifecycle_stages,
            "lifecycle_duration": duration,
            "status_transitions": status_transitions,
            "cross_chain_interactions": cross_chain_interactions,
            "current_status": _get_current_status(all_events),
            "active_chains": len(
                [chain for chain, details in trace["chain_details"].items()
                 if details["last_event"] > time.time() - 86400]
            )  # Active in last 24h
        }

    def find_related_entities(
        self,
        entity_id: str,
        relationship_types: list[str] | None = None
    ) -> dict[str, list[str]]:
        """
        Find entities related to the given entity.

        Args:
            entity_id: Entity identifier
            relationship_types: Types of relationships to look for

        Returns:
            Dictionary mapping relationship types to lists of related entity IDs
        """
        related_entities: defaultdict[str, list[str]] = defaultdict(list)
        trace = self.trace_entity(entity_id, include_details=True)

        if not trace["found"]:
            return {}

        for chain_details in trace["chain_details"].values():
            for event in chain_details["events"]:
                _extract_relationships_from_event(event, related_entities)

        return _filter_and_deduplicate_relationships(
            related_entities, relationship_types
        )

    def get_entity_performance_summary(self, entity_id: str) -> _PerformanceSummary:
        """
        Get performance summary for an entity across all chains.

        Args:
            entity_id: Entity identifier

        Returns:
            Performance summary
        """
        trace = self.trace_entity(entity_id, include_details=True)

        if not trace["found"]:
            return {"entity_id": entity_id, "found": False}

        counters = {
            "total_operations": 0, "completed_operations": 0,
            "quality_checks": 0, "quality_passed": 0,
            "approvals": 0, "approvals_granted": 0,
            "compliance_checks": 0, "compliance_violations": 0
        }

        for chain_details in trace["chain_details"].values():
            for event in chain_details["events"]:
                _update_performance_counters(event, counters)

        duration = (
            trace["last_seen"] - trace["first_seen"]
            if trace["first_seen"] and trace["last_seen"] else 0
        )

        return {
            "entity_id": entity_id,
            "found": True,
            "performance_metrics": _calculate_performance_metrics(counters),
            "activity_summary": {
                "total_events": trace["total_events"],
                "active_chains": len(trace["chains"]),
                "lifecycle_duration": duration,
                "last_activity": trace["last_seen"]
            }
        }

    def trace_entity_in_chain(
        self,
        entity_id: str,
        sub_chain: str
    ) -> _ChainTrace:
        """
        Trace an entity through a specific sub-chain.

        Args:
            entity_id: Entity identifier to trace
            sub_chain: Name of the sub-chain to trace the entity in

        Returns:
            Entity events and information in the specified sub-chain
        """
        # Get sub-chain from hierarchy manager
        chain = self.hierarchy_manager.get_sub_chain(sub_chain)
        if not chain:
            return {
                "entity_id": entity_id,
                "chain": sub_chain,
                "found": False,
                "events": [],
                "error": f"Sub-chain '{sub_chain}' not found"
            }

        # Use get_entity_history method to get events for this entity
        events = chain.get_entity_history(entity_id)

        return {
            "entity_id": entity_id,
            "chain": sub_chain,
            "found": len(events) > 0,
            "events": events,
            "total_events": len(events)
        }

    def trace_entity_across_chains(
        self,
        entity_id: str
    ) -> dict[str, list[dict[str, object]]]:
        """
        Trace an entity across all sub-chains.

        Args:
            entity_id: Entity identifier to trace across all chains

        Returns:
            Dictionary mapping chain names to lists of entity events
        """
        result: dict[str, list[dict[str, object]]] = {}

        # Trace entity in all sub-chains
        for name, chain in self.hierarchy_manager.sub_chains.items():
            events = chain.get_entity_history(entity_id)
            if events:
                result[name] = events

        return result

    def __str__(self) -> str:
        """String representation of the Entity Tracer."""
        main_name = getattr(getattr(self.hierarchy_manager, "main_chain", None), "name", "main")
        return f"EntityTracer(hierarchy_manager={main_name})"

    def __repr__(self) -> str:
        """Detailed string representation of the Entity Tracer."""
        main_name = getattr(getattr(self.hierarchy_manager, "main_chain", None), "name", "main")
        return (
            f"EntityTracer(main_chain={main_name}, "
            f"sub_chains={len(self.hierarchy_manager.sub_chains)})"
        )
