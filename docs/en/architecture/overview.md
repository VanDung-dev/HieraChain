---
title: "Architecture Overview"
description: "Overview of HieraChain's hierarchical architecture — Main Chain supervises Sub-Chains, event flow, proofs, and invariants."
icon: material/eye
---

# Architecture Overview

## Purpose

The Main Chain records Sub-Chain registrations and proof submissions. Each Sub-Chain keeps its domain events and derives its current entity state from finalized blocks.

## Architecture & Concepts

```mermaid
graph BT
    Main[Main Chain - Supervisor]
    subgraph SubChains [Domain Sub-Chains]
        SC_A[Sub-Chain A - Domain A]
        SC_B[Sub-Chain B - Domain B]
        SC_C[Sub-Chain C - Domain C]
    end

    SC_A -->|Submit Proof| Main
    SC_B -->|Submit Proof| Main
    SC_C -->|Submit Proof| Main
```

* Sub-Chains record domain events, order them into blocks, and keep their own world state.
* The Main Chain records the block hash and proof metadata used to verify each Sub-Chain anchor.
* HierarchyManager handles Sub-Chain creation and registration, proof submission, and other multi-chain tasks.

### Key Components

* `hierachain/hierarchical/main_chain/base.py` handles registrations and proof validation. `hierachain/hierarchical/main_chain/proofs.py` verifies durable read-back and updates the proof index.
* `hierachain/hierarchical/sub_chain/base.py` is the Sub-Chain. It records domain events, orders them into blocks, generates proofs and sends them to the Main Chain.
* `hierachain/hierarchical/hierarchy_manager/base.py` is the HierarchyManager composition root. It coordinates the multi-chain system, manages the Sub-Chain lifecycle, handles automatic proof submission and cross-chain verification; storage wiring, chain lifecycle, bootstrap/recovery, registry state and cross-chain coordination live in sibling mixin modules under `hierarchy_manager/`.
* `hierachain/api/storage/ipfs_client.py` provides off-chain IPFS storage. Large or sensitive business details stay off chain; the ledger event stores `details_cid`, `details_nonce`, optional `details_metadata`, and its normal event fields.
* `hierachain/consensus/ordering/service.py` is the Ordering Service. It orders events before block creation and is initialized by the Sub-Chain.

### Typical Flow

```mermaid
sequenceDiagram
    participant Event as Event Source
    participant Sub as Sub-Chain
    participant Order as Ordering Service
    participant Main as Main Chain

    Event->>Sub: Record event (add_event)
    Sub->>Order: Order events
    Order-->>Sub: Ordered events
    Sub->>Sub: Package Block (finalize_block)
    Sub->>Main: Submit Proof (submit_proof_to_main)
    Main->>Main: Verify & Store Proof
    Main-->>Sub: Acknowledge
```

1. Record event and create block on the Sub-Chain. `SubChain.add_event()` receives the event and passes it through internal ordering. Events are batched into a block and `finalize_block()` runs when conditions are met.
2. Submit proof to the Main Chain. `SubChain.submit_proof_to_main()` uses the latest block hash as `proof_hash` and includes the block's event Merkle root in the proof metadata. It confirms the anchor by reading back the signed Main Chain block from storage.
3. Global reporting. `HierarchyManager.get_system_integrity_report()` combines validation results and statistics from the Main Chain and its Sub-Chains. `get_main_chain_stats()` reports Main Chain statistics.
4. System coordination. `HierarchyManager` handles periodic proof submission with `configure_auto_proof_submission`, plus synchronization and cross-chain consistency checks.

## Related

* Quickstart: [Quickstart](../getting-started/quickstart.md)
* Glossary: [Glossary](../glossary.md)
* Core Module: [Core](../modules/core.md)
