"""
Test deterministic behavior of the OrderingService.

The test checks if the OrderingService is deterministic.
It does this by running the service twice with the same data directory.
The first run sends 3 events, each with a delay to force a new block.
The second run recovers from the journal and checks if it produces the same blocks.
If the service is deterministic, it should produce the same blocks.
If the service is not deterministic, it should produce different blocks.
"""

import os
import shutil
import threading

from hierachain.consensus import OrderingNode, OrderingService, OrderingStatus
from hierachain.core.block import Block
from tests.support.clock import FIXED_NOW, ManualClock


def _wait_and_log_blocks(service: OrderingService, phase_label: str) -> list[Block]:
    for _ in range(200):
        if service.blocks_created > 0:
            break
        threading.Event().wait(0.05)
    blocks = service.get_blocks()
    print(f"{phase_label} Blocks Created: {len(blocks)}")
    for b in blocks:
        print(f"  Block {b.index}: {len(b.events)} events, Hash: {b.hash[:8]}")
    return blocks


def test_determinism(manual_clock: ManualClock) -> None:
    data_dir = "data/test_determinism"
    if os.path.exists(data_dir):
        shutil.rmtree(data_dir)
    os.makedirs(data_dir)

    print("=== Phase 1: Original Run ===")
    
    config = {
        "storage_dir": os.path.join(data_dir, "journal"),
        "block_size": 10,
        "batch_timeout": 0.5,
        "worker_threads": 1,
        "db_url": f"sqlite:///{os.path.join(data_dir, 'test.db')}"
    }
    
    node = OrderingNode("node1", "localhost", True, 1.0, OrderingStatus.ACTIVE, FIXED_NOW)
    
    service = OrderingService(config, [node])
    current_block_count: int = 0
    for i in range(3):
        event = {"event": "test", "entity_id": f"e{i}", "timestamp": FIXED_NOW, "val": i}
        service.receive_event(event, "ch1", "org1")
        print(f"Sent event {i}, waiting for block...")
        assert service.force_block_creation(timeout=5.0)
        for _ in range(100):
            if service.blocks_created > current_block_count:
                break
            threading.Event().wait(0.05)
        if service.blocks_created <= current_block_count:
            raise TimeoutError(f"Block not created for event {i}")
        current_block_count = service.blocks_created
        print(f"Block created (Total: {current_block_count})")
    
    blocks_phase1 = _wait_and_log_blocks(service, "Phase 1")
        
    service.shutdown()
    for _ in range(200):
        if service.status == OrderingStatus.SHUTDOWN:
            break
        threading.Event().wait(0.05)
    
    print("\n=== Phase 2: Recovery Run ===")
    
    service2 = OrderingService(config, [node])
        
    blocks_phase2 = _wait_and_log_blocks(service2, "Phase 2")
        
    service2.shutdown()

    # Assertion: same count AND same block hashes after journal recovery
    assert [b.hash for b in blocks_phase1] == [b.hash for b in blocks_phase2], (
        "[FAIL] Determinism check failed: block hashes differ after recovery. "
        f"phase1={[b.hash[:8] for b in blocks_phase1]}, "
        f"phase2={[b.hash[:8] for b in blocks_phase2]}"
    )
    assert len(blocks_phase1) == len(blocks_phase2), (
        "[FAIL] Determinism check failed! "
        f"Original: {len(blocks_phase1)} blocks, "
        f"Recovered: {len(blocks_phase2)} blocks."
    )
    
    print("\n[PASS] Block counts match.")

if __name__ == "__main__":
    test_determinism()
