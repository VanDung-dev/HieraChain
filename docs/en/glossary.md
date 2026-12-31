---
title: Glossary
description: Glossary of terms used in the documentation, maintaining Vietnamese ↔ English consistency.
icon: material/alphabetical
---

# Glossary

| Term | Description |
|---|---|
| Chain | Logical block chain; HieraChain has Main Chain and Sub-Chain. |
| Block | Data unit containing Events; defined in `hierachain/core/block.py`. |
| Blockchain | Block chain management; `hierachain/core/blockchain.py`. |
| Consensus | Rules for finalizing and validating blocks. The MainChain uses PoA or PoF; Sub-Chains use PoA. See `hierachain/consensus/`. |
| HieraChain | Hierarchical blockchain ledger for business use cases. |
| Node ID | Identifier of a HieraChain node (`NODE_ID`/`HRC_NODE_ID`). |
| World State | In-memory projection of the latest entity state derived from verified blocks; `hierachain/hierarchical/world_state.py`. |
| Journal | Write-ahead event log; `hierachain/journal/journal.py`. |
| Rollback | Transaction rollback owned by `hierachain/hierarchical/transaction_manager.py`; no global state rollback manager is provided. |
| Recovery | Runtime recovery through journal replay, validation, and deployment procedures. |
| Ordering | Event ordering; `hierachain/consensus/ordering/*`. |
| Remote anchor | Signed proof sent over HTTPS to a MainChain on another node; `hierachain/network/remote_anchor.py`. |
| Proof of Authority | PoA; Intra-Organization consensus; `hierachain/consensus/proof_of_authority.py`. |
| Proof of Federation | [PoF](consensus/pof.md) records signed publications, grants, revocations and receipts between organizations using PoA Sub-Chains as sources. `hierachain/hierarchical/federation.py` owns this workflow. [PoF linking](consensus/pof-linking.md) is the MainChain consensus of the same name. |
| API Key | API access key; `hierachain/security/verify/api_key_verifier.py`. |
| API-key brute-force protection | Tracks failed API-key authentication attempts by IP and applies temporary IP lockouts; the key prefix is used only for logging; `hierachain/security/brute_force_protector.py`. |
| Entity Tracer | Event tracing by entity; `hierachain/domains/utils/entity_tracer.py`. |
| Channel | Inter-organization private channel; `hierachain/hierarchical/channel/channel.py`. |
| Multi-Organization | Multi-org network; `hierachain/hierarchical/multi_org.py`. |
| Private Data | Private data collections; `hierachain/hierarchical/private_data.py`. |
| Ledger | Append-only chain of blocks storing business events. |
| Rate Limiting | Request rate limiting; configured in `hierachain/config/settings.py`. |
| HTTP Strict Transport Security | HSTS header; set it at the HTTPS reverse proxy. |
| Cross-Origin Resource Sharing | CORS; `hierachain/config/settings.py`. |
| Command Line Interface | CLI `hrc` tool; `hierachain/cli/*`. |
| API Ledger | REST API Ledger; `hierachain/api/ledger/*`. |
| API business | REST API business; `hierachain/api/business/*`. |
| API Admin | REST API Admin; `hierachain/api/admin/*`. |
| Cross-level State Sync | Cross-tier sync via `hierachain/cluster/cross_level_sync.py` + `hierachain/hierarchical/hierarchy_manager/` + the `HRC_CROSS_LEVEL_SYNC` setting. |
| Node identity | Runtime identity loaded from `HRC_VALIDATOR_IDENTITY`; see `hierachain/core/identity_loader.py`. |
