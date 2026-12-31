---
title: "Proof Anchoring"
description: "Anchoring sub-chain cryptographic proofs onto the main chain for global immutability."
icon: material/anchor
---

# Proof anchoring

## Overview

Proof submission anchors the latest finalized Sub-Chain block by its hash. The Main Chain records the hash and the anchor metadata, including the event Merkle root. The business events stay on the Sub-Chain. Submission succeeds after finalization of the signed MainChain block and verification on readback from SQLite, PostgreSQL or `RedisLedgerAdapter`. Startup verifies the stored chain and initializes a checkpoint. Later submissions verify that checkpoint block, the newly appended suffix and the requested anchor if it predates the checkpoint. SQLite uses WAL with `synchronous=FULL` for these commits. An unavailable or unsupported storage backend causes submission to fail.

Automatic submission runs after a Sub-Chain block is finalized when the configured time interval has elapsed and a newer block has not yet been submitted. The authenticated REST endpoint can also trigger submission.

---

## Flow diagram

```mermaid
sequenceDiagram
    autonumber
    participant SC as 📦 SubChain
    participant MC as 🔗 MainChain

    SC->>SC: auto_submit_proof_if_needed()
    SC->>SC: Check: chain length > 1 AND block finalized

    SC->>SC: summary_metadata()
    SC->>MC: add_proof(sub_chain_name, proof_hash, metadata)
    MC-->>SC: Proof queued
    SC->>MC: Finalize signed proof block, save and read back from storage
    MC-->>SC: Durable proof confirmed

    SC->>SC: Record proof_submitted event
    SC->>SC: Update last_proof_submission timestamp
```

---

## Step-by-step breakdown

| Step | Description |
|:-----|:------------|
| **1. Trigger check** | `auto_submit_proof_if_needed()` returns immediately unless automatic submission is enabled, then checks the elapsed interval and whether a newer finalized block exists. |
| **2. Proof metadata** | `summary_metadata()` builds summary metadata; MainChain rejects forbidden detail fields inside nested dictionaries or lists and sanitizes accepted containers recursively before recording them |
| **3. Main Chain write** | `MainChain.add_proof()` verifies and queues the proof; the submission path finalizes and reads back the signed block from durable storage. |
| **4. Record** | Only after durable readback, Sub-Chain logs a `proof_submitted` event with the deterministic ID `proof-submitted:<chain>:<index>:<hash>` and the block timestamp, then updates `last_proof_submission`. Re-recording the same proof reuses that event instead of failing the stable-ID content check. |

---

## Configuration

| Setting | Default | Description |
|:--------|:--------|:------------|
| `HRC_AUTO_PROOF_SUBMISSION` | `true` | Submit due proofs automatically |
| `HRC_PROOF_SUBMISSION_INTERVAL` | `60` | Minimum seconds between automatic submissions |

Automatic submission is on by default for chains managed by `HierarchyManager`; it needs durable ledger storage. Set `HRC_AUTO_PROOF_SUBMISSION=false` or call `HierarchyManager.configure_auto_proof_submission(False)` to turn it off. A standalone `SubChain` keeps `auto_proof_submission=False` until a manager or the caller sets it. Proofs can always be submitted explicitly through the proof endpoint or `hrc chain submit-proof`.

---

## Error handling

| Condition | Behavior |
|:----------|:---------|
| Main Chain write fails | Exception logged, `last_proof_submission` not updated; retry on next block |
| PoF MainChain, and it is another node's turn | The proof stays queued and is finalized in this node's slot; the endpoint returns HTTP 202 |
| Durable storage is absent, unsupported, or readback fails | Submission returns `False`; a retry can persist an already queued or finalized proof without adding a duplicate. |

---

## Key classes and methods

| Step | Class / Method | File |
|:-----|:--------------|:-----|
| Trigger | `SubChain.auto_submit_proof_if_needed()` | `hierarchical/sub_chain/anchoring.py` |
| Proof metadata | `summary_metadata()` | `hierarchical/sub_chain/proof_payload.py` |
| Anchor on Main | `MainChain.add_proof()` | `hierarchical/main_chain/base.py` |

---

## Related

- [Event Submission](./event-submission.md): triggers this workflow
- [System Integrity Validation](./integrity-validation.md): checks proof consistency between Sub-Chain and Main Chain
