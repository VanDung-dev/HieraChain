---
title: "Consensus Module"
description: "PoA finalization, legacy PoF block verification and local event ordering."
icon: material/handshake
---

# Consensus module (`hierachain/consensus/*`)

## Scope

This module provides PoA consensus and local event ordering. It also retains the legacy rotating-leader PoF block implementation. Issuer-controlled sharing lives in the [hierarchical federation workflow](../consensus/pof.md).

## Components

| Component | Behavior | Reference |
|:----------|:---------|:----------|
| Ordering Service | Journals, queues, certifies and batches local events; signs and persists blocks before queueing them for the consumer | [Ordering](../consensus/ordering.md) |
| PoA | Checks registered authority membership, block signatures and optional timestamp spacing | [PoA](../consensus/poa.md) |
| Legacy PoF | Checks membership, the scheduled leader and its signature. Quorum verification is a separate helper. | [Legacy block verification](../workflows/consensus_mechanisms.md) |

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

MainChain and Sub-Chains default to PoA. Set `HRC_MAINCHAIN_CONSENSUS` or its fallback `HRC_CONSENSUS_TYPE` for MainChain. Development and testing can select the legacy `proof_of_federation` implementation, including through a Sub-Chain's Python `config`.

Provision a complete signing identity and trusted block keys before creating chains. Legacy PoF verification also needs matching validator membership and public keys. See [Consensus mechanisms](../workflows/consensus_mechanisms.md) and [Quickstart](../getting-started/quickstart.md).

## Related

* [Hierarchical module](./hierarchical.md)
* [Network](./network.md)
* [Error mitigation](./error-mitigation.md)
