"""Regression coverage for proof-backed cross-level state verification."""

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter
from hierachain.cluster.cross_level_sync import CrossLevelSyncManager
from hierachain.config.settings import settings
from hierachain.core.proof_contract import find_proof_at_index, proof_acknowledgement_id
from hierachain.domains.chains.domain_chain import DomainChain
from hierachain.hierarchical.hierarchy_manager import validation as validation_module
from hierachain.hierarchical.hierarchy_manager.contracts import HierarchyHost
from hierachain.hierarchical.main_chain.base import MainChain
from hierachain.hierarchical.sub_chain.base import SubChain
from hierachain.hierarchical.sub_chain.proof import _restore_proof_schedule
from tests.support.clock import FIXED_NOW


def test_state_verification_requires_committed_matching_merkle_anchor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(settings, "DATABASE_URL", "sqlite:///test.db")
    monkeypatch.setattr(settings, "BLOCK_INTERVAL", 0.001)
    monkeypatch.setattr(settings, "ENABLE_ZK_PROOFS", False)
    monkeypatch.setattr(settings, "ZK_PROOF_REQUIRED_FOR_MAINCHAIN", False)

    mainchain = MainChain("main")
    subchain = DomainChain("orders", "generic")
    assert subchain.connect_to_main_chain(mainchain)
    subchain.add_event({"entity_id": "entity-1", "event": "created"})
    assert subchain.flush_pending_and_finalize(timeout=2.0) is not None

    storage = SQLiteAdapter(database_path="main.db")
    assert storage.store_chain(mainchain)
    sync = CrossLevelSyncManager("node", storage=storage)
    sync.connect_mainchain(mainchain)
    sync.connect_subchain("orders", subchain)
    try:
        result = sync.sync_to_mainchain("orders")

        assert result.success
        assert result.state_root_after == subchain.get_latest_block().merkle_root
        # Proofs commit the latest block's event root, not the entity projection.
        assert result.state_root_after != subchain.world_state.get_state_root()

        def anchored() -> bool:
            tip = subchain.get_latest_block()
            proof = find_proof_at_index(mainchain, "orders", tip.index)
            if proof is None:
                return False
            details = cast(dict[str, object], proof.get("details") or {})
            metadata = cast(dict[str, object], proof.get("metadata") or {})
            return (
                details.get("proof_hash") == tip.hash
                and metadata.get("latest_merkle_root") == tip.merkle_root
            )

        assert anchored()
        anchored_block_index = mainchain.latest_proofs["orders"]["block_index"]
        mainchain.proof_index["orders"] = [999]
        assert mainchain.verify_proof(subchain.get_latest_block().hash, "orders")
        mainchain.proof_index["orders"] = [anchored_block_index]

        subchain.get_latest_block().merkle_root = "f" * 64
        assert not anchored()
    finally:
        subchain.shutdown()


def test_cross_chain_report_degrades_for_missing_or_stale_due_proofs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _ValidBlockVerifier:
        @staticmethod
        def verify_chain(_blocks: list[object], _trusted_keys: dict[str, str]) -> SimpleNamespace:
            return SimpleNamespace(is_valid=True, message="valid")

    monkeypatch.setattr(
        validation_module, "get_block_verifier", lambda: _ValidBlockVerifier()
    )

    def report(latest_proof: dict[str, str | int] | None, *, due: bool) -> validation_module.CrossChainConsistency:
        child = SimpleNamespace(
            chain=[object(), object()],
            trusted_public_keys={},
            is_chain_valid=lambda: True,
            get_latest_block=lambda: SimpleNamespace(index=1, hash="tip-hash"),
            should_submit_proof=lambda: due,
        )
        main = SimpleNamespace(
            chain=[object()],
            trusted_public_keys={},
            latest_proofs=({"orders": latest_proof} if latest_proof else {}),
            is_chain_valid=lambda: True,
        )
        manager = SimpleNamespace(main_chain=main, sub_chains={"orders": child})
        return validation_module._validate_cross_chain_consistency(cast(HierarchyHost, manager))

    missing = report(None, due=True)
    assert not missing["overall_consistent"]
    reason = missing["proof_consistency"]["orders"]["reason"]
    assert reason is not None and reason.startswith("No proof submitted")

    stale_due = report(
        {"proof_hash": "previous-hash", "latest_block_index": 0}, due=True
    )
    assert not stale_due["overall_consistent"]
    assert not stale_due["proof_consistency"]["orders"]["consistent"]
    assert not stale_due["proof_consistency"]["orders"]["pending"]

    stale_not_due = report(
        {"proof_hash": "previous-hash", "latest_block_index": 0}, due=False
    )
    assert not stale_not_due["overall_consistent"]
    assert stale_not_due["proof_consistency"]["orders"]["pending"]
    assert not stale_not_due["proof_consistency"]["orders"]["consistent"]


def test_reconnect_restores_stale_proof_schedule_and_does_not_report_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _ValidBlockVerifier:
        @staticmethod
        def verify_chain(_blocks: list[object], _trusted_keys: dict[str, str]) -> SimpleNamespace:
            return SimpleNamespace(is_valid=True, message="valid")

    monkeypatch.setattr(
        validation_module, "get_block_verifier", lambda: _ValidBlockVerifier()
    )
    tip = SimpleNamespace(
        index=4, hash="current-tip", to_event_list=lambda: [{"event": "created"}],
    )
    child = SimpleNamespace(
        name="orders",
        chain=[object(), object(), SimpleNamespace(hash="old-tip"), object(), tip],
        trusted_public_keys={},
        last_proof_submission=10_000.0,
        last_proof_block_index=0,
        proof_submission_interval=60.0,
        get_latest_block=lambda: tip,
        is_chain_valid=lambda: True,
    )
    child.should_submit_proof = lambda: (
        FIXED_NOW - child.last_proof_submission >= child.proof_submission_interval
        and tip.index > child.last_proof_block_index
    )
    main = SimpleNamespace(
        name="main",
        chain=[object()],
        trusted_public_keys={},
        latest_proofs={
            "orders": {
                "proof_hash": "old-tip",
                "timestamp": FIXED_NOW - 120.0,
                "latest_block_index": 2,
            }
        },
        is_chain_valid=lambda: True,
    )

    assert _restore_proof_schedule(cast(SubChain, child), cast(MainChain, main))
    assert child.last_proof_block_index == 2
    report = validation_module._validate_cross_chain_consistency(
        cast(HierarchyHost, SimpleNamespace(main_chain=main, sub_chains={"orders": child}))
    )

    assert child.should_submit_proof()
    assert not report["proof_consistency"]["orders"]["pending"]
    assert not report["proof_consistency"]["orders"]["consistent"]
    assert not report["overall_consistent"]


def test_proof_acknowledgement_keeps_business_events_covered() -> None:
    anchor = SimpleNamespace(index=1, hash="anchor-hash")
    acknowledgement = {
        "event": "proof_submitted", "entity_id": "orders",
        "event_id": proof_acknowledgement_id("orders", anchor.index, anchor.hash),
        "details": {"block_index": anchor.index, "proof_hash": anchor.hash},
    }
    tip = SimpleNamespace(index=2, hash="acknowledgement-block", to_event_list=lambda: [acknowledgement])
    child = SimpleNamespace(
        name="orders", chain=[object(), anchor, tip], get_latest_block=lambda: tip,
        should_submit_proof=lambda: True,
    )
    main = SimpleNamespace(latest_proofs={"orders": {"proof_hash": anchor.hash, "latest_block_index": anchor.index}})

    chains = {"orders": cast(SubChain, child)}
    report: validation_module.ProofConsistency = validation_module._compute_proof_consistency(
        cast(MainChain, main), chains
    )["orders"]
    assert report["consistent"] and not report["tip_anchored"] and not report["pending"]

    acknowledgement["details"] = {"block_index": anchor.index, "proof_hash": "different-hash"}
    report = validation_module._compute_proof_consistency(cast(MainChain, main), chains)["orders"]
    assert not report["consistent"]


@pytest.mark.parametrize("timestamp,block_index", [
    ("unknown", None), (FIXED_NOW + 86_400, 1), (FIXED_NOW - 120, 4),
])
def test_invalid_restored_proof_schedule_is_conservatively_due(
    timestamp: str | float, block_index: int | None,
) -> None:
    child = SimpleNamespace(
        name="orders",
        last_proof_submission=FIXED_NOW,
        last_proof_block_index=0,
        get_latest_block=lambda: SimpleNamespace(index=3),
    )
    main = SimpleNamespace(
        latest_proofs={"orders": {"timestamp": timestamp, "latest_block_index": block_index}}
    )

    assert _restore_proof_schedule(cast(SubChain, child), cast(MainChain, main))
    assert child.last_proof_submission == 0.0
    assert child.last_proof_block_index == -1
