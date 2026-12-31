"""
Entity Tracer for HieraChain Ledger.

This module provides comprehensive entity tracing capabilities across
the HieraChain system, allowing tracking of entities
across multiple Sub-Chains while maintaining Ledger guidelines.
"""

import time
from collections.abc import Mapping
from typing import Literal, NotRequired, Protocol, TypedDict

from hierachain.core.event_contract import event_timestamp


class ChainTraceDetails(TypedDict):
    total_events: int
    event_types: list[object]
    first_event: float
    last_event: float
    events: list[dict[str, object]]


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
    ) -> Mapping[str, list[dict[str, object]]]:
        ...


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


class _ChainTrace(TypedDict):
    entity_id: str
    chain: str
    found: bool
    events: list[dict[str, object]]
    total_events: NotRequired[int]
    error: NotRequired[str]


class EntityTracer:
    """
    Entity tracing utility for the HieraChain Ledger.

    This class provides comprehensive entity tracking capabilities:
    - Trace entities across multiple Sub-Chains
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
