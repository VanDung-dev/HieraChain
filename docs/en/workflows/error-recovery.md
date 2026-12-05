---
title: "Error Handling and Recovery"
description: "Runtime validation and durable event journaling."
icon: material/alert-decagram
---

# Error handling and recovery

HieraChain keeps recovery responsibilities close to the component that owns the
state: `EventJournal` protects pending events and `OrderingRecovery`
replays them after restart. Snapshot and infrastructure recovery are deployment
responsibilities, not automatic services in this package.

## Runtime flow

```mermaid
flowchart TD
    EVENT["Pending journal event"] --> JOURNAL["EventJournal\nwrite before ordering"]
    JOURNAL --> RECOVERY["OrderingRecovery\nreplay after restart"]
    RECOVERY --> VALIDATE["Validate before ordering"]
```

These are separate component-owned paths. `OrderingRecovery` replays journal entries.

## Event durability

`EventJournal` writes pending events before ordering. After a restart,
the ordering service can replay journal entries and validate them before they
re-enter the event pipeline.

The ordering service records completed rejections in a companion journal before
reporting them as rejected. Recovery reloads those decisions and skips the
associated events. For new records without a decision, recovery uses the recorded
admission time and persists a definitive rejection before continuing. Validation
errors from unavailable dependencies stop recovery. Older rows without an
admission timestamp retain the legacy replay policy. The watchdog rebuilds its
pending queue and batch from durable data after a processor failure. Keep both
journals together in backups and restores.

If an append fails after writing part of a frame, the journal truncates back to
the frame's original offset and fsyncs that repair before accepting another
append. If it cannot confirm the repair, it refuses later writes until the
journal is closed and reopened as a new instance, which repairs an incomplete
active tail during startup.

```python
from hierachain.error_mitigation.journal import EventJournal

journal = EventJournal(storage_dir="data/journal")
journal.log_event(event_dict)
```

## Operational recovery

Database backups, filesystem snapshots, key recovery, and infrastructure
scaling must be provided by the deployment environment. The repository does not
claim automatic rollback, backup restoration, redundant network transport, or
node autoscaling through `error_mitigation` classes.

## Related

- [Chain Rehydration](./chain-rehydration.md): full chain reload from DB
- [Error Mitigation Module](../modules/error-mitigation.md): durable journaling
