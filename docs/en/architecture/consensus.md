---
title: "Consensus & Ordering"
description: "PoA block finalization, PoF linking verification and local ordering in HieraChain."
icon: material/sync
---

# Consensus and ordering

## Purpose

This page describes the consensus mechanisms and the Ordering Service that HieraChain uses to keep blocks and events ordered, intact and verifiable.

## Architecture and concepts

* Base consensus: `hierachain/consensus/base_consensus.py` defines the block interface used by PoA and the PoF linking verifier.
* Proof of Authority (PoA): `hierachain/consensus/proof_of_authority.py` is the internal consensus of each node and chain, covering local block creation, ordering and creator signing under the node's own authority identity.
* PoF Linking Layer over PoA: `hierachain/consensus/proof_of_federation.py` links PoA nodes by verifying the scheduled leader and its endorsement over the pre-finalization block, added on top of the block's PoA creator signature ([PoF Linking Layer over PoA](../consensus/pof-linking.md)). [PoF sharing](../consensus/pof.md) uses a separate issuer channel over PoA Sub-Chains.
* Ordering Service: `hierachain/consensus/ordering/` orders events before block creation and is built from several components (Processor, Certifier, BlockBuilder).

### Typical flow

```mermaid
sequenceDiagram
    participant SC as Sub-Chain
    participant OS as Ordering Service
    participant C as PoA Finalizer
    participant MC as Main Chain

    SC->>OS: 1. Submit Event
    OS->>OS: Queue & Batch
    OS->>OS: 2. Build block and assign index/link
    OS->>C: Finalize block
    C-->>OS: Finalized block
    OS->>OS: Sign header, persist and enqueue
    SC->>OS: get_next_block()
    OS-->>SC: Persisted block
    SC->>SC: 3. Validate/add unchanged block and update state
    SC->>MC: 4. Submit proof (Sub-Chain block hash)
    MC-->>SC: Acknowledge
```

1. A Sub-Chain receives an event and pushes it to the Ordering Service queue.
2. The Ordering Service batches events by size and time thresholds, creates a block, runs its configured consensus finalizer, signs the header and persists the block before queueing it.
3. The Sub-Chain consumer validates and applies the stored block with its original index, hash and signature. Production uses PoA.
4. If Main Chain anchoring is enabled, the Sub-Chain sends a proof containing the latest Sub-Chain block hash to the Main Chain for recording.

## Configuration

Variables in `hierachain/config/settings.py`:

* `HRC_MAINCHAIN_CONSENSUS` selects MainChain consensus and falls back to `HRC_CONSENSUS_TYPE`. `proof_of_authority` is the default. The per-chain `proof_of_federation` selector for a chain's own consensus type is also accepted, including in production when its startup readiness requirements are met ([PoF Linking Layer over PoA](../consensus/pof-linking.md)).
* `HRC_BLOCK_INTERVAL` sets additional PoA block spacing. The PoF linking implementation keeps its own instance configuration.

Environment example:

```dotenv
HRC_CONSENSUS_TYPE=proof_of_authority
HRC_ZK_REQUIRED_MAINCHAIN=false
```

## Features and limitations

* PoA trusts registered authorities. Throughput depends on batching, journal synchronization and storage.
* PoF linking verification requires matching validator membership and public keys for the block height. The normal block path verifies the leader endorsement added on top of the PoA creator signature; quorum checks use the membership effective at that height. See [PoF Linking Layer over PoA](../consensus/pof-linking.md).
* Ordering keeps event order and batching stable before a block is finalized.

## Related

* Architecture Overview: [Overview](overview.md)
* Hierarchical module: [Hierarchical](../modules/hierarchical.md)
* Data Models: [Data Models](../reference/data-models.md)
* Config: [Config](../reference/config.md)
