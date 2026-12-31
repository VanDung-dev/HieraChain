---
title: "Reliability Guide"
description: "Reliability patterns: journal, rollback, recovery, retry/idempotency, cross-level sync."
icon: material/check-decagram
---

# Reliability Guide

## Purpose

Provides practices to ensure stable system operation and easy recovery from failures.

## Related Components

* Journal/Recovery: `hierachain/journal/journal.py`, `hierachain/consensus/ordering/recovery.py`
* Cross-level Sync: `HRC_CROSS_LEVEL_SYNC` via `hierachain/hierarchical/hierarchy_manager/base.py`, `hierachain/cluster/cross_level_sync.py`

## Patterns

* Durable Journal: write before applying changes.
* Operational Recovery: `hrc node backup` copies a stopped node; off-site copies, PostgreSQL/Redis backups and node replacement are owned by deployment. See [Durability and disaster recovery](../how-to/disaster-recovery.md).
* Idempotency + Retry with backoff: repeat actions without duplicating effects.
* Ordering watchdog: the service restarts an unexpectedly stopped processor with backoff and reports `MAINTENANCE`/`ERROR`; see [Ordering](../consensus/ordering.md).

## Implementation Recommendations

* Apply journal for important state-changing operations.
* Set reasonable thresholds and timeouts for retry; ensure idempotency keys.
* Use metrics/alert to detect abnormal retry loops.
