---
title: "Consensus mechanisms"
description: "PoA block production and legacy PoF block verification in HieraChain."
icon: material/sync
---

# Consensus mechanisms

## Runtime selection

MainChain selects `HRC_MAINCHAIN_CONSENSUS`, falling back to `HRC_CONSENSUS_TYPE`. MainChain and Sub-Chains default to PoA. The legacy `proof_of_federation` block selector is available in development and testing. The [PoF sharing workflow](../consensus/pof.md) operates over PoA Sub-Chains.

## Implementation comparison

| Aspect | PoA | Legacy PoF block consensus |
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

## Legacy PoF block verification

`get_current_leader(index)` uses the sorted validator list and `index % count`. `validate_block()` checks structure, timestamp spacing, leader identity, the leader's signature over the reconstructed pre-finalization payload, and the shared optional ZK check. Despite its name, `_verify_block_quorum()` checks a single leader signature. `verify_quorum_signatures()` separately verifies distinct validator signatures with a default threshold of `floor(2n/3)+1`; ordinary block finalization/validation does not collect or enforce that quorum. No automatic leader failover is implemented by this class.

Register real validator public keys. If a caller omits `public_key` in `add_validator()`, the class generates a key unrelated to that remote validator; this is unsuitable for network provisioning.

## ZK boundary

`HRC_ENABLE_ZK_PROOFS=false` disables the shared ZK check. If enabled, missing-proof handling also depends on `HRC_ZK_REQUIRED_MAINCHAIN`. The legacy PoF block verifier uses the same ZK settings. Mock proofs are forgeable development fixtures; `production` proving/verifying is unimplemented. Signed blocks and Merkle anchors remain separate integrity mechanisms.

## Configuration

```dotenv
HRC_MAINCHAIN_CONSENSUS=proof_of_authority
HRC_BLOCK_INTERVAL=0.0
HRC_ENABLE_ZK_PROOFS=false
HRC_ZK_REQUIRED_MAINCHAIN=false
```

The legacy PoF class defaults to a 5-second `block_interval` on its instance. `HRC_BLOCK_INTERVAL` controls PoA spacing.

## Related

* [PoA](../consensus/poa.md) · [PoF](../consensus/pof.md)
* [Event submission](event-submission.md) · [Proof anchoring](proof-anchoring.md)
