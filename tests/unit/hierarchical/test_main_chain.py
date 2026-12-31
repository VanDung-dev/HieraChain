"""
Test suite for Main Chain functionality

The tests validate the core functionality of the HieraChain architecture
where the main chain stores proofs from registered sub-chains.
"""

import hashlib
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from pytest_benchmark.fixture import BenchmarkFixture

from hierachain.adapters.database.sql_types import StoredBlock
from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter
from hierachain.cluster.cross_level_sync_types import ProofAnchorConflict
from hierachain.consensus.proof_of_authority import ProofOfAuthority
from hierachain.core.block import Block
from hierachain.core.proof_contract import find_proof_at_index
from hierachain.hierarchical import MainChain
from hierachain.hierarchical.hierarchy_manager.base import HierarchyManager
from tests.support.bare_chains import bare_main_chain, bare_sub_chain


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
    assert main_chain.persist_proof_anchor(storage, "VerificationSubChain", "a" * 64, proof_hash)
    
    # Verify the proof
    result = main_chain.verify_proof(proof_hash, "VerificationSubChain")
    assert result is True, "Failed to verify proof"


def test_proof_persistence_waits_for_finalization_before_locking_the_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    main_chain = MainChain("LockOrder")
    storage = SQLiteAdapter(str(tmp_path / "lock-order.db"))
    main_chain.bind_proof_storage(storage)
    main_chain.register_sub_chain("sub", {"domain_type": "test"})
    assert main_chain.add_proof(
        "sub", "a" * 64, {"domain_type": "test", "latest_block_index": 1, "latest_merkle_root": "b" * 64},
    )
    searched = threading.Event()
    find_anchor = main_chain._find_proof_anchor_block

    def observed(
        _chain: MainChain, subchain_id: str, state_root: str, proof_hash: str,
    ) -> Block | None:
        searched.set()
        return find_anchor(subchain_id, state_root, proof_hash)

    monkeypatch.setattr(MainChain, "_find_proof_anchor_block", observed)
    results: list[bool] = []
    worker = threading.Thread(
        target=lambda: results.append(main_chain.persist_proof_anchor(storage, "sub", "b" * 64, "a" * 64)),
        daemon=True,
    )
    with main_chain._finalization_lock:
        worker.start()
        assert not searched.wait(timeout=0.5)
        assert main_chain.lock.acquire(timeout=5)
        main_chain.lock.release()
    worker.join(timeout=10)

    assert not worker.is_alive()
    assert results == [True]


def test_sub_chain_summary(tmp_path: Path) -> None:
    """Test that Sub-Chain proofs are listed only once they are durable"""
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
    assert main_chain.get_proofs_by_sub_chain("SummarySubChain") == []

    assert main_chain.persist_proof_anchor(storage, "SummarySubChain", "b" * 64, proof_hash)
    
    proofs = main_chain.get_proofs_by_sub_chain("SummarySubChain")
    assert [proof["proof_hash"] for proof in proofs] == [proof_hash]
    assert main_chain.is_sub_chain_registered("SummarySubChain")
    assert main_chain.sub_chain_registration("SummarySubChain") == metadata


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
            assert chain.persist_proof_anchor(storage, "sub", digit * 64, digit * 64)
        tip_index = chain.chain[-1].index
        assert tip_index >= 2
        reads: list[int] = []
        original_read = storage.get_block_by_index

        def record_read(index: int, chain_name: str | None = None) -> StoredBlock | None:
            reads.append(index)
            return original_read(index, chain_name)

        monkeypatch.setattr(storage, "get_block_by_index", record_read)
        assert chain.add_proof("sub", "c" * 64, {"latest_merkle_root": "c" * 64})
        assert chain.persist_proof_anchor(storage, "sub", "c" * 64, "c" * 64)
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


# Regression: empty chain must not crash proof submission
def test_submit_proof_with_empty_chain_returns_false(proof_storage: SQLiteAdapter) -> None:
    """submit_proof_to_main on a sub-chain with an empty chain must return False, not raise."""

    sub_chain = bare_sub_chain("EmptyChain")
    main_chain = bare_main_chain(proof_storage=proof_storage)

    assert sub_chain.submit_proof_to_main(main_chain) is False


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


def _digest(value: object) -> str:
    return hashlib.sha256(str(value).encode()).hexdigest()


def _add_proof(chain: MainChain, block_index: int, proof: object, *, allow_replacement: bool = False) -> bool:
    return chain.add_proof(
        "sub", _digest(proof),
        {"domain_type": "generic", "latest_block_index": block_index, "latest_merkle_root": _digest(f"root-{proof}")},
        allow_replacement=allow_replacement,
    )


def _anchor(
    chain: MainChain, storage: SQLiteAdapter, block_index: int, proof: object, *, replace: bool = False
) -> None:
    assert _add_proof(chain, block_index, proof, allow_replacement=replace)
    assert chain.persist_proof_anchor(storage, "sub", _digest(f"root-{proof}"), _digest(proof))


def _anchored_hash(chain: MainChain, block_index: int) -> object:
    event = find_proof_at_index(chain, "sub", block_index)
    if event is None:
        return None
    details = event["details"]
    assert isinstance(details, dict)
    return details["proof_hash"]


def _open_main_chain(storage: SQLiteAdapter) -> MainChain:
    chain = MainChain("main")
    chain.consensus.config["block_interval"] = 0
    chain.bind_proof_storage(storage)
    return chain


@pytest.fixture
def proof_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SQLiteAdapter]:
    monkeypatch.chdir(tmp_path)
    storage = SQLiteAdapter(database_path=str(tmp_path / "proof-lookup.db"))
    yield storage
    storage.close()


@pytest.fixture
def anchored_chain(proof_storage: SQLiteAdapter) -> MainChain:
    chain = _open_main_chain(proof_storage)
    assert proof_storage.store_chain(chain)
    assert chain.register_sub_chain("sub", {"domain_type": "generic"})
    for index in range(1, 9):
        _anchor(chain, proof_storage, index, index)
    return chain


@pytest.mark.parametrize("durable_index_lost", [False, True])
def test_old_anchor_still_rejects_a_different_block_and_accepts_the_same_one(
    anchored_chain: MainChain, durable_index_lost: bool,
) -> None:
    if durable_index_lost:
        anchored_chain.proof_index = {}
    height = len(anchored_chain.chain)

    with pytest.raises(ProofAnchorConflict):
        _add_proof(anchored_chain, 1, "different")
    assert _add_proof(anchored_chain, 1, 1)
    assert _add_proof(anchored_chain, 99, 1)

    assert anchored_chain.pending_events == []
    assert len(anchored_chain.chain) == height


def test_unfinalized_proof_is_found_before_it_reaches_a_block(anchored_chain: MainChain) -> None:
    assert _add_proof(anchored_chain, 20, "pending")

    assert _anchored_hash(anchored_chain, 20) == _digest("pending")
    assert _add_proof(anchored_chain, 20, "pending")
    assert _add_proof(anchored_chain, 21, "pending")
    assert len(anchored_chain.pending_events) == 1
    with pytest.raises(ProofAnchorConflict):
        _add_proof(anchored_chain, 20, "different")


def test_replaced_anchor_resolves_to_its_newest_version(
    anchored_chain: MainChain, proof_storage: SQLiteAdapter,
) -> None:
    _anchor(anchored_chain, proof_storage, 2, "replacement", replace=True)
    _anchor(anchored_chain, proof_storage, 9, 9)

    assert _anchored_hash(anchored_chain, 2) == _digest("replacement")
    assert anchored_chain.has_durable_proof_anchor("sub", _digest("root-2"), _digest(2))
    assert anchored_chain.has_durable_proof_anchor("sub", _digest("root-replacement"), _digest("replacement"))
    assert not anchored_chain.has_durable_proof_anchor("sub", _digest("root-2"), _digest("replacement"))
    assert not anchored_chain.has_durable_proof_anchor("other", _digest("root-2"), _digest(2))


def test_restarted_chain_keeps_the_same_anchors(anchored_chain: MainChain, proof_storage: SQLiteAdapter) -> None:
    _anchor(anchored_chain, proof_storage, 2, "replacement", replace=True)
    restarted = _open_main_chain(proof_storage)
    assert _anchored_hash(restarted, 1) is None

    manager = HierarchyManager.__new__(HierarchyManager)
    manager.main_chain = restarted
    manager.storage = proof_storage
    manager._restore_main_chain()

    expected = [_anchored_hash(anchored_chain, index) for index in range(1, 12)]
    assert [_anchored_hash(restarted, index) for index in range(1, 12)] == expected
    with pytest.raises(ProofAnchorConflict):
        _add_proof(restarted, 1, "different")
    _anchor(restarted, proof_storage, 9, 9)
    assert _anchored_hash(restarted, 9) == _digest(9)


def test_anchors_are_dropped_when_the_chain_is_replaced(anchored_chain: MainChain) -> None:
    assert _anchored_hash(anchored_chain, 8) == _digest(8)

    anchored_chain.chain = anchored_chain.chain[:-1]

    assert _anchored_hash(anchored_chain, 8) is None
    assert _anchored_hash(anchored_chain, 7) == _digest(7)


def test_anchoring_reads_the_same_number_of_blocks_however_long_the_history(
    anchored_chain: MainChain, proof_storage: SQLiteAdapter, monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads: list[Block] = []
    read_events = Block.to_event_list

    def counted(block: Block) -> list[dict[str, object]]:
        reads.append(block)
        return read_events(block)

    monkeypatch.setattr(Block, "to_event_list", counted)

    def reads_for(index: int) -> int:
        reads.clear()
        _anchor(anchored_chain, proof_storage, index, index)
        return len(reads)

    short = reads_for(9)
    for index in range(10, 30):
        _anchor(anchored_chain, proof_storage, index, index)
    assert reads_for(30) == short
