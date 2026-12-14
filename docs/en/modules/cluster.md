---
title: "Cluster Module"
description: "Cross-level synchronization between the main chain and sub-chains."
icon: material/server-network
---

# Cluster Module (`hierachain/cluster/*`)

## Overview

The **Cluster** module contains the cross-level synchronization runtime used to anchor Sub-Chain proofs on the MainChain.

---

## Architecture & Main Components

<div class="grid cards" markdown>

*   :material-connection:{ .lg .middle } __Cross-Level Sync__

    ---

    __File__: `cross_level_sync.py`

    * Synchronization of proofs between Main Chain and Sub-Chains.
    * Ensures integrity of the enterprise hierarchy tree.

</div>

---

## Usage

`HierarchyManager` owns the optional `CrossLevelSyncManager` instance and uses it
to synchronize proof metadata between the main chain and sub-chains.

Proof submission for a Sub-Chain is serialized on that chain while it captures
the current tip, checks for an existing anchor, records the MainChain event,
and verifies durable read-back. Concurrent requests for the same Sub-Chain tip
therefore reuse one proof anchor instead of appending duplicates. This lock is
local to one Sub-Chain object; it is not a distributed lock between processes.

---

## Related

*   [Network](./network.md)
*   [Security](./security.md)
*   [Hierarchical Architecture](../architecture/hierarchy.md)

## Concurrent status

`CrossLevelSyncManager.get_status()` remains active while any overlapping sync or conflict resolution runs. When the group finishes, it reports `failed` if any operation failed, otherwise `complete`. A later independent operation starts a new group. `get_stats()` returns `SyncStats`, which includes `active_operations`; `reset()` raises `RuntimeError` while work is active. Completion callback errors are logged and do not reverse an already committed proof.

`SyncResult.to_dict()` returns a `SyncResultSnapshot` with status, counts, elapsed time, and state roots before and after the sync. Callers of `HierarchyManager.cross_level_sync_subchain()` should always read `success` and `error_message` first. When cross-level sync is disabled, the manager returns those two keys only.

---

## Remote main-chain anchoring (multi-device)

When each device runs its own node holding its sub-chains locally, proofs can be anchored on one central main chain over HTTP instead of the in-process `CrossLevelSyncManager` path:

* The device node disables local cross-level sync (`HRC_CROSS_LEVEL_SYNC=false`) so proofs are not anchored to its local main chain.
* `chain.submit_proof_to_remote_mainchain(client)` signs an anchor envelope with the device node's block-signing key, including the signed tip block, and submits it to `POST /internal/mainchain/anchors`. The receipt is persisted at `data/<chain>/remote_anchor_receipt.json`; resubmitting the same tip is idempotent.
* The central node verifies the envelope signature and the block signature against `HRC_BLOCK_TRUSTED_KEYS_FILE`, binds the sub-chain name to the first device that anchors it, and rejects conflicting proofs at the same block index and stale lower indexes. Sub-chain data stays on the device; the main chain stores only the anchor proof.
* `GET /internal/mainchain/anchors/{sub_chain}/latest` returns the latest anchored receipt for reconciliation.

```python
from hierachain.config.settings import settings
from hierachain.network.remote_anchor import RemoteMainChainClient

client = RemoteMainChainClient(
    settings.REMOTE_MAINCHAIN_URL,
    api_key=settings.REMOTE_MAINCHAIN_API_KEY or None,
)
chain.submit_proof_to_remote_mainchain(client)
```

Device-side configuration uses `HRC_REMOTE_MAINCHAIN_URL` and `HRC_REMOTE_MAINCHAIN_API_KEY`. On the central node, the device's block-signing public key must be listed in `HRC_BLOCK_TRUSTED_KEYS_FILE` under its block-signing key id, and the caller's API key needs the `proofs` permission with a chain-access grant for the sub-chain name.
