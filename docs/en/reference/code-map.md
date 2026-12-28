---
title: "Codebase Map"
description: "Concept-to-Source-Code mapping to help AI and Developers quickly locate source files."
icon: material/map
---

# Codebase map

This document maps concepts in technical documentation to specific source code files. It helps AI and Developers quickly locate code based on context.

## Core architecture

| Concept | File Path | Role |
|---------|-----------|------|
| Blockchain (Base) | `hierachain/core/blockchain.py` | Base class managing chain, adding blocks, integrity checks. |
| Block Structure | `hierachain/core/block.py` | Block events (Arrow), Merkle root, canonical header hash and signature. |
| Block Hash Contract | `hierachain/core/block_contract.py` | Canonical block header and SHA-256 hash (contract v1). |
| Event and proof contracts | `hierachain/core/event_contract.py`, `hierachain/core/proof_contract.py` | Shared event identity and validation, proof acknowledgement IDs, and anchor coverage checks. |
| Event pagination | `hierachain/core/event_query.py` | Reads finalized events in ledger order using indexed candidates or Arrow filters. |
| World State | `hierachain/state/world_state.py` | Entity projection derived from finalized blocks, with independent state snapshots. |
| Main Chain | `hierachain/hierarchical/main_chain/base.py`, `hierachain/hierarchical/main_chain/proofs.py` | Records Sub-Chain registrations and proof submissions, and indexes verified proof receipts. |
| Sub Chain | `hierachain/hierarchical/sub_chain/base.py` | Sub chain (Layer 2), processes Domain data and creates Proof. |
| Hierarchy Manager | `hierachain/hierarchical/hierarchy_manager/base.py` | Coordinator composition root delegating to `hierarchy_manager/` modules. |
| Ledger reconciliation | `hierachain/hierarchical/hierarchy_manager/reconciliation.py` | Periodically anchors to the external witness and compares stored blocks, MainChain proofs and witness proofs. |
| Integrity reports | `hierachain/hierarchical/hierarchy_manager/system_ops.py`, `hierachain/hierarchical/hierarchy_manager/validation.py` | Builds system and cross-chain reports, including anchor consistency and pending proof status. |

## Consensus & Ordering

| Concept | File Path | Role |
|---------|-----------|------|
| Ordering Service | `hierachain/consensus/ordering/service.py` | Receives Events, orders them before Block creation. |
| Block Builder | `hierachain/consensus/ordering/block_builder.py` | Builds blocks from ordered events. |
| Block Manager | `hierachain/consensus/ordering/block_manager.py` | Manages block lifecycle in the ordering system. |
| Ordering recovery | `hierachain/consensus/ordering/recovery.py`, `hierachain/consensus/ordering/idempotency.py` | Replays the durable event journal and checks event content against committed and pending entries. |
| Proof of Authority | `hierachain/consensus/proof_of_authority.py` | PoA consensus mechanism (Intra-Organization). |
| PoF linking layer | `hierachain/consensus/proof_of_federation.py` | Rotating-leader endorsement layer over PoA nodes and its verifier; the per-chain `proof_of_federation` selector is experimental and rejected in production. See [PoF Linking Layer over PoA](../consensus/pof-linking.md). |
| PoF sharing | `hierachain/hierarchical/federation.py`, `hierachain/hierarchical/federation_records.py` | Issuer-controlled sharing over PoA with signed publications, grants, revocations, decisions and receipts. |

## API and interfaces

| Concept | File Path | Role |
|---------|-----------|------|
| API Server | `hierachain/api/server.py` | FastAPI server entry point. |
| API Ledger | `hierachain/api/ledger/router.py`, `hierachain/api/ledger/schemas.py` | Event admission and status, block reads, entity traces, and proof receipts. |
| API Business | `hierachain/api/business/router.py` | Provisioning for organizations, members, channels and private collections. |
| Federation API | `hierachain/api/business/federation.py` | Issuer and recipient endpoints for the PoF sharing lifecycle. |
| API Admin | `hierachain/api/admin/` | Node status, secure event submission, and identity verification. |
| WebSocket Manager | `hierachain/api/websocket/manager.py` | Manages real-time WebSocket connections. |
| IPFS Client | `hierachain/api/storage/ipfs_client.py` | Off-chain storage integration (AES-256-GCM). |
| API server entry | `hierachain/__main__.py` | `python -m hierachain` starts the API; `hrc` dispatches CLI commands. |
| SDK clients | `hierachain/sdk/client.py`, `hierachain/sdk/async_client.py` | Sync and async ledger access, including issuer authorization for federated copies. |
| SDK types | `hierachain/sdk/types.py` | Defines client configuration and decodes JSON into typed results. |

## Security and identity

| Concept | File Path | Role |
|---------|-----------|------|
| ZK Prover | `hierachain/security/zk_prover.py` | Development mock; production backend unimplemented. |
| Key Manager | `hierachain/security/key_manager.py` | Manages API keys, permissions and revocation. |
| Key Provider | `hierachain/security/key_provider.py` | Provides keys to Node. |
| Block Verifier | `hierachain/security/verify/block_verifier.py` | Validates Block integrity. |
| Signature Verifier | `hierachain/security/verify/signature_verifier.py` | Validates digital signatures. |

## Storage and persistence

| Concept | File Path | Role |
|---------|-----------|------|
| Storage contracts | `hierachain/adapters/database/contract.py`, `hierachain/adapters/database/sql_types.py`, `hierachain/adapters/database/redis_types.py` | Adapter operations, typed database shapes, and driver capabilities. |
| SQL adapters | `hierachain/adapters/database/sqlite_adapter.py`, `hierachain/adapters/database/postgres_adapter.py` | Durable relational storage for chains, blocks, registry snapshots, and channel records. |
| Redis adapters | `hierachain/adapters/database/redis_adapter.py`, `hierachain/adapters/database/redis_ledger.py` | Auxiliary indexing and the separate append-only Redis ledger with persistence checks. |

## Network and cluster

| Concept | File Path | Role |
|---------|-----------|------|
| Network Client | `hierachain/network/network_client.py` | Communication & Data exchange between Nodes. |
| ZMQ Transport | `hierachain/network/zmq_transport.py` | Messaging protocol over ZeroMQ. |
| Cross-level sync | `hierachain/cluster/cross_level_sync.py`, `hierachain/cluster/cross_level_sync_types.py` | Synchronization cursors, durable Main Chain anchors, status, and result shapes. |

## CLI and configuration

| Concept | File Path | Role |
|---------|-----------|------|
| CLI Commands | `hierachain/cli/` | Admin commands dispatched by `hierachain/cli/__init__.py`, including `key`. |
| Configuration | `hierachain/config/settings.py` | Manages environment variables and system configuration. |
| Logging Config | `hierachain/config/logging.py` | Centralized logging system configuration. |

## Advanced modules

| Concept | File Path | Role |
|---------|-----------|------|
| Error Mitigation | `hierachain/journal/` | Durable journaling (EventJournal). |
| Domains | `hierachain/domains/` | Domain-specific business logic (chains, events, utils). |
| Canonical JSON | `hierachain/serialization.py` | JSON value types, finite-number validation, and deterministic digest bytes. |
| Versioning | `hierachain/config/version.py` | Version management and semantic versioning. |
