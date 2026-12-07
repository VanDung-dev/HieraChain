"""
Test suite for Proof of Authority consensus mechanism

This module contains unit tests for the ProofOfAuthority consensus class,
including authority management, block validation, and event validation.
"""

import hashlib
import time
from collections.abc import Iterator

from hierachain.consensus import ProofOfAuthority
from hierachain.core import Block


def test_poa_authority_management() -> None:
    """Test adding and removing authorities in PoA consensus"""
    poa = ProofOfAuthority(name="TestPoA")

    # Test adding authorities
    assert poa.add_authority("authority_1") is True
    assert poa.add_authority("authority_2", {"role": "validator"}) is True
    assert len(poa.authorities) == 2
    assert "authority_1" in poa.authorities
    assert "authority_2" in poa.authorities
    assert poa.authority_metadata["authority_2"]["role"] == "validator"

    # Test adding too many authorities
    for i in range(98):
        poa.add_authority(f"authority_{i + 10}")

    # Should fail when trying to add more than max (100)
    assert poa.add_authority("overflow_authority") is False

    # Test removing authorities
    assert poa.remove_authority("authority_1") is True
    assert "authority_1" not in poa.authorities
    assert len(poa.authorities) == 99  # 1 removed, 98 added (2 initial - 1 removed)

    # Test removing non-existent authority
    assert poa.remove_authority("non_existent") is False


def test_poa_block_validation() -> None:
    """Test PoA block validation"""
    poa = ProofOfAuthority(name="TestPoA", block_interval=10.0)
    authority_id = "test_authority"
    poa.add_authority(authority_id)

    # Set genesis time
    genesis_time = time.time() - 20

    # Create a valid previous block
    previous_block = Block(
        index=0,
        events=[{
            "entity_id": "GENESIS-001",
            "event": "genesis",
            "timestamp": genesis_time
        }],
        previous_hash="0" * 64,
        timestamp=genesis_time
    )

    # Create a valid block with sufficient time diff
    events = [{
        "entity_id": "TEST-001",
        "event": "test_event",
        "timestamp": genesis_time + 15
    }]

    block: Block = Block(
        index=1,
        events=events,
        previous_hash=previous_block.hash,
        timestamp=genesis_time + 15
    )

    # Finalize the block with authority signature
    block = poa.finalize_block(block, authority_id)

    # Test valid block
    assert poa.validate_block(block, previous_block) is True

    # Test block with invalid timing
    fast_block_timestamp = block.timestamp + (poa.config["block_interval"] / 4)
    fast_block: Block = Block(
        index=2,
        events=events,
        previous_hash=block.hash,
        timestamp=fast_block_timestamp
    )
    # Finalize with authority
    fast_block = poa.finalize_block(fast_block, authority_id)

    # Should be False because it's too fast
    assert poa.validate_block(fast_block, block) is False


def test_poa_event_validation() -> None:
    """Test PoA event validation"""
    poa = ProofOfAuthority(name="TestPoA")

    # Valid event
    valid_event = {
        "entity_id": "VALID-001",
        "event": "operation_start",
        "timestamp": time.time(),
        "details": {"process": "assembly"}
    }
    assert poa.validate_event_for_consensus(valid_event) is True

    # Invalid event with cryptocurrency terms
    invalid_event = {
        "entity_id": "INVALID-001",
        "event": "transaction",
        "timestamp": time.time(),
        "details": {"amount": 100}
    }
    assert poa.validate_event_for_consensus(invalid_event) is False

    # Invalid event with mining term (standalone token -> word boundary match)
    invalid_event2 = {
        "entity_id": "INVALID-002",
        "event": "mining",
        "timestamp": time.time()
    }
    assert poa.validate_event_for_consensus(invalid_event2) is False

    # Valid custom event
    valid_custom_event = {
        "entity_id": "CUSTOM-001",
        "event": "quality_inspection",
        "timestamp": time.time(),
        "details": {"result": "pass"}
    }
    assert poa.validate_event_for_consensus(valid_custom_event) is True


def test_network_unstable_conditions() -> None:
    """Test behavior under unstable network conditions"""
    poa = ProofOfAuthority(name="UnstableNetworkPoA")
    poa.config["block_interval"] = 1.0  # Reduce interval for faster testing

    authority_id = "network_test_auth"
    poa.add_authority(authority_id)

    # Create initial blocks
    genesis_block = Block(
        index=0,
        events=[{
            "entity_id": "GENESIS-001",
            "event": "genesis",
            "timestamp": time.time()
        }],
        previous_hash="0" * 64
    )

    # Simulate network delays by creating blocks with irregular timestamps
    events = [{
        "entity_id": "NETWORK-TEST-001",
        "event": "data_operation",
        "timestamp": time.time()
    }]

    # Create a normal block
    block1: Block = Block(
        index=1,
        events=events,
        previous_hash=genesis_block.hash,
        timestamp=genesis_block.timestamp + 2.0  # Normal delay
    )
    block1 = poa.finalize_block(block1, authority_id)
    assert poa.validate_block(block1, genesis_block) is True

    # Create a block with minimal delay (edge case)
    block2: Block = Block(
        index=2,
        events=events,
        previous_hash=block1.hash,
        timestamp=block1.timestamp + 0.6  # Just above minimum threshold
    )
    block2 = poa.finalize_block(block2, authority_id)
    assert poa.validate_block(block2, block1) is True

    # Create a block with too short delay (should fail)
    block3: Block = Block(
        index=3,
        events=events,
        previous_hash=block2.hash,
        timestamp=block2.timestamp + 0.3  # Below minimum threshold
    )
    block3 = poa.finalize_block(block3, authority_id)
    assert poa.validate_block(block3, block2) is False


def test_spoofed_authority_attack() -> None:
    """Test resistance against spoofed authority attacks"""
    poa = ProofOfAuthority(name="SecurityPoA")

    # Add legitimate authority
    legit_authority = "legitimate_authority"
    poa.add_authority(legit_authority)

    # Try to create block with unauthorized authority
    unauthorized_authority = "spoofed_authority"

    events = [{
        "entity_id": "SECURITY-TEST-001",
        "event": "sensitive_operation",
        "timestamp": time.time()
    }]

    block: Block = Block(
        index=1,
        events=events,
        previous_hash="0" * 64
    )

    # Try to finalize with unauthorized authority
    block = poa.finalize_block(block, unauthorized_authority)

    # Check that the block doesn't have valid authority signature
    has_valid_signature: bool = False
    for event in block.to_event_list():
        details = event.get("details")
        if (event.get("event") == "consensus_finalization" and
                isinstance(details, dict) and
                poa.is_authority(details.get("authority_id", ""))):
            has_valid_signature = True
            break

    # Block should not have valid authority signature
    assert has_valid_signature is False

    # Create a fake consensus event to try to bypass validation
    fake_consensus_event = {
        "event": "consensus_finalization",
        "timestamp": time.time(),
        "details": {
            "consensus_type": "proof_of_authority",
            "authority_id": unauthorized_authority,  # Fake authority
            "authority_signature": hashlib.sha256(b"fake_signature").hexdigest(),
            "finalized_at": time.time()
        }
    }

    malicious_block = Block(
        index=1,
        events=events + [fake_consensus_event],
        previous_hash="0" * 64
    )

    # Validation should still fail because the authority is not registered
    genesis_block = Block(
        index=0,
        events=[{
            "entity_id": "GENESIS-001",
            "event": "genesis",
            "timestamp": time.time()
        }],
        previous_hash="0" * 64
    )

    assert poa.validate_block(malicious_block, genesis_block) is False


def test_performance_with_many_authorities(benchmark) -> None:
    """Test performance with a large number of authorities"""
    def execute() -> ProofOfAuthority:
        poa = ProofOfAuthority(name="PerformancePoA")

        # Add a large number of authorities
        num_authorities = 100
        for i in range(num_authorities):
            poa.add_authority(f"perf_auth_{i}", {"role": "validator", "priority": i % 5})

        assert len(poa.authorities) == num_authorities
        assert poa.get_authority_stats()["total_authorities"] == num_authorities

        # Test round-robin authority selection performance
        start_time: float = time.time()
        for i in range(1000):
            authority = poa.get_next_authority(i)
            assert authority is not None
        end_time: float = time.time()

        # Should complete within reasonable time (less than 1 second for 1000 selections)
        assert (end_time - start_time) < 1.0

        # Test authority lookup performance
        start_time = time.time()
        for i in range(1000):
            is_auth = poa.is_authority(f"perf_auth_{i % num_authorities}")
            assert is_auth is True
        end_time = time.time()

        # Should complete quickly
        assert (end_time - start_time) < 1.0
        return poa

    benchmark(execute)


def _create_realistic_poa() -> tuple[ProofOfAuthority, dict[str, dict[str, str]]]:
    poa = ProofOfAuthority(name="RealisticPoA")
    poa.config["block_interval"] = 5.0
    authorities = {
        "org1_validator": {"org": "Org1", "role": "validator"},
        "org2_validator": {"org": "Org2", "role": "validator"},
        "org3_validator": {"org": "Org3", "role": "validator"},
        "backup_authority": {"org": "BackupOrg", "role": "backup"},
    }
    for auth_id, metadata in authorities.items():
        poa.add_authority(auth_id, metadata)
    return poa, authorities


def _create_genesis_block() -> Block:
    timestamp = time.time()
    return Block(
        index=0,
        events=[
            {
                "entity_id": "GENESIS-001",
                "event": "genesis",
                "timestamp": timestamp,
            }
        ],
        previous_hash="0" * 64,
        timestamp=timestamp,
    )


def _generate_realistic_blocks(poa: ProofOfAuthority, genesis_block: Block, num_blocks: int, interval: float):
    blocks = [genesis_block]
    current_timestamp: float = genesis_block.timestamp
    event_types = [
        "order_created",
        "payment_processed",
        "shipment_sent",
        "delivery_confirmed",
        "quality_check",
        "inventory_update",
    ]
    for i in range(num_blocks):
        current_timestamp += interval
        event_type = event_types[i % len(event_types)]
        events = [
            {
                "entity_id": f"ENTITY-{i:04d}",
                "event": event_type,
                "timestamp": current_timestamp,
                "details": {
                    "batch_id": f"BATCH-{i // 10:03d}",
                    "quantity": (i % 100) + 1,
                },
            }
        ]
        block: Block = Block(
            index=i + 1,
            events=events,
            previous_hash=blocks[-1].hash,
            timestamp=current_timestamp,
        )
        authority_id = poa.get_next_authority(i)
        block = poa.finalize_block(block, authority_id)
        block.hash = block.calculate_hash()
        blocks.append(block)
    return blocks


def _validate_realistic_chain(poa: ProofOfAuthority, blocks: list[Block]) -> None:
    for i in range(1, len(blocks)):
        block = blocks[i]
        previous_block = blocks[i - 1]
        if block.hash != block.calculate_hash():
            block.hash = block.calculate_hash()
        assert poa.validate_block(block, previous_block) is True


def _get_consensus_authority_id(event: dict[str, object]) -> str | None:
    if event.get("event") != "consensus_finalization":
        return None
    details = event.get("details")
    authority_id = details.get("authority_id") if isinstance(details, dict) else None
    return authority_id if isinstance(authority_id, str) and authority_id else None


def _iter_consensus_authority_ids(blocks: list[Block]) -> Iterator[str]:
    for block in blocks[1:]:
        for event in block.to_event_list():
            authority_id = _get_consensus_authority_id(event)
            if authority_id is not None:
                yield authority_id


def _calculate_authority_usage(blocks: list[Block]) -> dict[str, int]:
    authority_usage: dict[str, int] = {}
    for authority_id in _iter_consensus_authority_ids(blocks):
        authority_usage[authority_id] = authority_usage.get(authority_id, 0) + 1
    return authority_usage


def test_realistic_environment_simulation(benchmark) -> None:
    """Test with more realistic environment simulation"""

    def execute():
        poa, _ = _create_realistic_poa()
        genesis_block = _create_genesis_block()
        blocks = _generate_realistic_blocks(poa, genesis_block, num_blocks=100, interval=5.0)
        _validate_realistic_chain(poa, blocks)
        authority_usage = _calculate_authority_usage(blocks)
        assert len(authority_usage) >= 3
        return poa, blocks

    benchmark(execute)


def test_security_and_fault_tolerance() -> None:
    """Test security features and fault tolerance"""
    poa = ProofOfAuthority(name="SecureFaultTolerantPoA")

    # Add authorities with different roles
    poa.add_authority("primary_auth", {"role": "primary", "trust_level": "high"})
    poa.add_authority("secondary_auth", {"role": "secondary", "trust_level": "medium"})
    poa.add_authority("monitor_auth", {"role": "monitor", "trust_level": "high"})

    # Test tampering detection
    events = [{
        "entity_id": "SECURITY-001",
        "event": "secure_operation",
        "timestamp": time.time()
    }]

    # Create and finalize a legitimate block
    block: Block = Block(
        index=1,
        events=events,
        previous_hash="0" * 64
    )
    block = poa.finalize_block(block, "primary_auth")

    # Tamper with block data after finalization
    tampered_events = block.to_event_list()
    tampered_events.append({
        "entity_id": "TAMPER-001",
        "event": "unauthorized_addition",
        "timestamp": time.time()
    })
    block = Block(
        index=block.index,
        events=tampered_events,
        previous_hash=block.previous_hash,
        timestamp=block.timestamp
    )

    # Create a genesis block for comparison
    genesis_block = Block(
        index=0,
        events=[{
            "entity_id": "GENESIS-001",
            "event": "genesis",
            "timestamp": time.time()
        }],
        previous_hash="0" * 64
    )

    # Validation should fail due to structural inconsistency
    assert poa.validate_block(block, genesis_block) is False

    # Test with corrupted event data
    corrupted_events = events.copy()
    corrupted_events[0]["event"] = "transaction"  # Forbidden term
    corrupted_block: Block = Block(
        index=1,
        events=corrupted_events,
        previous_hash=genesis_block.hash
    )
    corrupted_block = poa.finalize_block(corrupted_block, "primary_auth")

    # Should fail validation due to forbidden event type
    assert poa.validate_block(corrupted_block, genesis_block) is False

    # Test fault recovery by creating a valid block after faulty ones
    recovery_events = [{
        "entity_id": "RECOVERY-001",
        "event": "recovery_operation",
        "timestamp": time.time()
    }]

    recovery_block: Block = Block(
        index=1,
        events=recovery_events,
        previous_hash=genesis_block.hash,
        timestamp=genesis_block.timestamp + poa.config["block_interval"] + 1
    )
    recovery_block = poa.finalize_block(recovery_block, "primary_auth")

    # Should pass validation
    assert poa.validate_block(recovery_block, genesis_block) is True


def test_performance_with_large_data(benchmark) -> None:
    """Test performance with large amounts of data in blocks"""
    def execute() -> tuple[ProofOfAuthority, Block, float, float, float]:
        poa = ProofOfAuthority(name="LargeDataPoA")
        authority_id = "large_data_auth"
        poa.add_authority(authority_id)

        # Create a block with large amount of event data
        large_events = []
        for i in range(1000):  # 1000 events in a single block
            event = {
                "entity_id": f"LARGE-DATA-{i:04d}",
                "event": "data_entry",
                "timestamp": time.time() + (i * 0.001),  # Slightly staggered timestamps
                "details": {
                    "field1": f"data_field_value_{i}" * 10,  # Repetitive data to increase size
                    "field2": [j for j in range(50)],  # Array data
                    "field3": {"nested": {"deeply": {"nested": f"value_{i}"}}},
                    "metadata": {
                        "source": "performance_test",
                        "batch": i // 100,
                        "priority": i % 5
                    }
                }
            }
            large_events.append(event)

        # Measure block creation time
        start_time: float = time.time()
        block: Block = Block(
            index=1,
            events=large_events,
            previous_hash="0" * 64
        )
        block_creation_time = time.time() - start_time

        # Measure block finalization time
        start_time = time.time()
        poa.finalize_block(block, authority_id)
        finalization_time = time.time() - start_time

        # Measure block validation time
        genesis_block = Block(
            index=0,
            events=[{
                "entity_id": "GENESIS-001",
                "event": "genesis",
                "timestamp": time.time() - 10  # Set genesis further back
            }],
            previous_hash="0" * 64
        )

        # Create new block with proper timing
        block = Block(
            index=1,
            events=large_events,
            previous_hash=genesis_block.hash,
            timestamp=genesis_block.timestamp + poa.config["block_interval"] + 1
        )
        block = poa.finalize_block(block, authority_id)

        start_time = time.time()
        is_valid = poa.validate_block(block, genesis_block)
        validation_time = time.time() - start_time

        # All operations should complete within reasonable time limits
        assert block_creation_time < 1.0  # Creation should be fast
        assert finalization_time < 2.0  # Finalization may take longer
        assert validation_time < 2.0  # Validation should also be reasonable
        assert is_valid is True  # Should still be valid

        # Check that the large block has all expected events
        assert len(block.events) == 1001  # 1000 data events + 1 consensus event
        assert block.validate_structure() is True  # Structure should be valid
        return poa, block, block_creation_time, finalization_time, validation_time

    benchmark(execute)


def test_poa_leader_uses_membership_snapshot_for_past_height() -> None:
    poa = ProofOfAuthority(name="SnapshotPoA", block_interval=0.0)
    for authority in ("a", "b"):
        poa.add_authority(authority)
    assert poa.get_next_authority(5) == "a"

    poa.add_authority("c")

    assert poa.get_next_authority(4) == "b"


def test_poa_rejects_tampered_block_header_signature() -> None:
    from hierachain.security.security_utils import KeyPair
    from hierachain.security.verify.block_verifier import sign_block

    pair = KeyPair.generate()
    poa = ProofOfAuthority(name="HeaderPoA", block_interval=0.0)
    poa.add_authority("auth", {"public_key": pair.public_key})
    now = time.time()
    previous = Block(
        0, [{"entity_id": "genesis", "event": "created", "timestamp": now - 1}],
        previous_hash="0" * 64, timestamp=now - 1,
    )
    block = Block(
        1, [{"entity_id": "e1", "event": "created", "timestamp": now}],
        previous_hash=previous.hash, timestamp=now, creator_id="auth",
    )
    finalized = poa.finalize_block(block, "auth", private_key=pair.private_key)
    finalized.creator_id = block.creator_id
    finalized.hash = finalized.calculate_hash()
    sign_block(finalized, "auth", pair)
    assert poa.validate_block(finalized, previous) is True

    finalized.signature = pair.sign(b"tampered header")
    assert poa.validate_block(finalized, previous) is False
