---
title: Ledger Write and Recovery Contract
description: Event identity, durable acknowledgement, certification, reconciliation, and recovery in HieraChain.
---

# Ledger write and recovery contract

## 1. Identity and admission

- An event is identified by its scope and `event_id`. A scope is one Sub-Chain or one Channel. The same ID may be used independently in different scopes.
- Within a scope, a retry with the same ID and canonical content refers to the original event. Reusing the ID with different content returns HTTP 409. A reliable Sub-Chain retry supplies the original `event_id` and `timestamp`. A Channel assigns its own recording timestamp and compares the original signed content when present.
- Validate the stored representation before acknowledging a new event. `event_type` supports 100 characters. `event_id`, `entity_id`, and the stored submitter support 255 characters. Event strings must be valid UTF-8 and free of null characters. These limits apply after normalization and also govern new writes on SQLite and Redis.
- Keep authorization and request signatures at the ingress. Ordering retains the signed envelope and rechecks it during certification and replay where applicable.

## 2. Durable acknowledgement and final status

| Stage | Sub-Chain | Channel with durable storage |
| --- | --- | --- |
| Acknowledged | The event is fsynced to its ordering journal. | The event record is persisted in the Channel journal. |
| Intermediate | `pending`, `processing`, or `certified`. | `pending`. |
| `ordered` | The signed block containing the event has been stored. | The signed block has been appended to the Channel journal. |
| `rejected` | An ordering rejection has been written to the rejection journal. | Validation or authorization errors are returned before acknowledgement. |

Use the returned `event_id` to query the corresponding scope through the [ledger API](../modules/api.md). A successful submission or event notification acknowledges admission. Poll for a final status when another operation depends on the block being durable. On HTTP 503, preserve the ID and original request when retrying. A Sub-Chain backpressure response carries `journaled` when the orderer can report whether the event was already durable.

## 3. Verification and reconciliation

- For Sub-Chain recovery, verify the signed, contiguous block history, then replay outstanding journal records in order. Admission, lookup, and replay resolve stored events within the same Sub-Chain. Recovery preserves the original admission time for timestamp checks.
- Replay skips an already stored event only when its canonical content matches the journal entry. A mismatch keeps the orderer in maintenance so an operator can reconcile the journal with signed history.
- For PostgreSQL, a legacy journal event whose content cannot be represented is assigned a durable rejection so valid events can continue. Database and journal availability errors remain recoverable failures. Previously committed blocks keep their original hashes and payloads.
- Proof submission uses one Sub-Chain tip for submission and durable read-back. The proof receipt identifies the stored proof and its MainChain and Sub-Chain block indices where available. In consistency reports, `tip_anchored` means an exact tip match. `consistent` also covers a verified anchor whose remaining blocks contain only acknowledgement and consensus metadata.
- Manual and automatic proof submission apply the same MainChain anchor rule. The Sub-Chain acknowledgement is a separate event with its own admission timestamp. If its write is interrupted, the writer can recover it from the verified MainChain proof.
- A durable cross-chain `COMMIT` decision is completed by retrying its participants after they recover. The hierarchy coordinator retries unresolved decisions while it runs. It closes the retry worker before releasing the participant resources and journal.

## 4. Upgrade and verification

Stop the writer before switching versions and back up the database and journal volume together. The schema change adds scoped lookup indexes. Existing event records and signed blocks remain readable. Older versions use an unscoped lookup, so a rollback should use a compatible backup if IDs have since been reused across scopes.

Verify that each scope can use the same ID independently, retries within one scope are idempotent across restart, and an invalid event leaves a following valid event able to commit. Check the proof receipt against MainChain storage. Exercise cross-chain recovery with an unavailable participant that becomes available again.
