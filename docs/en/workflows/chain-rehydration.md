---
title: "Chain Rehydration"
description: "Syncing and rehydrating the active in-memory ledger state from persistent database backends upon restart."
icon: material/water
---

# Chain rehydration

## Overview

`SubChain.sync_chain()` rebuilds the local ledger from blocks supplied by its ordering service. Startup runs this synchronization before registering the chain or starting the commit consumer. It does not run periodically; applications that call `sync_chain()` later must coordinate with active writers.

The orderer supplies its bootstrap block list once. After that, synchronization reads all blocks through `storage_handler.get_blocks_from_db(start_index=0)`. It compares the local tip with the last supplied block before deciding whether to rebuild. It does not fetch only the missing delta.

## Flow diagram

```mermaid
sequenceDiagram
    participant SC as SubChain
    participant OS as OrderingService
    participant DB as Storage handler
    SC->>OS: take_bootstrap_blocks()
    alt Bootstrap already consumed
        SC->>DB: get_blocks_from_db(start_index=0)
        DB-->>SC: All stored blocks
    else Bootstrap available
        OS-->>SC: Bootstrap blocks
    end
    SC->>SC: Compare local state at the supplied tip index with supplied hash
    opt Rebuild required
        SC->>SC: Lock, clear chain and WorldState
        SC->>SC: Append all supplied blocks and apply WorldState
        SC->>SC: Blockchain._rebuild_event_indexes()
        SC->>SC: Validate rebuilt chain
    end
    SC->>SC: Reconcile commit queue against local index/hash
```

## Comparison and rebuild

| State | Behavior |
|:------|:---------|
| No supplied blocks | Rehydration returns without clearing the local chain |
| Local tip behind supplied tip | Rebuild from the complete supplied block list |
| Same index and same hash | Keep the local chain |
| Same index with different hash | Rebuild from supplied blocks |
| Local index ahead, local block at the supplied tip index matches the supplied hash | Keep the local chain and its extra blocks |
| Local index ahead, block missing or hash different at the supplied tip index | Log divergence and rebuild from supplied blocks |

`_apply_rehydrated_blocks()` holds the chain lock while clearing and rebuilding the chain, WorldState and event indexes. It then calls `is_chain_valid()` and raises `ValueError` if validation fails. It does not reset an active orderer's block counters.

Startup reconciliation drops queued blocks whose index and hash already match the rebuilt chain. Blocks absent from the chain remain queued. A queued block with a conflicting hash is retained and causes `ValueError`, preventing startup from accepting conflicting history.

## Chain kind and projection state

Persisted sub-chains carry a chain kind (`sub` or `domain`). Startup restores a persisted domain chain as `DomainChain`; a legacy `sub` row is upgraded only when an unresolved 2PC record names that chain.

`WorldState.apply_block()` deduplicates by `(index, hash)`, and `clear()` resets that set. Reapplying an already ingested block during recovery therefore does not double-count entity events. Committed event IDs are also removed from the SubChain shadow `pending_events` list, which is capped at 1000 entries; the ordering service remains the source of queued work.

## Projection snapshots

A Sub-Chain writes a signed snapshot of its projection to `data/<chain>/snapshot.json` every `HRC_SNAPSHOT_INTERVAL_BLOCKS` blocks (default `1000`; `0` disables it). Startup still loads and verifies every block. It then takes entity state from the snapshot only when the snapshot's block hash and node signature match the ledger; otherwise it rebuilds the state from the blocks.

## Errors and operational limits

Storage read errors propagate to the caller. Invalid rebuilt history and queue conflicts also raise errors. This path has no scheduled retry, lock-timeout alert or automatic read-only fallback. Restore storage access and the approved identity/trust configuration before restarting; inspect the failure before submitting more events.

## Key classes and methods

| Operation | Method | File |
|:----------|:-------|:-----|
| Public entry | `SubChain.sync_chain()` | `hierachain/hierarchical/sub_chain/base.py` |
| Load and compare | `needs_rehydration()` | `hierachain/hierarchical/sub_chain/rehydration.py` |
| Rebuild | `SubChain._apply_rehydrated_blocks()` | `hierachain/hierarchical/sub_chain/base.py` |
| Queue reconciliation | `drop_applied_blocks()` | `hierachain/hierarchical/sub_chain/rehydration.py` |
| Event indexes | `Blockchain._rebuild_event_indexes()` | `hierachain/core/blockchain.py` |

## Related

- [Journal](./error-recovery.md): separate recovery mechanisms
- [System Integrity Validation](./integrity-validation.md): caller-initiated integrity reports
