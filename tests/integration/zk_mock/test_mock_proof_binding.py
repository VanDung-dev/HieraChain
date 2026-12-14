"""
Integration tests for ZK Proofs with the Proof of Authority (PoA) consensus mechanism.

Tests cover normal operations, security scenarios, and system resilience.
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest

from hierachain.config.settings import settings
from hierachain.consensus import ProofOfAuthority
from hierachain.core import Block
from hierachain.security import ZKProver, ZKProvingError, get_zk_prover, reset_zk_prover
from hierachain.security.security_utils import KeyPair
from hierachain.security.verify import (
    ZKVerificationError,
    ZKVerifier,
    get_zk_verifier,
    reset_zk_verifier,
)
from hierachain.security.verify.block_verifier import sign_block


@dataclass(frozen=True)
class ZKContext:
    poa: ProofOfAuthority
    prover: ZKProver
    verifier: ZKVerifier
    authority_id: str
    authority_key: KeyPair
    previous_block: Block
    unfinalized_block: Block


@pytest.fixture(autouse=True)
def reset_singletons() -> Iterator[None]:
    """Reset ZK singletons before each test for complete isolation."""
    reset_zk_prover()
    reset_zk_verifier()
    yield
    # Optional: reset after test too for extra safety
    reset_zk_prover()
    reset_zk_verifier()


@pytest.fixture
def zk_context(monkeypatch: pytest.MonkeyPatch) -> ZKContext:
    monkeypatch.setattr(settings, "ENABLE_ZK_PROOFS", True)
    monkeypatch.setattr(settings, "ZK_MODE", "mock")

    poa = ProofOfAuthority()
    authority_id = "AUTH-MASTER-001"
    authority_key = KeyPair()
    assert poa.add_authority(authority_id, {"public_key": authority_key.public_key})

    previous_block = Block(index=100, events=[], timestamp=1_700_000_000.0, previous_hash="0" * 64)
    timestamp = previous_block.timestamp + 10
    unfinalized_block = Block(
        index=previous_block.index + 1,
        events=[{"entity_id": "order-1", "event": "status_update", "timestamp": timestamp}],
        timestamp=timestamp,
        previous_hash=previous_block.hash,
        creator_id=authority_id,
    )
    return ZKContext(
        poa=poa,
        prover=get_zk_prover(),
        verifier=get_zk_verifier(),
        authority_id=authority_id,
        authority_key=authority_key,
        previous_block=previous_block,
        unfinalized_block=unfinalized_block,
    )


def _signed_proof_block(
    context: ZKContext,
    proof: bytes,
    state_roots: Mapping[str, str] | None = None,
) -> Block:
    unfinalized_block = context.unfinalized_block
    authority_id = context.authority_id
    timestamp = unfinalized_block.timestamp
    authority_signature = context.authority_key.sign(
        f"{unfinalized_block.hash}{authority_id}{timestamp}".encode()
    )
    consensus_event = {
        "entity_id": authority_id,
        "event": "consensus_finalization",
        "timestamp": timestamp,
        "details": {
            "authority_id": authority_id,
            "authority_signature": authority_signature,
            "timestamp": timestamp,
            "zk_proof": proof.hex(),
            **(state_roots or {}),
        },
    }
    block = Block(
        index=unfinalized_block.index,
        events=[*unfinalized_block.to_event_list(), consensus_event],
        timestamp=timestamp,
        previous_hash=unfinalized_block.previous_hash,
        creator_id=authority_id,
    )
    sign_block(block, authority_id, context.authority_key)
    return block


def _assert_zk_rejected(context: ZKContext, block: Block, verifier: ZKVerifier) -> None:
    before = verifier.get_stats()

    assert context.poa.validate_block(block, context.previous_block) is False

    after = verifier.get_stats()
    assert after["total_verifications"] == before["total_verifications"] + 1
    assert after["failed_verifications"] == before["failed_verifications"] + 1
    assert after["successful_verifications"] == before["successful_verifications"]


# ==========================================================================
# SCENARIO 1: NORMAL OPERATIONS (Happy Path)
# ==========================================================================

@pytest.mark.parametrize("declare_state_roots", [True, False])
def test_full_lifecycle_success(zk_context: ZKContext, declare_state_roots: bool) -> None:
    previous_block = zk_context.previous_block
    unfinalized_block = zk_context.unfinalized_block
    before = zk_context.prover.get_stats()
    proof = zk_context.prover.generate_proof_bytes(
        previous_block.merkle_root, unfinalized_block.merkle_root, unfinalized_block.index
    )
    after = zk_context.prover.get_stats()
    assert after["total_proofs_generated"] == before["total_proofs_generated"] + 1

    state_roots = {
        "previous_state": previous_block.merkle_root,
        "current_state": unfinalized_block.merkle_root,
    }
    block = _signed_proof_block(zk_context, proof, state_roots if declare_state_roots else None)

    assert zk_context.poa.validate_block(block, previous_block) is True
    stats = zk_context.verifier.get_stats()
    assert stats["total_verifications"] == stats["successful_verifications"] == 1


# ==========================================================================
# SCENARIO 2: Mock binding checks.
# NOTE: mock proofs are SHA256(public_inputs) fixtures, not production ZK
# security evidence (production proving/verifying is unimplemented).
# ==========================================================================

def test_mock_rejects_proof_not_bound_to_input(zk_context: ZKContext) -> None:
    proof = zk_context.prover.generate_proof_bytes(
        zk_context.previous_block.merkle_root, "c" * 64, zk_context.unfinalized_block.index
    )
    block = _signed_proof_block(zk_context, proof)

    _assert_zk_rejected(zk_context, block, zk_context.verifier)


def test_mock_rejects_tampered_proof(zk_context: ZKContext) -> None:
    unfinalized_block = zk_context.unfinalized_block
    proof = zk_context.prover.generate_proof_bytes(
        zk_context.previous_block.merkle_root, unfinalized_block.merkle_root, unfinalized_block.index
    )
    corrupted_proof = bytes([proof[0] ^ 0xFF]) + proof[1:]
    block = _signed_proof_block(zk_context, corrupted_proof)

    _assert_zk_rejected(zk_context, block, zk_context.verifier)


def test_mock_rejects_proof_replayed_to_other_index(zk_context: ZKContext) -> None:
    previous_block = zk_context.previous_block
    proof = zk_context.prover.generate_proof_bytes(
        previous_block.merkle_root, zk_context.unfinalized_block.merkle_root, previous_block.index
    )
    block = _signed_proof_block(zk_context, proof)

    _assert_zk_rejected(zk_context, block, zk_context.verifier)


# ==========================================================================
# SCENARIO 3: SYSTEM RESILIENCE (Configuration & Errors)
# ==========================================================================

def test_resilience_missing_keys_in_production(
    zk_context: ZKContext,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    unfinalized_block = zk_context.unfinalized_block
    proof = zk_context.prover.generate_proof_bytes(
        zk_context.previous_block.merkle_root, unfinalized_block.merkle_root, unfinalized_block.index
    )
    block = _signed_proof_block(zk_context, proof)

    monkeypatch.setattr(settings, "ZK_MODE", "production")
    monkeypatch.setattr(settings, "ZK_VERIFICATION_KEY_PATH", str(tmp_path / "missing_key.bin"))
    reset_zk_verifier()
    verifier = get_zk_verifier()

    assert verifier.mode == "production"
    assert verifier.verification_key is None
    assert "Verification key not found" in caplog.text
    _assert_zk_rejected(zk_context, block, verifier)


@pytest.mark.parametrize(("state_field", "declared_root"), [
    ("previous_state", "short"),
    ("previous_state", "a" * 64),
    ("current_state", "b" * 64),
])
def test_resilience_invalid_input_data(
    zk_context: ZKContext,
    state_field: str,
    declared_root: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    previous_block = zk_context.previous_block
    unfinalized_block = zk_context.unfinalized_block
    proof = zk_context.prover.generate_proof_bytes(
        previous_block.merkle_root, unfinalized_block.merkle_root, unfinalized_block.index
    )
    block = _signed_proof_block(zk_context, proof, {state_field: declared_root})

    assert zk_context.poa.validate_block(block, previous_block) is False
    assert "Declared ZK state roots do not match the block Merkle roots" in caplog.text
    assert zk_context.verifier.get_stats()["total_verifications"] == 0


def test_zk_exception_handling(zk_context: ZKContext) -> None:
    """
    Verify that ZKProvingError and ZKVerificationError are raised correctly
    when critical errors occur (e.g. invalid modes).
    """
    # Test 1: ZKProvingError with unknown mode
    original_mode = zk_context.prover.mode
    zk_context.prover.mode = 'invalid_unknown_mode'
    
    with pytest.raises(ZKProvingError) as excinfo:
        zk_context.prover.generate_proof_bytes("a"*64, "b"*64, 1)
    assert "Proof generation failed" in str(excinfo.value)
    
    # Restore prover mode
    zk_context.prover.mode = original_mode
    
    # Test 2: ZKVerificationError with unknown mode
    original_v_mode = zk_context.verifier.mode
    zk_context.verifier.mode = 'invalid_unknown_mode'
    
    with pytest.raises(ZKVerificationError) as excinfo:
        zk_context.verifier.verify(b"dummy_proof", {
            "old_state_root": "a"*64,
            "new_state_root": "b"*64,
            "block_index": 1
        })
    assert "Verification failed" in str(excinfo.value)
    
    # Restore verifier mode
    zk_context.verifier.mode = original_v_mode
