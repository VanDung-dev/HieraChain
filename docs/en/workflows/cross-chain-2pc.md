---
title: "Cross-Chain 2PC"
description: "Durable Two-Phase Commit coordination with forward recovery for cross-chain transactions."
icon: material/swap-horizontal
---

# Cross-chain operation (2PC)

## Overview

The coordinator prepares both `DomainChain` participants, then fsyncs and reads back a COMMIT decision from its own journal before asking either participant to commit. Each participant acknowledges once it verifies that both its start and completion events match the events in its durable blocks. The coordinator then fsyncs and reads back the terminal `committed` record before reporting `COMMITTED`. Initiation returns a transaction ID while the orderers can still be processing events. After a durable COMMIT decision, recovery proceeds by retrying commit.

Before COMMIT is durable, the coordinator asks both participants to abort. It reports `ROLLED_BACK` after both acknowledge and it reads back the terminal rollback record. If either acknowledgement or the journal write cannot be confirmed, the transaction remains `IN_DOUBT` and the coordinator retries the rollback.

On startup, chains stored as domain chains and chains named by unresolved coordinator records are restored as `DomainChain` participants. Other persisted chains remain generic `SubChain` instances with their signed history and pending events intact. Registration is single-shot: `register_chain(name, kind, ...)` and `create_sub_chain()` reject an already-registered name instead of replacing the existing chain, and a restored generic chain stays generic until it is recreated as a domain chain under a new name.

## Successful flow

```mermaid
sequenceDiagram
    autonumber
    participant Client
    participant TM as CrossChainTransactionManager
    participant SRC as Source DomainChain
    participant DST as Destination DomainChain
    participant CJ as Coordinator journal

    Client->>TM: initiate_transaction(src, dst, payload)
    TM->>CJ: fsync and read back begin
    TM->>SRC: prepare_transaction(tx_id, payload, true)
    SRC-->>TM: prepared
    TM->>DST: prepare_transaction(tx_id, payload, false)
    DST-->>TM: prepared
    TM->>CJ: fsync and read back prepared
    TM->>CJ: fsync and read back COMMIT decision
    TM->>SRC: submit or reconcile both events
    TM->>DST: submit or reconcile both events
    TM-->>Client: tx_id
    TM->>SRC: confirm both events in durable blocks
    TM->>DST: confirm both events in durable blocks
    TM->>CJ: fsync and read back committed
    Client->>TM: get_transaction(tx_id)
    TM-->>Client: COMMITTED
```

## Failure and recovery

```mermaid
flowchart TD
    PENDING --> PREPARED
    PENDING --> ABORTING
    PREPARED --> ABORTING
    ABORTING -->|both abort acks| ROLLED_BACK
    ABORTING -->|an abort is unconfirmed| IN_DOUBT
    IN_DOUBT -->|no durable COMMIT| ABORTING
    PREPARED -->|fsynced COMMIT decision| COMMITTING
    COMMITTING -->|both block confirmations and durable ack| COMMITTED
    COMMITTING -->|an ack is missing| IN_DOUBT
    IN_DOUBT -->|durable COMMIT| COMMITTING
    PENDING --> FAILED
```

| Condition | State | Recovery |
|:----------|:------|:---------|
| A participant fails to prepare | `ROLLED_BACK` only after both abort acknowledgments; otherwise `IN_DOUBT` | Retry both aborts after the participants are available. |
| A chain is missing or does not support 2PC before prepare | `FAILED` | Register the required `DomainChain` participants, then start a new transaction. |
| Writing the COMMIT decision has an ambiguous result | `IN_DOUBT` | Read the coordinator journal before taking action. A durable COMMIT retries forward; no COMMIT retries abort. |
| A participant commit fails after durable COMMIT | `IN_DOUBT` | Never roll back. The durable `prepared` record confirms both participants validated the payload; restore missing participant state from that payload and journal markers, then retry only missing events. |
| Certification durably rejects a participant event after COMMIT | `IN_DOUBT` | Inspect the rejected event and reconcile the ledger state. The durable COMMIT decision still applies. |
| The process restarts with unresolved records | `IN_DOUBT` until participants are available | Restore the named participants as `DomainChain` and retry. |

## Guarantees and limits

- The coordinator journal is stored separately from OrderingService event journals, so its records are not replayed as ledger events.
- On restart, a legacy `committed` journal record without block confirmation is rechecked while the transaction is `IN_DOUBT`.
- The coordinator snapshots the payload when it starts 2PC. Reading a transaction returns a copy, so callers can inspect or modify the returned data without changing future retries.
- Participant event markers include the transaction ID and operation step. A retry skips a start or completion event already accepted by that participant, including after restart.
- `prepare_transaction()` is idempotent for an identical payload and `is_source`; a different payload or role for the same transaction ID is rejected. Repeated `commit_transaction()` calls after success return `True` without submitting the start/completion pair again.
- Chain kind is persisted (`chains.chain_type = 'domain'`). After restart, a persisted domain chain is restored as `DomainChain`; a legacy `sub` row is only rebound when an unresolved 2PC decision still names it. This prevents a domain chain from silently downgrading to a plain `SubChain`.
- Resolved transactions older than `HRC_2PC_TTL_SECONDS` (default 86400) are pruned from coordinator memory during `initiate_transaction()` and `retry_pending()`. Unresolved or actively claimed transactions are retained.
- After durable COMMIT, participant recovery uses the previously validated coordinator payload and accepted event markers; it does not rerun business validation against volatile entity registries.
- `IN_DOUBT` is recoverable state, not a terminal failure. Call `transaction_manager.retry_pending()` to retry after a runtime participant failure; startup and participant registration also trigger retries.
- Recovery claims each transaction while its coordinator path is active. A concurrent `retry_pending()` skips that transaction and can retry it after the active path releases it. The coordinator also refuses abort after a durable or ambiguous COMMIT decision.

## Key methods

| Action | Method | File |
|:-------|:-------|:-----|
| Initiate over REST | `POST /api/ledger/cross-chain-operations` | `hierachain/api/ledger/operations/cross_chain.py` |
| Initiate | `HierarchyManager.initiate_cross_chain_transaction()` | `hierachain/hierarchical/hierarchy_manager/transaction_ops.py` |
| Coordinate and recover | `CrossChainTransactionManager.initiate_transaction()` / `retry_pending()` | `hierachain/hierarchical/transaction_manager.py` |
| Prepare, commit, or abort | `DomainChain.prepare_transaction()` / `commit_transaction()` / `rollback_transaction()` | `hierachain/domains/chains/domain_chain.py` |

## Related

- [Event Submission](./event-submission.md): operation events enter each chain's ordering journal before asynchronous block finalization.
- [Journal](./error-recovery.md): system-level error handling and journal recovery.
