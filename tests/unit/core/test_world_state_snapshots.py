"""Regression coverage for public WorldState snapshots."""

from hierachain.hierarchical.world_state import EntityState, WorldState


class _Block:
    def __init__(self, events: list[dict[str, object]]) -> None:
        self.events: list[dict[str, object]] = events

    def to_event_list(self) -> list[dict[str, object]]:
        return self.events


def _tags(snapshot: EntityState) -> list[object]:
    details = snapshot["last_details"]
    assert isinstance(details, dict)
    nested = details["nested"]
    assert isinstance(nested, dict)
    tags = nested["tags"]
    assert isinstance(tags, list)
    return tags


def test_getters_and_input_events_cannot_mutate_world_state() -> None:
    details = {"nested": {"tags": ["original"]}}
    state = WorldState()
    state.apply_block(_Block([{
        "entity_id": "entity-1",
        "event": "created",
        "timestamp": 1.0,
        "details": details,
    }]))
    root = state.get_state_root()

    details["nested"]["tags"].append("changed input")
    entity_snapshot = state.get_entity_state("entity-1")
    assert entity_snapshot is not None
    _tags(entity_snapshot).append("changed getter")
    all_snapshot = state.get_all_states()
    _tags(all_snapshot["entity-1"]).append("changed all")
    all_snapshot["entity-1"]["event_count"] = 99

    current = state.get_entity_state("entity-1")
    assert current is not None
    assert current["last_details"] == {"nested": {"tags": ["original"]}}
    assert state.get_all_states()["entity-1"]["event_count"] == 1
    assert state.get_state_root() == root


def test_apply_block_is_idempotent_and_clear_resets_dedup() -> None:
    class _HashedBlock(_Block):
        index = 3
        hash = "block-hash-3"

    block = _HashedBlock([{
        "entity_id": "entity-1",
        "event": "updated",
        "timestamp": 1.0,
        "details": {},
    }])
    state = WorldState()
    state.apply_block(block)
    state.apply_block(block)
    initial = state.get_entity_state("entity-1")
    assert initial is not None and initial["event_count"] == 1

    state.clear()
    state.apply_block(block)
    reset = state.get_entity_state("entity-1")
    assert reset is not None and reset["event_count"] == 1
