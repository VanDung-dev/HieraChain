---
title: "Durability and Disaster Recovery"
description: "How HieraChain protects pending events and restores chain state after interruptions."
icon: material/backup-restore
---

# Durability and disaster recovery

The repository provides event journaling and chain-state recovery. Database
backups, filesystem snapshots, key recovery, and infrastructure scaling remain
deployment responsibilities.

## 1. Event journaling

`EventJournal` records pending events before they enter the ordering
service. This protects events from application crashes or abrupt shutdowns.

Each event is synchronously appended and fsynced before it is queued. Fsync is
always enabled and cannot be disabled through configuration. On startup,
recovery replays journal entries and commits recovered events to block storage
before the Ordering Service becomes active. An incomplete final frame in the
active journal is truncated before new entries are appended. A complete frame
with corrupt Arrow data fails recovery; replay, certification, or
block-processing errors keep the Ordering Service in `MAINTENANCE` until
recovery succeeds.

Check `GET /api/ledger/ready` during startup. It returns HTTP 200 when every
registered Sub-Chain's Ordering Service is `ACTIVE`, and HTTP 503 while any
service is recovering or in maintenance.

```python
from hierachain.error_mitigation.journal import EventJournal

journal = EventJournal(storage_dir="data/journal")
journal.log_event(event_dict)
```

## 2. Consensus restart behavior

On restart, the node reloads stored blocks and replays pending journal events.
Check ledger readiness before accepting traffic. Production PoA requires the deployment to replace a failed writer and restore its ledger and signing identity. For PoF sharing, also restore the latest issuer channel history and registry, including revocations and withdrawals, before resuming authorization. See [key backup](../workflows/key-backup.md).

For the single-writer PostgreSQL deployment, stop the writer before taking a coordinated backup of PostgreSQL and the `data/` volume. Retain the signing identity, trusted keys, authentication configuration and any keys needed to decrypt stored data. Restore the database and journal volume from the same backup and start only one writer. Wait for `/api/ledger/ready`, then check a previously acknowledged `event_id` with the [event status endpoint](../modules/api.md) and verify that a successfully ordered event occurs exactly once in its chain.

SQL-backed Sub-Chains read stored blocks incrementally during verification. Recovery still verifies the complete history, replays retained journal files and rebuilds the in-memory projection. Measure readiness time and peak memory using representative history when setting a recovery objective.

## 3. Deployment recovery responsibilities

The application deployment must provide and verify:

- database and filesystem backups;
- key backup and restoration procedures;
- snapshot retention and rollback policy;
- node replacement and infrastructure scaling.

These operations are intentionally not exposed as automatic classes in
`hierachain.error_mitigation`.

## Related

- [Error Handling and Recovery](../workflows/error-recovery.md)
- [Error Mitigation Module](../modules/error-mitigation.md)
- [Chain Rehydration](../workflows/chain-rehydration.md)
