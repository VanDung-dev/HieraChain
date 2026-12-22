"""Projection snapshot: restart restores from snapshot anchored at a verified tip."""

import copy
import json
from pathlib import Path
from typing import cast

import pytest

from hierachain.core.block import Block
from hierachain.hierarchical.hierarchy_manager.base import HierarchyManager
from hierachain.hierarchical.world_state import WorldState

pytestmark = pytest.mark.usefixtures("isolated_chain_storage")


def _block(index: int, previous_hash: str, quantity: int) -> Block:
    return Block(
        index=index,
        previous_hash=previous_hash,
        timestamp=1000.0 + index,
        events=[
            {
                "entity_id": "asset-1",
                "event": "production_start",
                "timestamp": 1000.0 + index,
                "details": {"quantity": quantity},
            }
        ],
    )


def test_world_state_restore_dedups_tip_block() -> None:
    first = _block(0, "0" * 64, 1)
    second = _block(1, first.hash, 2)
    original = WorldState()
    original.apply_block(first)
    original.apply_block(second)

    restored = WorldState()
    restored.restore(original.get_all_states(), second.index, second.hash)

    # Re-applying the tip block must not double-count.
    restored.apply_block(second)
    assert restored.get_entity_state("asset-1") == original.get_entity_state("asset-1")

    third = _block(2, second.hash, 3)
    restored.apply_block(third)
    state = restored.get_entity_state("asset-1")
    assert state is not None
    assert state["event_count"] == 3
    assert state["last_details"] == {"quantity": 3}


def _run_first_life(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    monkeypatch.chdir(tmp_path)
    manager = HierarchyManager()
    try:
        assert manager.create_sub_chain("orders", "generic")
        chain = manager.get_sub_chain("orders")
        assert chain is not None
        assert chain.register_entity("asset-1", {"name": "Thiết bị"})
        assert chain.flush_pending_and_finalize(timeout=10.0) is not None
        assert manager.start_operation(
            "orders", "asset-1", "production_start", {"quantity": 3}
        )
        assert chain.flush_pending_and_finalize(timeout=10.0) is not None
        return {
            "registry": copy.deepcopy(chain.entity_registry),
            "world": chain.world_state.get_all_states(),
            "completed": chain.completed_operations,
        }
    finally:
        manager.close()


def _reopen_and_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    monkeypatch.chdir(tmp_path)
    manager = HierarchyManager()
    try:
        chain = manager.get_sub_chain("orders")
        assert chain is not None
        return {
            "registry": copy.deepcopy(chain.entity_registry),
            "world": chain.world_state.get_all_states(),
            "completed": chain.completed_operations,
        }
    finally:
        manager.close()


def test_restart_restores_projection_from_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = _run_first_life(tmp_path, monkeypatch)
    assert (tmp_path / "data" / "orders" / "snapshot.json").exists()

    assert _reopen_and_read(tmp_path, monkeypatch) == expected


def test_tampered_snapshot_tip_falls_back_to_full_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = _run_first_life(tmp_path, monkeypatch)
    snapshot_file = tmp_path / "data" / "orders" / "snapshot.json"
    payload = json.loads(snapshot_file.read_text(encoding="utf-8"))
    payload["tip_hash"] = "0" * 64
    snapshot_file.write_text(json.dumps(payload), encoding="utf-8")

    actual = _reopen_and_read(tmp_path, monkeypatch)
    # Full replay rebuilds registered_at from the block event timestamp,
    # which can differ from the live handler value in the last digits.
    for result in (actual, expected):
        for entity in cast(dict[str, dict[str, object]], result["registry"]).values():
            entity.pop("registered_at", None)
    assert actual == expected


def test_tampered_snapshot_state_with_valid_tip_falls_back_to_full_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = _run_first_life(tmp_path, monkeypatch)
    snapshot_file = tmp_path / "data" / "orders" / "snapshot.json"
    payload = json.loads(snapshot_file.read_text(encoding="utf-8"))
    assert isinstance(payload.get("signature"), str)
    registry = cast(dict[str, dict[str, object]], payload["entity_registry"])
    registry["asset-1"]["status"] = "tampered"

    snapshot_file.write_text(json.dumps(payload), encoding="utf-8")

    actual = _reopen_and_read(tmp_path, monkeypatch)
    for result in (actual, expected):
        for entity in cast(dict[str, dict[str, object]], result["registry"]).values():
            entity.pop("registered_at", None)
    assert actual == expected
