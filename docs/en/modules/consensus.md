---
title: "Consensus Module"
description: "PoA finalization, PoF linking verification and local event ordering."
icon: material/handshake
---

# Consensus module (`hierachain/consensus/*`)

## Scope

This module provides PoA consensus and local event ordering. It also provides the PoF linking layer over PoA nodes, with rotating-leader endorsements added on top of each block's PoA creator signature ([PoF Linking Layer over PoA](../consensus/pof-linking.md)). Issuer-controlled sharing lives in the [hierarchical federation workflow](../consensus/pof.md).

## Components

| Component | Behavior | Reference |
|:----------|:---------|:----------|
| Ordering Service | Journals, queues, certifies and batches local events; signs and persists blocks before queueing them for the consumer | [Ordering](../consensus/ordering.md) |
| PoA | Checks registered authority membership, block signatures and optional timestamp spacing | [PoA](../consensus/poa.md) |
| PoF linking | Checks membership effective at the block height, the scheduled leader and its endorsement; quorum counts distinct valid endorsements over that membership. | [PoF Linking Layer over PoA](../consensus/pof-linking.md) |

Ordering recovery uses a local durable journal. It does not elect a replicated orderer cluster or provide automatic service failover.

## Ordering path

```mermaid
graph TD
    A[Event Submission] --> B[Journal and Queue]
    B --> C[Certification and Batching]
    C --> D[PoA Finalizer]
    D --> E[Sign Header and Persist Block]
    E --> F[Commit Queue]
    F --> G[Sub-Chain Consumer and WorldState]
```

The submission ID acknowledges journal/queue acceptance. The consumer validates and applies the persisted block later; an acceptance response is not block finality.

## Hierarchy configuration

MainChain and Sub-Chains default to PoA. Set `HRC_MAINCHAIN_CONSENSUS` or its fallback `HRC_CONSENSUS_TYPE` for MainChain. PoF can also be selected as a chain's own consensus type through `proof_of_federation`, including through a Sub-Chain's Python `config` and including in production when its startup readiness requirements are met.

Provision a complete signing identity and trusted block keys before creating chains. PoF linking verification also needs a mandatory, unique public key per validator, with membership effective from its configured height. See [PoF Linking Layer over PoA](../consensus/pof-linking.md), [Consensus mechanisms](../workflows/consensus_mechanisms.md) and [Quickstart](../getting-started/quickstart.md).

## Related

* [Hierarchical module](./hierarchical.md)
* [Network](./network.md)
* [Error mitigation](./journal.md)
