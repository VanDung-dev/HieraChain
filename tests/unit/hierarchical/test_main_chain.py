"""
Test suite for Main Chain functionality

The tests validate the core functionality of the HieraChain architecture
where the main chain stores proofs from registered sub-chains.
"""

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock

import pytest
from pytest_benchmark.fixture import BenchmarkFixture

from hierachain.adapters.database.sql_types import StoredBlock
from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter
from hierachain.cluster.cross_level_sync import _persist_proof_anchor
from hierachain.config.settings import settings
from hierachain.consensus.proof_of_authority import ProofOfAuthority
from hierachain.hierarchical import MainChain
from hierachain.hierarchical.hierarchy_manager.base import HierarchyManager
from hierachain.security import get_zk_prover, reset_zk_prover
from hierachain.security.verify import get_zk_verifier, reset_zk_verifier


@pytest.fixture(autouse=True)
def _restore_zk_settings() -> Iterator[None]:
    original_enable = getattr(settings, "ENABLE_ZK_PROOFS", False)
    original_mode = getattr(settings, "ZK_MODE", "mock")
    yield
    settings.ENABLE_ZK_PROOFS = original_enable
    settings.ZK_MODE = original_mode
    reset_zk_prover()
    reset_zk_verifier()


def test_main_chain_creation() -> None:
    """Test basic MainChain creation"""
    main_chain = MainChain(name="TestMainChain")
    
    assert main_chain.name == "TestMainChain"
    assert len(main_chain.chain) == 1  # Genesis block
    assert len(main_chain.registered_sub_chains) == 0
    assert main_chain.proof_count == 0


def test_sub_chain_registration() -> None:
    """Test registering Sub-Chains with MainChain"""
    main_chain = MainChain(name="RegistrationTestMainChain")
    
    # Register a sub-chain
    metadata = {
        "domain_type": "manufacturing",
        "version": "1.0"
    }
    
    result = main_chain.register_sub_chain("ProductionChain", metadata)
    
    assert result is True
    assert "ProductionChain" in main_chain.registered_sub_chains
    assert isinstance(main_chain.consensus, ProofOfAuthority)
    assert "ProductionChain" in main_chain.consensus.authorities
    assert main_chain.sub_chain_metadata["ProductionChain"] == metadata
    
    # Try to register the same sub-chain again
    result2 = main_chain.register_sub_chain("ProductionChain", metadata)
    assert result2 is False


def test_proof_adding() -> None:
    """Test adding proofs from Sub-Chains"""
    main_chain = MainChain(name="ProofTestMainChain")
    main_chain.consensus.config["block_interval"] = 0
    
    # Register a sub-chain first
    main_chain.register_sub_chain("TestSubChain", {"domain": "testing"})
    
    # Add a proof
    proof_hash = "abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890"
    metadata = {
        "domain_type": "testing",
        "operations_count": 5
    }
    
    # Check if sub-chain is registered
    assert "TestSubChain" in main_chain.registered_sub_chains
    
    # Check metadata validation
    from hierachain.core.utils import validate_proof_metadata
    assert validate_proof_metadata(metadata) is True
    
    result = main_chain.add_proof("TestSubChain", proof_hash, metadata)
    
    assert result is True, "add_proof returned False. Check logs for details"
    assert main_chain.proof_count == 0
    
    # Finalize the block to move events from pending to chain
    main_chain.finalize_block()
    
    # Check that the proof event was added
    proof_events = main_chain.get_events_by_type("proof_submission")
    assert len(proof_events) == 1, f"Expected 1 proof event, found {len(proof_events)}"
    details = proof_events[0]["details"]
    assert isinstance(details, dict)
    assert details["sub_chain_name"] == "TestSubChain"
    assert details["proof_hash"] == proof_hash


def test_invalid_proof_adding() -> None:
    """Test adding proofs from unregistered Sub-Chains"""
    main_chain = MainChain(name="InvalidProofTestMainChain")
    
    # Try to add proof from unregistered sub-chain
    proof_hash = "abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890"
    metadata = {"test": "data"}
    
    result = main_chain.add_proof("UnregisteredChain", proof_hash, metadata)
    
    assert result is False
    assert main_chain.proof_count == 0


def test_proof_verification(tmp_path: Path) -> None:
    """Test verifying proofs in MainChain"""
    main_chain = MainChain(name="VerificationTestMainChain")
    main_chain.consensus.config["block_interval"] = 0
    
    # Register a sub-chain
    main_chain.register_sub_chain("VerificationSubChain", {"domain": "verification"})
    
    # Add a proof
    proof_hash = "abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890"
    metadata = {"domain_type": "verification", "count": 1, "latest_merkle_root": "a" * 64}
    storage = SQLiteAdapter(database_path=str(tmp_path / "proof.db"))
    assert storage.store_chain(main_chain)
    main_chain.proof_storage = storage
    
    result: bool = main_chain.add_proof("VerificationSubChain", proof_hash, metadata)
    assert result is True, "Failed to add proof"
    
    assert not main_chain.verify_proof(proof_hash, "VerificationSubChain")
    assert _persist_proof_anchor(main_chain, storage, "VerificationSubChain", "a" * 64, proof_hash)
    
    # Verify the proof
    result = main_chain.verify_proof(proof_hash, "VerificationSubChain")
    assert result is True, "Failed to verify proof"


def test_sub_chain_summary(tmp_path: Path) -> None:
    """Test getting Sub-Chain summaries"""
    main_chain = MainChain(name="SummaryTestMainChain")
    main_chain.consensus.config["block_interval"] = 0
    
    # Register a sub-chain
    metadata = {"domain_type": "summary_test", "version": "1.0"}
    main_chain.register_sub_chain("SummarySubChain", metadata)
    storage = SQLiteAdapter(database_path=str(tmp_path / "summary.db"))
    assert storage.store_chain(main_chain)
    main_chain.proof_storage = storage
    
    # Add a proof
    proof_hash = "abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890"
    result = main_chain.add_proof(
        "SummarySubChain", proof_hash, {"count": 1, "latest_merkle_root": "b" * 64}
    )
    assert result is True, "Failed to add proof"
    assert main_chain.get_sub_chain_summary("SummarySubChain")["total_proofs"] == 0

    assert _persist_proof_anchor(main_chain, storage, "SummarySubChain", "b" * 64, proof_hash)
    
    # Get summary
    summary = main_chain.get_sub_chain_summary("SummarySubChain")
    
    assert summary["sub_chain_name"] == "SummarySubChain"
    assert summary["registered"] is True
    assert summary["total_proofs"] == 1
    assert summary["metadata"] == metadata


def test_proof_persistence_reads_only_verified_tip_and_new_suffix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    chain = MainChain("main")
    chain.consensus.config["block_interval"] = 0
    assert chain.register_sub_chain("sub", {"domain_type": "generic"})
    storage = SQLiteAdapter(database_path=str(tmp_path / "proof-tip.db"))
    try:
        assert storage.store_chain(chain)
        chain.proof_storage = storage
        for digit in ("a", "b"):
            assert chain.add_proof("sub", digit * 64, {"latest_merkle_root": digit * 64})
            assert _persist_proof_anchor(chain, storage, "sub", digit * 64, digit * 64)
        tip_index = chain.chain[-1].index
        assert tip_index >= 2
        reads: list[int] = []
        original_read = storage.get_block_by_index

        def record_read(index: int, chain_name: str | None = None) -> StoredBlock | None:
            reads.append(index)
            return original_read(index, chain_name)

        monkeypatch.setattr(storage, "get_block_by_index", record_read)
        assert chain.add_proof("sub", "c" * 64, {"latest_merkle_root": "c" * 64})
        assert _persist_proof_anchor(chain, storage, "sub", "c" * 64, "c" * 64)
        assert set(reads) == {tip_index, tip_index + 1}
        assert chain.proof_count == 3
        assert chain.verify_proof("a" * 64, "sub")
    finally:
        storage.close()


@pytest.mark.parametrize("commit_succeeded", [False, True])
def test_maintenance_finalizes_only_after_confirming_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, commit_succeeded: bool,
) -> None:
    monkeypatch.chdir(tmp_path)
    chain = MainChain("maintenance-main")
    chain.consensus.config["block_interval"] = 0
    assert chain.register_sub_chain("sub", {"domain_type": "generic"})
    manager = HierarchyManager.__new__(HierarchyManager)
    manager.main_chain = chain
    storage = SQLiteAdapter(str(tmp_path / "maintenance.db"))
    try:
        chain.proof_storage = storage
        assert storage.store_chain(chain)
        save = storage.save_block
        attempted_block: list[dict[str, object]] = []

        def fail_first_confirmation(data: dict[str, object]) -> bool:
            if data["index"] == 0 or attempted_block:
                return save(data)
            attempted_block.append(data)
            if commit_succeeded:
                assert save(data)
            return False

        monkeypatch.setattr(storage, "save_block", fail_first_confirmation)
        assert manager.finalize_main_chain_block() is None
        assert len(chain.chain) == 1
        assert len(chain.pending_events) == 1

        chain.add_event({"entity_id": "later", "event": "created"})
        block = manager.finalize_main_chain_block()
        assert block is not None and block.hash == attempted_block[0]["hash"]
        assert block.signature == attempted_block[0]["signature"]
        assert [event["entity_id"] for event in chain.pending_events] == ["later"]
        result = chain.finalize_main_chain_block()
        assert result is not None and result["block_index"] == 2

        chain._close_journal()
        restored = HierarchyManager.__new__(HierarchyManager)
        restored.main_chain = MainChain("maintenance-main")
        restored.storage = storage
        restored.main_chain.proof_storage = storage
        try:
            restored._restore_main_chain()
            assert [block.hash for block in restored.main_chain.chain] == [block.hash for block in chain.chain]
            assert "sub" in restored.main_chain.registered_sub_chains
        finally:
            restored.main_chain._close_journal()
    finally:
        chain._close_journal()
        storage.close()


def test_main_chain_stats(tmp_path: Path) -> None:
    """Test MainChain statistics"""
    main_chain = MainChain(name="StatsTestMainChain")
    main_chain.consensus.config["block_interval"] = 0
    
    # Register a sub-chain and add proof
    main_chain.register_sub_chain("StatsSubChain", {"domain": "stats"})
    storage = SQLiteAdapter(database_path=str(tmp_path / "stats.db"))
    assert storage.store_chain(main_chain)
    main_chain.proof_storage = storage
    proof_hash = "abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890"
    result = main_chain.add_proof(
        "StatsSubChain", proof_hash, {"count": 1, "latest_merkle_root": "c" * 64}
    )
    assert result is True, "Failed to add proof"
    
    assert main_chain.get_main_chain_stats()["total_proofs"] == 0
    assert _persist_proof_anchor(main_chain, storage, "StatsSubChain", "c" * 64, proof_hash)
    
    # Get stats
    stats = main_chain.get_main_chain_stats()
    
    assert stats["name"] == "StatsTestMainChain"
    assert stats["registered_sub_chains"] == 1
    assert stats["total_proofs"] == 1
    assert "StatsSubChain" in stats["sub_chains"]


# New tests for invalid inputs




def test_add_proof_with_invalid_inputs() -> None:
    """Test adding proofs with invalid inputs"""
    main_chain = MainChain(name="InvalidProofInputsTestMainChain")
    
    # Register a sub-chain first
    main_chain.register_sub_chain("TestSubChain", {"domain": "testing"})
    
    # Test with empty proof hash
    result: bool = main_chain.add_proof("TestSubChain", "", {"count": 1})
    assert result is False  # Empty string should be rejected
    
    # Test with None metadata
    result = main_chain.add_proof("TestSubChain", "hash123", None)
    assert result is False  # None metadata should be rejected
    
    # Test with invalid metadata (detailed data)
    result = main_chain.add_proof("TestSubChain", "hash456", {"detailed_data": {"user_info": "private"}})
    assert result is False  # Detailed data should be rejected


def test_verify_proof_with_invalid_inputs() -> None:
    """Test verifying proofs with invalid inputs"""
    main_chain = MainChain(name="InvalidVerifyTestMainChain")
    
    # Test with empty proof hash
    result: bool = main_chain.verify_proof("", "NonExistentChain")
    assert result is False
    
    # Test with empty sub-chain name
    result = main_chain.verify_proof("hash123", "")
    assert result is False


# Performance benchmark test
def test_main_chain_performance(benchmark: BenchmarkFixture) -> None:
    """Benchmark MainChain performance with multiple operations"""
    def run_performance_test() -> MainChain:
        main_chain = MainChain(name="PerformanceTestMainChain")
        main_chain.consensus.config["block_interval"] = 0
        
        # Register multiple sub-chains
        for i in range(100):
            main_chain.register_sub_chain(f"SubChain{i}", {"domain": "testing", "id": i})
        
        # Add multiple proofs
        for i in range(1000):
            proof_hash = f"{i:08x}".zfill(64)
            main_chain.add_proof(f"SubChain{i % 100}", proof_hash, {"count": i})
        
        # Finalize blocks
        for _ in range(10):
            main_chain.finalize_block()
        
        return main_chain

    chain = benchmark(run_performance_test)
    
    # Basic assertions to ensure it worked
    assert len(chain.registered_sub_chains) == 100
    assert chain.proof_count == 0
    assert len(chain.get_events_by_type("proof_submission")) == 1000


# Mock dependency tests


# Regression: ZK mock proof with real sub_chain_name must pass verification
def test_add_proof_with_zk_mock_proof_and_real_sub_chain_name() -> None:
    """add_proof accepts a mock ZK proof generated with the real sub-chain name."""
    settings.ENABLE_ZK_PROOFS = True
    settings.ZK_MODE = "mock"

    main_chain = MainChain(name="ZKProofMainChain")
    main_chain.consensus.config["block_interval"] = 0
    main_chain.register_sub_chain("ZKSupplyChain", {"domain": "zk_test"})

    prover = get_zk_prover()
    proof = prover.generate_proof(
        "a" * 64, "b" * 64, 5, sub_chain_name="ZKSupplyChain"
    )
    assert proof.success is True

    metadata = {
        "previous_merkle_root": "a" * 64,
        "latest_merkle_root": "b" * 64,
        "latest_block_index": 5,
    }
    result = main_chain.add_proof(
        "ZKSupplyChain", "b" * 64, metadata, zk_proof=proof.proof
    )
    assert result is True, "ZK mock proof with real sub_chain_name was rejected"


def test_add_proof_with_zk_mock_proof_and_wrong_state_root_rejected() -> None:
    """add_proof rejects a mock ZK proof whose state roots don't match metadata."""
    settings.ENABLE_ZK_PROOFS = True
    settings.ZK_MODE = "mock"

    main_chain = MainChain(name="ZKRejectMainChain")
    main_chain.consensus.config["block_interval"] = 0
    main_chain.register_sub_chain("ZKSupplyChain", {"domain": "zk_test"})

    prover = get_zk_prover()
    proof = prover.generate_proof(
        "a" * 64, "b" * 64, 5, sub_chain_name="ZKSupplyChain"
    )

    metadata = {
        "previous_merkle_root": "c" * 64,  # tampered: wrong old root
        "latest_merkle_root": "b" * 64,
        "latest_block_index": 5,
    }
    result = main_chain.add_proof(
        "ZKSupplyChain", "b" * 64, metadata, zk_proof=proof.proof
    )
    assert result is False, "Tampered ZK proof should be rejected"


def test_add_proof_rejects_missing_required_zk_proof(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "ENABLE_ZK_PROOFS", True)
    monkeypatch.setattr(settings, "ZK_PROOF_REQUIRED_FOR_MAINCHAIN", True)
    main_chain = MainChain(name="RequiredZKMainChain")
    main_chain.register_sub_chain("ZKSupplyChain", {"domain": "zk_test"})

    metadata = {
        "previous_merkle_root": "a" * 64,
        "latest_merkle_root": "b" * 64,
        "latest_block_index": 1,
    }

    assert not main_chain.add_proof("ZKSupplyChain", "b" * 64, metadata)
    assert main_chain.proof_count == 0


@pytest.mark.parametrize("encoded_proof", [None, "invalid hex", "00"])
def test_main_chain_requires_zk_only_for_proof_submission_events(
    monkeypatch: pytest.MonkeyPatch, encoded_proof: str | None,
) -> None:
    monkeypatch.setattr(settings, "ENABLE_ZK_PROOFS", True)
    monkeypatch.setattr(settings, "ZK_PROOF_REQUIRED_FOR_MAINCHAIN", True)
    monkeypatch.setattr(settings, "ZK_MODE", "mock")
    main_chain = MainChain(name="RequiredZKBlockMainChain")
    main_chain.consensus.config["block_interval"] = 0
    assert main_chain.register_sub_chain("ZKSupplyChain")
    assert main_chain.finalize_block() is not None

    main_chain.add_event({
        "entity_id": "ZKSupplyChain",
        "event": "proof_submission",
        "sub_chain": "ZKSupplyChain",
        "proof_hash": "c" * 64,
        "metadata": {
            "previous_merkle_root": "a" * 64,
            "latest_merkle_root": "b" * 64,
            "latest_block_index": 1,
        },
        "zk_proof": encoded_proof,
    })

    assert main_chain.finalize_block() is None
    assert main_chain.get_events_by_type("proof_submission") == []


def test_zk_verifier_rejects_fake_mock_proof_prefix() -> None:
    """ZK verification must reject a proof with a bare 'mock_proof' prefix."""
    settings.ENABLE_ZK_PROOFS = True
    settings.ZK_MODE = "mock"

    verifier = get_zk_verifier()
    public_inputs = {
        "old_state_root": "a" * 64,
        "new_state_root": "b" * 64,
        "block_index": 5,
        "sub_chain_name": "ZKSupplyChain",
    }
    assert verifier.verify(b"mock_proof" + b"x" * 32, public_inputs) is False


# Regression: empty chain must not crash proof submission
def test_submit_proof_with_empty_chain_returns_false() -> None:
    """submit_proof_to_main on a sub-chain with an empty chain must return False, not raise."""
    from hierachain.hierarchical.sub_chain.proof import _submit_proof_for_sub_chain

    sub_chain = Mock()
    sub_chain.chain = []
    sub_chain.name = "EmptyChain"
    sub_chain.domain_type = "generic"
    sub_chain.completed_operations = 0

    result = _submit_proof_for_sub_chain(sub_chain, Mock(), None)
    assert result is False
    sub_chain.get_latest_block.assert_not_called()


def test_main_chain_journal_restores_unfinalized_proof_after_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    storage = SQLiteAdapter(database_path=str(tmp_path / "main.db"))
    proof_hash = "abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890"
    metadata = {"domain_type": "verification", "count": 1, "latest_merkle_root": "a" * 64}
    chain = MainChain(name="DurableJournalMain")
    chains: list[MainChain] = [chain]
    try:
        chain.proof_storage = storage
        assert storage.store_chain(chain)
        assert chain.register_sub_chain("DurableSub", {"domain_type": "verification"})
        assert chain.add_proof("DurableSub", proof_hash, metadata)
        assert all(isinstance(event.get("event_id"), str) for event in chain.pending_events)

        chain._close_journal()
        restored = MainChain(name="DurableJournalMain")
        chains.append(restored)
        manager = HierarchyManager.__new__(HierarchyManager)
        manager.main_chain = restored
        manager.storage = storage
        restored.proof_storage = storage
        manager._restore_main_chain()

        assert "DurableSub" in restored.registered_sub_chains
        assert [event["event"] for event in restored.pending_events] == [
            "sub_chain_registration", "proof_submission",
        ]
        assert restored.proof_sequence >= 1

        block = restored.finalize_block()
        assert block is not None
        assert restored.pending_events == []

        restored._close_journal()
        reopened = MainChain(name="DurableJournalMain")
        chains.append(reopened)
        reopened_manager = HierarchyManager.__new__(HierarchyManager)
        reopened_manager.main_chain = reopened
        reopened_manager.storage = storage
        reopened.proof_storage = storage
        reopened_manager._restore_main_chain()
        assert "DurableSub" in reopened.registered_sub_chains
        assert reopened.pending_events == []
    finally:
        for item in chains:
            item._close_journal()
        storage.close()
