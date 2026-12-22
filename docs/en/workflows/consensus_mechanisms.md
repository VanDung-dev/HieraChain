---
title: "Consensus mechanisms"
description: "PoA block production and PoF linking verification in HieraChain."
icon: material/sync
---

# Consensus mechanisms

## Runtime selection

MainChain selects `HRC_MAINCHAIN_CONSENSUS`, falling back to `HRC_CONSENSUS_TYPE`. MainChain and Sub-Chains default to PoA, the internal consensus of each node and chain. Selecting `proof_of_federation` as a chain's own consensus type is also allowed in production when its startup readiness requirements are met ([PoF Linking Layer over PoA](../consensus/pof-linking.md)). The [PoF sharing workflow](../consensus/pof.md) operates over PoA Sub-Chains.

## Implementation comparison

| Aspect | PoA | PoF Linking Layer over PoA |
|--------|-----|-----|
| Hierarchical runtime | Default MainChain/Sub-Chain | Explicit federation selection |
| Finalization signer | Registered authority | Registered validator; validation enforces scheduled leader when rotation is enabled |
| Default interval | 0.0 seconds | 5.0 seconds |
| Timestamp spacing check | At least half of a positive interval | At least 80% of interval (4 seconds by default) |
| Membership | At least one authority | `min_validators=3` for block creation |
| ZK | Shared optional verification | Shared optional verification |

## Ordering and durability

`SubChain.add_event()` journals and queues the event. Ordering batches events, finalizes consensus, signs the block header and saves the block before publishing it to the commit queue. The Sub-Chain consumer validates and applies the committed block without rewriting it. A submission acknowledgement is earlier than finality. Default Sub-Chain ordering uses 50 events and a 1-second batch timeout; this wait is independent of PoA block spacing. A positive PoA `block_interval` adds a separate wait before block creation takes the commit lock, so produced blocks satisfy the validator's half-interval threshold.

The watchdog retries the same signed block before replaying the journal if storage did not confirm the write. The block is published once storage accepts an identical retry. After a shutdown, `OrderingService.start()` reopens storage and the journals, then verifies the full persisted chain before accepting new events. SQL ledger adapters reject age-based cleanup to preserve signed block history and its proofs.

Stopping Ordering interrupts the block-spacing wait and leaves the accepted event in the journal for replay. With durable storage attached, MainChain verifies the saved block before publishing it or removing its pending events. A retry after an unconfirmed write uses the same signed block.

## PoF linking verification

`get_current_leader(index)` uses the sorted validator list and `index % count`. `validate_block()` checks structure, previous-hash linkage, height continuity, timestamp spacing with a maximum gap between block timestamps (3600 seconds by default), the minimum validator count, leader identity, the leader's signature over the reconstructed pre-finalization payload, and the shared optional ZK check. Quorum verification counts distinct valid endorsements with a threshold of `floor(2n/3)+1` over the membership effective at the block height, and the first endorsement must come from the height leader. One invalid endorsement no longer invalidates an otherwise valid quorum; forged endorsements are dropped during collection, and a second endorsement for a different block at the same height is refused. Finalizing without a valid leader/key/quorum pathway raises an error instead of producing an unsigned block. Endorsement signatures use a versioned message format, while verification still accepts legacy-format signatures for historical blocks. No automatic leader failover is implemented by this class.

Register a valid Ed25519 public key for every validator. The key is mandatory and must be unique per federation; membership changes apply from an explicit height and do not rewrite earlier heights. See [PoF Linking Layer over PoA](../consensus/pof-linking.md) for selector and validator configuration.

## ZK boundary

`HRC_ENABLE_ZK_PROOFS=false` disables the shared ZK check. If enabled, missing-proof handling also depends on `HRC_ZK_REQUIRED_MAINCHAIN`. The PoF linking verifier uses the same ZK settings. Mock proofs are forgeable development fixtures; `production` proving/verifying is unimplemented. Signed blocks and Merkle anchors remain separate integrity mechanisms.

## Configuration

```dotenv
HRC_MAINCHAIN_CONSENSUS=proof_of_authority
HRC_BLOCK_INTERVAL=0.0
HRC_ENABLE_ZK_PROOFS=false
HRC_ZK_REQUIRED_MAINCHAIN=false
```

The PoF linking implementation defaults to a 5-second `block_interval` on its instance. `HRC_BLOCK_INTERVAL` controls PoA spacing.

## Related

* [PoA](../consensus/poa.md) · [PoF sharing](../consensus/pof.md) · [PoF Linking Layer over PoA](../consensus/pof-linking.md)
* [Event submission](event-submission.md) · [Proof anchoring](proof-anchoring.md)
