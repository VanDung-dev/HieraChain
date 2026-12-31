---
title: "Workflows Overview"
description: "Comprehensive guide and developer reference for HieraChain system workflows across core operations, consensus, and recovery."
icon: material/routes
---

# Workflows overview and developer guide

HieraChain is a pure Python hierarchical ledger that works as a plugin layer for existing Web2 infrastructure. It does not replace the enterprise network stack, which already handles TLS/SSL, firewalls and WAF at the API gateway. HieraChain is focused on immutability, distributed trust, tamper evidence and non-repudiation.

This document lists workflows in functional groups. It describes how they interact at runtime and how to read, maintain or add workflows.

## 1. Core development guardrails

When you work on HieraChain workflows, follow these guardrails:

* Strict term censorship: HieraChain tracks business process ledgers, not cryptocurrency. Do not use crypto terms in event payloads, variable names, database keys or comments.

    * Forbidden terms: `transaction`, `mining`, `coin`, `token`, `wallet`, `address`, `sender`, `receiver`, `amount`, `fee`.
    * Required terms: `event` for ledger entries, `node` for peers, `msp_id` for identity, `entity_id` for domain assets.

* Minimal latency constraint: The architecture targets low latency; actual latency depends on batching, durability and deployment. Keep workflow code short and fast. Do not add transport level encryption or extra wrappers that add CPU overhead.
* No direct storage access: Do not query SQL or Redis directly. Use storage adapters under `adapters/database/` (for example `adapters/database/sqlite_adapter.py`).

## 2. All workflows: quick reference

This table lists all workflows for quick lookup:

| Workflow | Group | Trigger | Output | Key Module |
|:---------|:------|:--------|:-------|:-----------|
| [Event Submission](./event-submission.md) | A | `POST /api/ledger/chains/{chain_name}/events` | API returns `event_id`; block is created and finalized asynchronously | `hierarchical/sub_chain/base.py` (`SubChain.add_event`) |
| [Proof Anchoring](./proof-anchoring.md) | A | Block finalized on Sub-Chain | Proof hash on Main Chain | `hierarchical/main_chain/base.py` + `hierarchical/sub_chain/anchoring.py` |
| [Cross-Chain 2PC](./cross-chain-2pc.md) | A | `HierarchyManager.transaction_manager` | `COMMITTED`, `ROLLED_BACK`, or recoverable `IN_DOUBT` | `hierarchical/hierarchy_manager/transaction_ops.py` + `hierarchical/transaction_manager.py` |
| [Journal](./error-recovery.md) | C | Validation error / interrupted event | Journal replay | `journal/journal.py` |
| [Entity Tracing](./entity-tracing.md) | D | `EntityTracer.trace_entity()` | Complete cross-chain audit trail | `domains/utils/entity_tracer.py` |
| [Chain Rehydration](./chain-rehydration.md) | D | Node restart or hash divergence | In-memory chain synced to DB | `hierarchical/sub_chain/base.py` + `hierarchical/sub_chain/rehydration.py` |
| [Integrity Validation](./integrity-validation.md) | D | Explicit application call | Block/proof consistency report | `hierarchical/hierarchy_manager/validation.py` |
| [WebSocket Streaming](./websocket-streaming.md) | E | Client connects to `/ws`, optionally passing `chain_name` as a query parameter | Subscriptions; event submissions broadcast automatically, block broadcasts remain application-driven | `api/websocket/manager.py` |
| [IPFS Encrypted Storage](./ipfs-storage.md) | E | `POST /api/ledger/chains/{chain_name}/payloads`, or an event with `details_cid` read back | Payload encrypted and stored, or downloaded and decrypted | `api/storage/ipfs_client.py` |
| [Key Backup & Restoration](./key-backup.md) | F | `hrc node backup` or operator-managed copy | Restored identity/provider files | `cli/backup.py` + `cli/key.py` |

## 3. Functional groups and subsystems

Workflows are grouped by area. Use the dashboard to find the group that matches the subsystem you are debugging or changing:

<div class="grid cards" markdown>

* :material-sitemap:{ .lg .middle } __Group A: Core chain operations__

    ---

    Handles ingestion, cryptographic validation and persistence.

    * [Event Submission](./event-submission.md)
    * [Proof Anchoring](./proof-anchoring.md)
    * [Cross-Chain Operation (2PC)](./cross-chain-2pc.md)

* :material-shield-key:{ .lg .middle } __Group B: Consensus finalization__

    ---

    Sub-Chains finalize blocks with PoA. The MainChain uses PoA, or PoF when several nodes share it. See [Consensus Mechanisms](./consensus_mechanisms.md) and [PoF linking](../consensus/pof-linking.md).

* :material-server-security:{ .lg .middle } __Group C: Cluster management__

    ---

    Recovery and journal replay.

    * [Error Mitigation & Recovery](./error-recovery.md)

* :material-shield-check:{ .lg .middle } __Group D: Integrity and traceability__

    ---

    Auditing, cold start rehydration and integrity verification.

    * [Entity Tracing](./entity-tracing.md)
    * [Chain Rehydration](./chain-rehydration.md)
    * [System Integrity Validation](./integrity-validation.md)

* :material-connection:{ .lg .middle } __Group E: Operational and integration__

    ---

    WebSocket push and encrypted IPFS offloading.

    * [WebSocket Real-Time Streaming](./websocket-streaming.md)
    * [IPFS Encrypted Storage](./ipfs-storage.md)

* :material-key-chain:{ .lg .middle } __Group F: Identity and key management__

    ---

    CLI-managed key backup and node identity loading.

    * [Key Backup & Restoration](./key-backup.md)

</div>

## 4. How workflows interact

The diagram separates runtime paths from integrations supplied by the application. Dashed lines identify caller-managed connections.

```mermaid
flowchart TD
    CLIENT[Client or SDK] -->|Ledger API| WF1[Event submission]
    App[Application integration] -->|add_event| WF1
    WF1 -->|Apply committed block, proof due| WF2[Proof anchoring]
    CLIENT -->|POST payloads| WF12[IPFS storage]
    WF12 -->|Return CID and nonce| CLIENT
    WF1 -->|Accepted event| WS[WebSocket broadcast]
    App -.-> Integrity[Integrity reports]
    App -.-> Backup[Identity backup]
    App --> Rehydrate[Explicit sync_chain]
    Rehydrate -->|Rebuild chain and indexes| WF1
    Trace[Entity tracing] -->|Read finalized history| WF1
    App --> TwoPC[Cross-chain 2PC coordinator]
```

### Core developer integration paths

| Integration chain | Description |
|:---|:---|
| Event Submission → Proof Anchoring | Ingestion pipeline: business event → Sub-Chain block → proof hash anchored to root chain. |
| Error Recovery → Rehydration | Ordering startup replay and Sub-Chain synchronization restore local state; there is no automatic snapshot-failure-to-rehydration hook. |

## 5. Developer guide: how to maintain workflows

Keep workflow documentation in sync with the code when you add features or fix behavior:

### Anatomy of a workflow document
Each workflow page (for example `event-submission.md`) has this layout. It must contain:

1. Zensical front-matter: YAML metadata with `title`, `description` and `icon`. No WF-number prefixes.
2. Clean H1 header: `# [Title]` that matches front-matter.
3. Overview: What the workflow does and when it is used.
4. Flow diagram: Mermaid sequence or flowchart that shows runtime interactions.
5. Step-by-step breakdown: Table that maps sequence numbers to developer actions.
6. Error handling: Table that maps failures (node offline, verification failure) to mitigations.
7. Key classes and methods: Pointers from workflow steps to code (for example `SubChain.add_event()`).
8. Related: Links to sibling or downstream workflows.

### Process for adding or modifying a workflow

1. Write clean Markdown: Save new flows under `docs/en/workflows/name.md` using the design system.
2. Register in zensical.toml: Add the workflow to the `Workflows` tree in `zensical.toml` with a clean name.
3. Run term scanner: Check that no forbidden cryptocurrency vocabulary was added.
4. Compile and verify: Run the Zensical build in the HieraChain environment to check formatting and links:

    ```bash
    zensical build -f zensical.toml
    ```
