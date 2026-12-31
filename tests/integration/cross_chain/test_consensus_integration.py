"""
Tests for consensus integration in the hierarchical chain. (PoA/PoF)

This includes:
- Testing the finalization process in SubChain.
- Ensuring that blocks without proper consensus finalization are rejected.
- Testing tampering detection in the consensus process.
"""

from collections.abc import Iterator

import pytest

from hierachain.core import Block
from hierachain.hierarchical import MainChain, SubChain
from tests.support.clock import FIXED_NOW

pytestmark = pytest.mark.usefixtures("isolated_chain_storage")


@pytest.fixture
def sub_chain(request: pytest.FixtureRequest) -> Iterator[SubChain]:
    chain = SubChain(request.node.name, "testing")
    chain.consensus.config["block_interval"] = 0
    try:
        yield chain
    finally:
        chain.shutdown()


def _build_valid_event_block(chain: SubChain) -> Block:
    latest_block = chain.get_latest_block()
    block = Block(
        index=latest_block.index + 1,
        events=[{"entity_id": "ENTITY-1", "event": "valid_event", "timestamp": FIXED_NOW}],
        previous_hash=latest_block.hash,
    )
    block.creator_id = chain.node_identity.node_id
    block.hash = block.calculate_hash()
    return block


def test_unfinalized_block_rejection() -> None:
    """
    Test that a block without proper consensus finalization (signature)
    is rejected by is_valid_new_block.
    """
    chain = MainChain("TestChain_Consensus")
    chain.consensus.config["block_interval"] = 0

    latest_block = chain.get_latest_block()
    new_index = latest_block.index + 1
    previous_hash = latest_block.hash

    # Create a basic block
    fake_block = Block(
        index=new_index,
        events=[{"entity_id": "ENTITY-1", "event": "fake_event", "timestamp": FIXED_NOW}],
        previous_hash=previous_hash
    )
    fake_block.calculate_hash()
    chain._sign_block(fake_block)

    # Verify rejection
    assert chain.is_valid_new_block(fake_block) is False, "MainChain should reject unfinalized block"

def test_sub_chain_consensus_flow(sub_chain: SubChain) -> None:
    """
    Test the full flow of creating and finalizing a block in SubChain
    with consensus integration.
    """
    # Add some operations
    sub_chain.start_operation("ENTITY-1", "test_op")
    sub_chain.complete_operation("ENTITY-1", "test_op", {"result": "success"})

    # This calls finalize_sub_chain_block -> consensus.finalize_block -> add_block
    finalized_block_info = sub_chain.flush_pending_and_finalize()

    assert finalized_block_info is not None

    # Get the actual added block
    latest_block = sub_chain.get_latest_block()

    # Verify it has consensus event
    events = latest_block.to_event_list()
    consensus_events = [e for e in events if e.get("event") == "consensus_finalization"]
    assert len(consensus_events) == 1

    consensus_data = consensus_events[0]["details"]
    assert isinstance(consensus_data, dict)

    # Check for signature
    assert "authority_signature" in consensus_data
    assert "authority_id" in consensus_data
    assert consensus_data["consensus_type"] == "proof_of_authority"

def test_signature_tampering_detection(sub_chain: SubChain) -> None:
    """
    Test that tampering with a finalized block's signature
    causes it to be rejected.
    """
    chain = sub_chain

    # 1. Create raw block
    block = _build_valid_event_block(chain)

    # 2. Finalize it properly
    finalized_block = chain._finalize_ordered_block(block, chain.get_latest_block())
    chain._sign_block(finalized_block)

    # Verify it IS valid initially
    assert chain.is_valid_new_block(finalized_block) is True

    # 3. Tamper with signature
    events = finalized_block.to_event_list()
    original_details = next(e["details"] for e in events if e.get("event") == "consensus_finalization")
    assert isinstance(original_details, dict)
    original_signature = original_details["authority_signature"]
    for e in events:
        if e.get("event") == "consensus_finalization":
            details: object = e["details"]
            assert isinstance(details, dict)
            e["details"] = {**details, "authority_signature": "tampered_signature"}

    # Recreate block with tampered events
    tampered_block = Block(
        index=finalized_block.index,
        events=events,
        previous_hash=finalized_block.previous_hash,
        timestamp=finalized_block.timestamp,
        nonce=finalized_block.nonce
    )
    tampered_block.calculate_hash()
    chain._sign_block(tampered_block)
    assert chain.is_valid_new_block(tampered_block) is False, "Chain should reject a tampered authority signature"

    # 4. Verify rejection
    # Tamper ID to unauthorized one
    for e in events:
        if e.get("event") == "consensus_finalization":
            details = e["details"]
            assert isinstance(details, dict)
            details["authority_signature"] = original_signature
            details["authority_id"] = "unauthorized_node"

    tampered_id_block = Block(
        index=finalized_block.index,
        events=events,
        previous_hash=finalized_block.previous_hash,
        timestamp=finalized_block.timestamp
    )
    chain._sign_block(tampered_id_block)

    assert chain.is_valid_new_block(tampered_id_block) is False, "Chain should reject block from unauthorized signer"

def test_content_tampering_detection(sub_chain: SubChain) -> None:
    """
    Test that tampering with block content (hash) invalidates the signature verification.
    """
    chain = sub_chain

    block = _build_valid_event_block(chain)

    # Finalize
    finalized_block = chain._finalize_ordered_block(block, chain.get_latest_block())
    chain._sign_block(finalized_block)
    assert chain.is_valid_new_block(finalized_block) is True

    # Let's change the Hash but keep signature.
    finalized_block.hash = "0000000000000000000000000000000000000000000000000000000000000000"

    # This might fail Base Validation (hash mismatch) OR Consensus (signature mismatch).
    assert chain.is_valid_new_block(finalized_block) is False
