---
title: "Create Sub-Chain"
description: "Step-by-step guide to creating a new Sub-Chain using HierarchyManager and/or API Ledger, recording events, and submitting proofs."
icon: material/source-branch-plus
---

# Create Sub-Chain

## Purpose

Create a Sub-Chain with Python `HierarchyManager` or with REST, then record events and submit proofs. Both ways create a `DomainChain`, which has operation validation, entity endpoints and 2PC support.

## Prerequisites

* Package installed and environment activated per [Getting Started](../getting-started/install.md).
* Can run API server: `python -m hierachain` (default `http://localhost:2661`).


Configure the signing identity, trusted keys and storage using [Quickstart](../getting-started/quickstart.md). The Python example uses a new ledger and registers the entity before starting operations.

## Method 1: Using Python API (HierarchyManager)

```mermaid
flowchart TD
    Start[Start] --> Init[Initialize HierarchyManager]
    Init --> Create{Create Sub-Chain?}
    Create -- Yes --> NewChain[manager.create_sub_chain]
    Create -- No --> LoadChain[Load existing Chain]
    NewChain --> Op[Record event: start_operation]
    LoadChain --> Op
    Op --> Complete[Complete event: complete_operation]
    Complete --> Proof[Submit Proof: submit_proof_to_main_chain]
    Proof --> End[End]
```

```python
from hierachain.hierarchical import HierarchyManager

# 1. Create manager (implicitly initializes Main Chain)
manager = HierarchyManager()

# 2. Create Sub-Chain by domain
ok = manager.create_sub_chain("supply_chain", domain_type="supply_chain")
assert ok, "Sub-chain name already exists?"
chain = manager.get_sub_chain("supply_chain")
assert chain.register_entity("PROD-001", {"batch": "BATCH-001"})
chain.flush_pending_and_finalize(timeout=10.0)

# 3. Record a domain operation/event
assert manager.start_operation(
    sub_chain_name="supply_chain",
    entity_id="PROD-001",
    operation_type="production_start",
    details={"batch": "BATCH-001"}
)
assert manager.complete_operation(
    sub_chain_name="supply_chain",
    entity_id="PROD-001",
    operation_type="production_start",
    result={"status": "ok"}
)

# 4. (Optional) Submit proof to Main Chain
chain.flush_pending_and_finalize(timeout=10.0)
assert manager.submit_proof_to_main_chain("supply_chain")

# 5. Consistency between the chains
print(manager.validate_cross_chain_consistency())
manager.close()
```

Notes: The above methods follow `hierachain/hierarchical/hierarchy_manager/`:

* `create_sub_chain(name, domain_type, metadata=None)` — `chain_ops.py`
* `start_operation(...)`, `complete_operation(...)` — `transaction_ops.py`
* `submit_proof_to_main_chain(sub_chain_name)` — `transaction_ops.py`
* `close()` — `base.py`

## Method 2: Using REST API Ledger

Assuming API server is running at `http://localhost:2661`:

The REST endpoint creates a `DomainChain` whose domain type is the optional `chain_type` query parameter (default `generic`). With authentication enabled, add the `X-API-Key` header to each request; creating a chain needs `chains` and `chains:manage`.

```bash
# 1. Create sub-chain (POST)
curl -X POST "http://localhost:2661/api/ledger/chains/production/create"

# 2. Record event in sub-chain
curl -X POST "http://localhost:2661/api/ledger/chains/production/events" \
  -H "Content-Type: application/json" \
  -d '{
    "entity_id": "PROD-001",
    "event_type": "quality_check",
    "details": {"result": "pass"}
  }'

# 3. Submit proof
curl -X POST "http://localhost:2661/api/ledger/chains/production/submit-proof"

# 4. View sub-chain blocks
curl "http://localhost:2661/api/ledger/chains/production/blocks?limit=5&offset=0"

# 5. Trace by entity
curl "http://localhost:2661/api/ledger/entities/PROD-001/trace?chain_name=production"
```

Reference signatures and status codes: see [Reference: API Ledger](../reference/api-ledger.md).

## Common Errors & Troubleshooting

* 404 `Sub-chain 'X' not found` → Create the sub-chain first before sending events/proofs.
* 500 `Failed to add event/submit proof/...` → Check server logs for details; verify payload is valid per schema.
* Sub-chain not showing in list → try `GET /api/ledger/chains` to verify and see `block_count`.

## Related

* Hierarchical Architecture: [Overview](../architecture/overview.md)
* Hierarchical Module: [Hierarchical](../modules/hierarchical.md)
* API Ledger Reference: [API Ledger](../reference/api-ledger.md)
