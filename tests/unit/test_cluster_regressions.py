"""P3 concurrency regressions for cluster synchronization."""

import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import cast

import pytest

from hierachain.cluster import (
    ConflictResolutionStrategy,
    CrossLevelSyncManager,
    CrossLevelSyncStatus,
    SyncConflict,
)
from hierachain.cluster import cross_level_sync as sync_module


@pytest.mark.parametrize("fast_success", [True, False])
def test_terminal_status_waits_for_all_overlapping_syncs(
    monkeypatch: pytest.MonkeyPatch, fast_success: bool,
) -> None:
    entered, release = threading.Event(), threading.Event()
    tip = SimpleNamespace(index=0, merkle_root="root", hash="hash")

    def slow_submit(*_args: object, **_kwargs: object) -> bool:
        entered.set()
        assert release.wait(5)
        return True

    def child(submit: object) -> sync_module._SyncSubChain:
        chain = SimpleNamespace(
            chain=[tip], get_state_root=lambda: "root", get_latest_block=lambda: tip,
            submit_proof_to_main=submit,
        )
        return cast(sync_module._SyncSubChain, chain)

    sync = CrossLevelSyncManager("node")
    sync.connect_mainchain(SimpleNamespace(add_proof=lambda: None))
    sync.connect_subchain("slow", child(slow_submit))
    sync.connect_subchain("fast", child(lambda *_a, **_k: fast_success))
    monkeypatch.setattr(sync_module, "_verify_anchor_exists", lambda *_a: True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(sync.sync_to_mainchain, "slow")
        try:
            assert entered.wait(5)
            assert sync.sync_to_mainchain("fast").success is fast_success
            assert sync.get_status() == CrossLevelSyncStatus.SYNCING_UP
            assert sync.get_stats()["active_operations"] == 1
            with pytest.raises(RuntimeError, match="active"):
                sync.reset()
        finally:
            release.set()
        assert future.result(timeout=5).success
    expected = CrossLevelSyncStatus.COMPLETE if fast_success else CrossLevelSyncStatus.FAILED
    assert sync.get_status() == expected
    stats = sync.get_stats()
    assert stats["syncs_initiated"] == stats["syncs_completed"] + stats["syncs_failed"] == 2
    assert stats["active_operations"] == 0
    # A subsequent independent operation starts a new status group.
    assert sync.sync_to_mainchain("slow").success
    assert sync.get_status() == CrossLevelSyncStatus.COMPLETE
    sync.reset()
    assert sync.get_status() == CrossLevelSyncStatus.IDLE


def test_completion_callback_failure_does_not_reverse_committed_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tip = SimpleNamespace(index=0, merkle_root="root", hash="hash")
    sync = CrossLevelSyncManager("node")
    sync.connect_mainchain(SimpleNamespace(add_proof=lambda: None))
    child = SimpleNamespace(
        chain=[tip], get_state_root=lambda: "root", get_latest_block=lambda: tip,
        submit_proof_to_main=lambda *_a, **_k: True,
    )
    sync.connect_subchain("child", cast(sync_module._SyncSubChain, child))
    monkeypatch.setattr(sync_module, "_verify_anchor_exists", lambda *_a: True)

    def broken_callback(_result: object) -> None:
        raise RuntimeError("observer failed")

    sync.set_callbacks(on_complete=broken_callback)
    assert sync.sync_to_mainchain("child").success
    assert sync.get_stats()["syncs_failed"] == 0
    assert sync.get_stats()["syncs_completed"] == 1


def test_conflict_resolution_keeps_status_active_and_finishes_after_callback_error() -> None:
    sync = CrossLevelSyncManager("node")
    conflict = SyncConflict("conflict", "source", "target", 1, "source-hash", "target-hash")

    def callback(_conflict: SyncConflict) -> ConflictResolutionStrategy:
        assert sync.get_status() == CrossLevelSyncStatus.RESOLVING_CONFLICT
        with pytest.raises(RuntimeError, match="active"):
            sync.reset()
        raise RuntimeError("observer failed")

    sync.set_callbacks(on_conflict=callback)
    with pytest.raises(RuntimeError, match="observer"):
        sync.resolve_sync_conflict(conflict)
    assert sync.get_status() == CrossLevelSyncStatus.FAILED
    assert sync.get_stats()["active_operations"] == 0
    sync.reset()
    sync.set_callbacks(on_conflict=lambda _c: ConflictResolutionStrategy.MAINCHAIN_WINS)
    assert sync.resolve_sync_conflict(conflict)
    assert sync.get_status() == CrossLevelSyncStatus.COMPLETE


def _anchor_event(block_index: int, root: str, proof_hash: str, timestamp: float) -> dict:
    return {
        "event": "proof_submission",
        "timestamp": timestamp,
        "details": {"sub_chain_name": "child", "proof_hash": proof_hash},
        "metadata": {"latest_block_index": block_index, "latest_merkle_root": root},
    }


def _sync_fixture(
    monkeypatch: pytest.MonkeyPatch,
    existing_root: str,
    existing_hash: str,
    strategy: ConflictResolutionStrategy,
) -> tuple[CrossLevelSyncManager, list[bool], dict[str, object]]:
    tip = SimpleNamespace(
        index=3, merkle_root="new-root", hash="new-hash", timestamp=100.0
    )
    event = _anchor_event(3, existing_root, existing_hash, 50.0)
    mainchain = SimpleNamespace(
        add_proof=lambda **_kwargs: True,
        pending_events=[event],
        name="main",
    )
    submitted: list[bool] = []

    def submit(*_args: object, **_kwargs: object) -> bool:
        submitted.append(True)
        return True

    child = SimpleNamespace(
        chain=[tip],
        get_state_root=lambda: "new-root",
        get_latest_block=lambda: tip,
        submit_proof_to_main=submit,
    )
    sync = CrossLevelSyncManager("node", conflict_strategy=strategy)
    sync.connect_mainchain(mainchain)
    sync.connect_subchain("child", cast(sync_module._SyncSubChain, child))
    monkeypatch.setattr(sync_module, "_verify_anchor_exists", lambda *_a: True)
    return sync, submitted, event


def test_incremental_sync_skips_already_anchored_tip(monkeypatch: pytest.MonkeyPatch) -> None:
    sync, submitted, _ = _sync_fixture(
        monkeypatch, "new-root", "new-hash", ConflictResolutionStrategy.MAINCHAIN_WINS
    )

    result = sync.sync_to_mainchain("child")

    assert result.success
    assert result.blocks_synced == 0
    assert submitted == []
    assert sync.get_sync_cursor("child") == 3
    assert sync.get_stats()["blocks_synced_up"] == 0


def test_mainchain_wins_keeps_existing_anchor(monkeypatch: pytest.MonkeyPatch) -> None:
    sync, submitted, _ = _sync_fixture(
        monkeypatch, "old-root", "old-hash", ConflictResolutionStrategy.MAINCHAIN_WINS
    )

    result = sync.sync_to_mainchain("child")

    assert result.success is False
    assert result.blocks_synced == 0
    assert result.conflicts_found == result.conflicts_resolved == 1
    assert submitted == []
    stats = sync.get_stats()
    assert stats["conflicts_total"] == 1
    assert stats["conflicts_resolved"] == 1
    assert sync.get_pending_conflicts() == []
    assert sync.get_sync_cursor("child") == 3


def test_subchain_wins_replaces_conflicting_anchor(monkeypatch: pytest.MonkeyPatch) -> None:
    sync, submitted, _ = _sync_fixture(
        monkeypatch, "old-root", "old-hash", ConflictResolutionStrategy.SUBCHAIN_WINS
    )

    result = sync.sync_to_mainchain("child")

    assert result.success
    assert result.blocks_synced == 1
    assert submitted == [True]
    assert sync.get_stats()["conflicts_resolved"] == 1


def test_manual_conflict_blocks_sync_until_resolved(monkeypatch: pytest.MonkeyPatch) -> None:
    sync, submitted, _ = _sync_fixture(
        monkeypatch, "old-root", "old-hash", ConflictResolutionStrategy.MANUAL
    )

    result = sync.sync_to_mainchain("child")

    assert not result.success
    assert "Unresolved sync conflict" in result.error_message
    assert submitted == []
    assert len(sync.get_pending_conflicts()) == 1
    assert sync.get_stats()["conflicts_resolved"] == 0
