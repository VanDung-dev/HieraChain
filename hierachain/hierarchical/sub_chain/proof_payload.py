"""Summary metadata that accompanies a sub-chain anchor."""

from __future__ import annotations

import time
from collections.abc import Sequence

from hierachain.core.block import Block
from hierachain.core.utils import sanitize_metadata_for_main_chain


def previous_state_root(chain: Sequence[Block]) -> str:
    """Get the state root from the previous block."""
    return chain[-2].merkle_root if len(chain) > 1 else "genesis"


def summary_metadata(
    chain: Sequence[Block], domain_type: str, latest_block_index: int, completed_operations: int
) -> dict[str, object]:
    """Generate default proof metadata for Main Chain submission."""
    recent_events = [event for block in chain[-5:] for event in block.to_event_list()]
    event_types: dict[str, None] = {}
    for event in recent_events:
        event_type = event.get("event", "unknown")
        if not isinstance(event_type, str):
            raise TypeError("Proof event type must be a string")
        event_types[event_type] = None

    return sanitize_metadata_for_main_chain({
        "domain_type": domain_type,
        "latest_block_index": latest_block_index,
        "total_blocks": len(chain),
        "recent_events": len(recent_events),
        "unique_entities": len({
            event["entity_id"] for event in recent_events if event.get("entity_id") is not None
        }),
        "completed_operations": completed_operations,
        "event_types": list(event_types),
        "proof_timestamp": time.time(),
    })
