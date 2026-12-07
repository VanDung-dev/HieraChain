"""
Entity lifecycle stage and transition tracking helpers.
"""

from collections.abc import Mapping, Sequence
from typing import NotRequired, TypedDict

from hierachain.core.event_contract import event_timestamp


class LifecycleStage(TypedDict):
    stage: str
    started_at: float
    ended_at: NotRequired[float]


class StatusTransition(TypedDict):
    timestamp: object
    from_status: object
    to_status: object
    reason: object


class ChainTraceDetails(TypedDict):
    total_events: int
    event_types: list[object]
    first_event: float
    last_event: float
    events: list[dict[str, object]]


class ChainTransition(TypedDict):
    from_chain: str
    to_chain: str
    transition_time: float


class ConcurrentChains(TypedDict):
    chain1: str
    chain2: str
    overlap_start: float
    overlap_end: float


class CrossChainInteractions(TypedDict):
    total_chains: int
    chain_transitions: list[ChainTransition]
    concurrent_chains: list[ConcurrentChains]


def event_details(event: Mapping[str, object]) -> Mapping[str, object]:
    details = event.get("details", {})
    if not isinstance(details, Mapping):
        raise TypeError("Entity event details must be a mapping")
    return details


def _finalize_stage(
    current_stage: LifecycleStage | None,
    stages: list[LifecycleStage],
    timestamp: float
) -> None:
    """Finalize the current stage by setting its end time."""
    if current_stage and current_stage.get("stage"):
        current_stage["ended_at"] = timestamp
        stages.append(current_stage)


def _handle_op_start(
    current_stage: LifecycleStage | None,
    stages: list[LifecycleStage],
    timestamp: float
) -> LifecycleStage | None:
    """Handle operation start event."""
    if current_stage and current_stage["stage"] != "in_progress":
        _finalize_stage(current_stage, stages, timestamp)
        return {"stage": "in_progress", "started_at": timestamp}
    return current_stage


def _handle_op_complete(
    current_stage: LifecycleStage | None,
    stages: list[LifecycleStage],
    timestamp: float
) -> LifecycleStage | None:
    """Handle operation complete event."""
    if current_stage and current_stage["stage"] == "in_progress":
        _finalize_stage(current_stage, stages, timestamp)
        return {"stage": "completed", "started_at": timestamp}
    return current_stage


def _handle_quality_stage(
    details: Mapping[str, object],
    current_stage: LifecycleStage | None,
    stages: list[LifecycleStage],
    timestamp: float
) -> LifecycleStage | None:
    """Handle quality check pass event."""
    if details.get("check_result") == "passed":
        if current_stage and current_stage["stage"] != "quality_approved":
            _finalize_stage(current_stage, stages, timestamp)
            return {"stage": "quality_approved", "started_at": timestamp}
    return current_stage


def _handle_approval_stage(
    details: Mapping[str, object],
    current_stage: LifecycleStage | None,
    stages: list[LifecycleStage],
    timestamp: float
) -> LifecycleStage | None:
    """Handle approval granted event."""
    if details.get("approval_status") == "approved":
        if current_stage and current_stage["stage"] != "approved":
            _finalize_stage(current_stage, stages, timestamp)
            return {"stage": "approved", "started_at": timestamp}
    return current_stage


def _process_lifecycle_event(
    event: Mapping[str, object],
    current_stage: LifecycleStage | None,
    stages: list[LifecycleStage],
) -> LifecycleStage | None:
    """Process a single lifecycle event and return the new current stage."""
    event_type = event.get("event")
    if event_type == "entity_registration":
        return {"stage": "registered", "started_at": event_timestamp(event)}

    if event_type == "operation_start":
        return _handle_op_start(current_stage, stages, event_timestamp(event))

    if event_type == "operation_complete":
        return _handle_op_complete(current_stage, stages, event_timestamp(event))

    if event_type == "quality_check":
        return _handle_quality_stage(event_details(event), current_stage, stages, event_timestamp(event))

    if event_type == "approval":
        return _handle_approval_stage(event_details(event), current_stage, stages, event_timestamp(event))

    return current_stage


def _identify_lifecycle_stages(events: Sequence[Mapping[str, object]]) -> list[LifecycleStage]:
    """Identify lifecycle stages from events."""
    stages: list[LifecycleStage] = []
    current_stage: LifecycleStage | None = None

    for event in events:
        current_stage = _process_lifecycle_event(event, current_stage, stages)

    # Add final stage if exists
    if current_stage and current_stage.get("stage"):
        stages.append(current_stage)

    return stages


def _analyze_status_transitions(events: Sequence[Mapping[str, object]]) -> list[StatusTransition]:
    """Analyze status transitions from events."""
    transitions: list[StatusTransition] = []

    for event in events:
        if event.get("event") == "status_update":
            details = event_details(event)
            transitions.append({
                "timestamp": event.get("timestamp"),
                "from_status": details.get("old_status"),
                "to_status": details.get("new_status"),
                "reason": details.get("reason")
            })

    return transitions


def _identify_chain_transitions(
    sorted_chains: list[tuple[str, ChainTraceDetails]]
) -> list[ChainTransition]:
    """Identify transitions between chains."""
    transitions: list[ChainTransition] = []
    for i in range(len(sorted_chains) - 1):
        current_chain, current_details = sorted_chains[i]
        next_chain, next_details = sorted_chains[i + 1]

        # Check if there's a transition (time gap)
        if next_details["first_event"] > current_details["last_event"]:
            transitions.append({
                "from_chain": current_chain,
                "to_chain": next_chain,
                "transition_time": (
                    next_details["first_event"] - current_details["last_event"]
                )
            })
    return transitions


def _identify_concurrent_chains(
    sorted_chains: list[tuple[str, ChainTraceDetails]]
) -> list[ConcurrentChains]:
    """Identify chains that were used concurrently."""
    concurrent: list[ConcurrentChains] = []
    for i, (chain1, details1) in enumerate(sorted_chains):
        for _, (chain2, details2) in enumerate(sorted_chains[i + 1:]):
            # Check for overlap
            if (details1["first_event"] <= details2["last_event"] and
                    details2["first_event"] <= details1["last_event"]):
                concurrent.append({
                    "chain1": chain1,
                    "chain2": chain2,
                    "overlap_start": max(
                        details1["first_event"], details2["first_event"]
                    ),
                    "overlap_end": min(
                        details1["last_event"], details2["last_event"]
                    )
                })
    return concurrent


def _analyze_cross_chain_interactions(
    chain_details: Mapping[str, ChainTraceDetails]
) -> CrossChainInteractions:
    """Analyze cross-chain interactions for an entity."""
    # Sort chains by first event timestamp
    sorted_chains = sorted(
        chain_details.items(),
        key=lambda x: x[1].get("first_event", 0)
    )

    return {
        "total_chains": len(chain_details),
        "chain_transitions": _identify_chain_transitions(sorted_chains),
        "concurrent_chains": _identify_concurrent_chains(sorted_chains),
    }
