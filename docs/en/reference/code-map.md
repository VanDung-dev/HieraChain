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
| Main Chain | `hierachain/hierarchical/main_chain/base.py` | Main chain (Layer 1), stores Proof only and manages Sub-chains. |
| Sub Chain | `hierachain/hierarchical/sub_chain/base.py` | Sub chain (Layer 2), processes Domain data and creates Proof. |
| Hierarchy Manager | `hierachain/hierarchical/hierarchy_manager/base.py` | Coordinator composition root delegating to `hierarchy_manager/` modules. |

## Consensus & Ordering

| Concept | File Path | Role |
|---------|-----------|------|
| Ordering Service | `hierachain/consensus/ordering/service.py` | Receives Events, orders them before Block creation. |
| Block Builder | `hierachain/consensus/ordering/block_builder.py` | Builds blocks from ordered events. |
| Block Manager | `hierachain/consensus/ordering/block_manager.py` | Manages block lifecycle in the ordering system. |
| Proof of Authority | `hierachain/consensus/proof_of_authority.py` | PoA consensus mechanism (Intra-Organization). |
| Legacy PoF selector | `hierachain/consensus/proof_of_federation.py` | Local MainChain block selection in development and test. |
| PoF sharing | `hierachain/hierarchical/federation.py`, `hierachain/hierarchical/federation_records.py` | Issuer-controlled sharing over PoA with signed publications, grants, revocations, decisions and receipts. |

## API and interfaces

| Concept | File Path | Role |
|---------|-----------|------|
| API Server | `hierachain/api/server.py` | FastAPI server entry point. |
| API Ledger | `hierachain/api/ledger/router.py` | Basic API (Blocks, Chain info). |
| API Business | `hierachain/api/business/router.py` | Provisioning for organizations, members, channels and private collections. |
| Federation API | `hierachain/api/business/federation.py` | Issuer and recipient endpoints for the PoF sharing lifecycle. |
| API Admin | `hierachain/api/admin/` | System API (Admin, Health). |
| WebSocket Manager | `hierachain/api/websocket/manager.py` | Manages real-time WebSocket connections. |
| IPFS Client | `hierachain/api/storage/ipfs_client.py` | Off-chain storage integration (AES-256-GCM). |
| API server entry | `hierachain/__main__.py` | `python -m hierachain` starts the API; `hrc` dispatches CLI commands. |
| SDK clients | `hierachain/sdk/client.py`, `hierachain/sdk/async_client.py` | Sync and async ledger access, including issuer authorization for federated copies. |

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
| SQLite Adapter | `hierachain/adapters/database/sqlite_adapter.py` | Light weight, high performance SQLite database storage. |
| Redis Adapter | `hierachain/adapters/database/redis_adapter.py` | Key-value store for caching and consensus state. |

## Network and cluster

| Concept | File Path | Role |
|---------|-----------|------|
| Network Client | `hierachain/network/network_client.py` | Communication & Data exchange between Nodes. |
| ZMQ Transport | `hierachain/network/zmq_transport.py` | Messaging protocol over ZeroMQ. |
| Cross-Chain Sync | `hierachain/cluster/cross_level_sync.py` | Synchronization cursors and durable signed MainChain proof anchoring. |

## CLI and configuration

| Concept | File Path | Role |
|---------|-----------|------|
| CLI Commands | `hierachain/cli/` | Admin commands dispatched by `hierachain/cli/__init__.py`, including `key`. |
| Configuration | `hierachain/config/settings.py` | Manages environment variables and system configuration. |
| Logging Config | `hierachain/config/logging.py` | Centralized logging system configuration. |

## Advanced modules

| Concept | File Path | Role |
|---------|-----------|------|
| Error Mitigation | `hierachain/error_mitigation/` | Durable journaling (EventJournal). |
| Domains | `hierachain/domains/` | Domain-specific business logic (chains, events, utils). |
| Versioning | `hierachain/config/version.py` | Version management and semantic versioning. |
