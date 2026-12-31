"""Snapshot corruption matrix: every variant falls back to a full rebuild."""

import copy
import json
from pathlib import Path
from typing import cast

import pytest

pytestmark = pytest.mark.usefixtures("isolated_chain_storage")


def _run_first_life(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    from hierachain.hierarchical.hierarchy_manager.base import HierarchyManager

    monkeypatch.chdir(tmp_path)
    manager = HierarchyManager()
    try:
        assert manager.create_sub_chain("orders", "generic")
        chain = manager.get_sub_chain("orders")
        assert chain is not None
        assert chain.register_entity("asset-1", {"name": "Thiet bi"})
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
    from hierachain.hierarchical.hierarchy_manager.base import HierarchyManager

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


def _normalized(result: dict[str, object]) -> dict[str, object]:
    cleaned = copy.deepcopy(result)
    for entity in cast(dict[str, dict[str, object]], cleaned["registry"]).values():
        entity.pop("registered_at", None)
    return cleaned


def _corruptions() -> dict[str, object]:
    return {
        "truncated": "__TRUNCATED__",
        "non_object": "[]",
        "wrong_version": lambda p: p.update(version=2),
        "tip_out_of_range": lambda p: p.update(tip_index=99999),
        "tip_wrong_type": lambda p: p.update(tip_index="1"),
        "world_state_not_dict": lambda p: p.update(world_state=[]),
        "registry_not_dict": lambda p: p.update(entity_registry=[]),
        "custom_handlers_mismatch": lambda p: p.update(custom_handlers=["bogus_handler"]),
        "signature_missing": lambda p: p.pop("signature", None),
    }


@pytest.mark.parametrize("kind", list(_corruptions()))
def test_corrupt_snapshot_falls_back_to_full_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    expected = _run_first_life(tmp_path, monkeypatch)
    snapshot_file = tmp_path / "data" / "orders" / "snapshot.json"
    assert snapshot_file.is_file()

    corruption = _corruptions()[kind]
    if corruption == "__TRUNCATED__":
        raw = snapshot_file.read_bytes()
        snapshot_file.write_bytes(raw[: len(raw) // 2])
    elif corruption == "[]":
        snapshot_file.write_text("[]", encoding="utf-8")
    else:
        payload = json.loads(snapshot_file.read_text(encoding="utf-8"))
        assert callable(corruption)
        corruption(payload)
        snapshot_file.write_text(json.dumps(payload), encoding="utf-8")

    actual = _reopen_and_read(tmp_path, monkeypatch)
    assert _normalized(actual) == _normalized(expected)


def test_snapshot_write_failure_does_not_fail_finalization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hierachain.hierarchical.hierarchy_manager.base import HierarchyManager

    monkeypatch.chdir(tmp_path)
    manager = HierarchyManager()
    try:
        assert manager.create_sub_chain("orders", "generic")
        chain = manager.get_sub_chain("orders")
        assert chain is not None
        monkeypatch.setattr(
            "hierachain.hierarchical.sub_chain.base.write_snapshot",
            lambda *_args, **_kwargs: False,
        )
        assert chain.add_event({"entity_id": "asset-1", "event": "created"})
        assert chain.flush_pending_and_finalize(timeout=10.0) is not None
    finally:
        manager.close()
