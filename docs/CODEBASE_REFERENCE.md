# HieraChain codebase reference

This reference maps the implementation under `hierachain/`. Paths below are relative to the repository root. For maintained behavior descriptions, use the paired [English code map](en/reference/code-map.md) and [Vietnamese code map](vi/reference/code-map.md).

HieraChain records business events in a two-tier ledger. Sub-Chains retain domain event data; the MainChain records proof anchors and hierarchy registration events. `HierarchyManager` coordinates lifecycle, durable recovery and proof submission.

## Event representation

The REST request schema uses `event_type`; stored ledger events use `event`. The Arrow event table has seven columns: `entity_id`, `event`, `timestamp`, `details`, `details_cid`, `details_nonce` and `data`. Canonical event payloads preserve nested JSON values for hashing and durable storage.

```mermaid
flowchart TD
    Manager["HierarchyManager"] --> Main["MainChain: proof anchors and registration"]
    Manager --> Sub["Sub-Chains: business events"]
    Sub -->|Explicit proof submission / cross-level sync| Main
```

## Core and state

| Source | Responsibility |
| --- | --- |
| `hierachain/core/block.py` | Arrow event tables, canonical payloads, block hashes and Merkle roots |
| `hierachain/core/blockchain.py` | Signed chain history, pending events, finalization and event indexes |
| `hierachain/core/event_query.py` | Entity/event query helpers |
| `hierachain/core/merkle_tree.py` | Merkle roots and shared hashing helpers |
| `hierachain/core/cache.py` | Configurable LRU/LFU/FIFO/TTL cache strategies |
| `hierachain/core/parquet_log.py` | Parquet event-log utilities |
| `hierachain/core/utils.py` | Event construction and structure helpers |
| `hierachain/config/serialization.py` | Shared JSON and canonical JSON serialization |
| `hierachain/hierarchical/world_state.py` | State projection from block events |

A block's structural check does not establish signature trust. Durable readers and writers use block verification with trusted public keys, including for genesis. See [Core](en/modules/core.md) · [Core tiếng Việt](vi/modules/core.md).

## Hierarchy and domains

| Source | Responsibility |
| --- | --- |
| `hierachain/hierarchical/main_chain/base.py` | MainChain lifecycle, consensus selection, registration, finalization and reporting |
| `hierachain/hierarchical/main_chain/proof_ledger.py` | Proof records, their indexes and durable confirmation |
| `hierachain/hierarchical/main_chain/registrations.py` | Signed Sub-Chain registrations and their consensus authorities |
| `hierachain/hierarchical/sub_chain/base.py` | Sub-Chain lifecycle, ordering integration, finalization and domain operations |
| `hierachain/hierarchical/sub_chain/anchoring.py` | Main Chain connection, proof submission and acknowledgements |
| `hierachain/hierarchical/sub_chain/rehydration.py` | Checks for restoring the local chain and its snapshot at startup |
| `hierachain/hierarchical/sub_chain/snapshot.py` | Signed projection snapshots under `data/<chain>/snapshot.json` |
| `hierachain/hierarchical/hierarchy_manager/base.py` | Coordinator facade and storage selection |
| `hierachain/hierarchical/hierarchy_manager/recovery.py` | Restore and verify durable history |
| `hierachain/hierarchical/hierarchy_manager/registry.py` | Persist and restore hierarchy/access metadata |
| `hierachain/hierarchical/channel/` | Organization channel ledgers, policies and queries |
| `hierachain/hierarchical/multi_org.py` | Organization and network models |
| `hierachain/hierarchical/private_data.py` | Private-collection and endorsement models |
| `hierachain/hierarchical/transaction_manager.py` | Cross-chain two-phase commit coordinator |
| `hierachain/domains/chains/base_chain.py` | Entity registry, operation projection and domain rules |
| `hierachain/domains/chains/domain_chain.py` | Domain operations and participant behavior |
| `hierachain/domains/chains/tx_manager.py` | Participant prepare/commit/rollback handling |
| `hierachain/domains/chains/metrics.py` | Operation counts and success/quality/approval rates |
| `hierachain/domains/events/` | Base/domain event models and event factories |
| `hierachain/domains/utils/entity_tracer.py` | Cross-chain entity traces and lifecycle summaries |

`HierarchyManager.create_sub_chain()`, the CLI and the REST chain-creation route all create a `DomainChain`. `EntityTracer.trace_entity()` returns per-chain summaries under `chain_details`. Operation metrics do not include latency percentiles.

Two-phase commit records the commit decision before participant commit calls. A missing acknowledgement after that decision leads to forward recovery or `IN_DOUBT`; rollback applies to prepare failures before the durable commit decision.

See [Hierarchy](en/modules/hierarchical.md) · [Phân cấp](vi/modules/hierarchical.md), and [Domains](en/modules/domains.md) · [Domain](vi/modules/domains.md).

## Consensus and ordering

MainChain selects PoA or PoF through `HRC_MAINCHAIN_CONSENSUS`; `HRC_CONSENSUS_TYPE` is a fallback alias. Sub-Chains accept only PoA.

| Source | Responsibility |
| --- | --- |
| `hierachain/consensus/proof_of_authority.py` | Authority-based block creation and validation; default spacing is 0 seconds |
| `hierachain/consensus/proof_of_federation.py` | Validator registration and rotating leader schedule; separate 5-second interval |
| `hierachain/consensus/endorsements.py` | Leader endorsement signatures and quorum verification |
| `hierachain/consensus/pof_config.py` | Validator set from the environment and production readiness checks |
| `hierachain/consensus/pof_votes.py`, `hierachain/consensus/pof_voter.py` | Votes, certificates, and the lock rules that keep one block per height |
| `hierachain/consensus/pof_client.py` | Concurrent requests to the other federation members |
| `hierachain/hierarchical/main_chain/federation.py` | MainChain rounds: leader slots, voting and catch-up |
| `hierachain/consensus/ordering/service.py` | Ordering facade, event acceptance, lockdown/resume and journal compaction |
| `hierachain/consensus/ordering/lifecycle.py` | Start, watchdog and shutdown |
| `hierachain/consensus/ordering/certifier.py` | Event certification |
| `hierachain/consensus/ordering/block_builder.py` | Event batches |
| `hierachain/consensus/ordering/processor.py` | Asynchronous certification and processing |
| `hierachain/consensus/ordering/block_manager.py` | Block finalization, signing and commit |
| `hierachain/consensus/ordering/storage.py` | Trusted block verification and persistence |
| `hierachain/consensus/ordering/recovery.py` | Journal replay and recovery |
| `hierachain/consensus/ordering/metrics.py` | Ordering statistics |

PoF uses `Validators[(block_index + slot) % validator_count]` for the expected leader, so the next member takes over when a leader does not finish its 10-second slot. A block is final after a quorum has endorsed it and voted twice for it.

```mermaid
flowchart LR
    Caller["REST / SDK / CLI / Python caller"] --> Access["Entry-point access checks, where applicable"]
    Access --> Journal["Journal event acceptance"]
    Journal --> Order["Queue, certify and batch"]
    Order --> Block["Finalize and sign block"]
    Block --> Store["Verify trusted block and persist"]
    Store --> Consume["Consume committed block and update projection"]
    Consume --> Anchor["Explicit proof submission / cross-level sync"]
```

This diagram describes the Sub-Chain ordering path. API acknowledgement is distinct from finalized block/proof visibility. WebSocket helpers deliver notifications and do not submit ledger events. Policy evaluation is specific to each entry point; it is not an automatic step for every direct Python operation.

See [Consensus](en/architecture/consensus.md) · [Đồng thuận](vi/architecture/consensus.md).

## Storage and recovery

| Source | Responsibility |
| --- | --- |
| `hierachain/adapters/database/sqlite_adapter.py` | Durable SQLite blocks and hierarchy/channel data |
| `hierachain/adapters/database/postgres_adapter.py` | Durable PostgreSQL blocks and hierarchy/channel data |
| `hierachain/adapters/database/redis_ledger.py` | Durable Redis blocks and hierarchy/channel data |
| `hierachain/adapters/database/redis_adapter.py` | Auxiliary Redis state operations |
| `hierachain/adapters/database/redis_rate_limiter.py` | Redis rate-limiter backend |
| `hierachain/adapters/database/auth_state.py` | Persistent API authentication state |
| `hierachain/journal/journal.py` | Length-framed Arrow journal batches and event replay |
| `hierachain/cluster/cross_level_sync.py` | Proof synchronization and cross-level state tracking |

The hierarchy accepts SQLite, PostgreSQL, a durable primary Redis via `RedisLedgerAdapter`, or process-local memory storage. Redis requires healthy AOF, fsync on every write, no eviction, no fsync bypass during rewrites, and no truncated AOF loading. CLI chain/event commands require SQLite or PostgreSQL. Preserve both the database and the per-chain ordering journals for recovery.

`EventJournal` provides durable write-ahead event logging. Recovery depends on `OrderingRecovery` replay and the owning component's actual error-handling path.

## API, clients and CLI

| Source | Responsibility |
| --- | --- |
| `hierachain/api/server.py` | FastAPI app, middleware, router registration and startup/shutdown |
| `hierachain/api/ledger/router.py`, `hierachain/api/ledger/schemas.py` | Ledger routes and request/response schemas |
| `hierachain/api/ledger/` | Ledger endpoint implementations |
| `hierachain/api/business/router.py`, `hierachain/api/business/schemas.py` | Business routes and schemas |
| `hierachain/api/business/` | Business endpoint implementations |
| `hierachain/api/admin/endpoints.py` | Status, reconciliation, maintenance, identity and signed-event endpoints |
| `hierachain/api/internal.py`, `hierachain/api/internal_pof.py` | Remote-anchor and federation routes between nodes |
| `hierachain/api/websocket/` | Connections, subscriptions, message builders and event delivery |
| `hierachain/api/storage/ipfs_client.py`, `hierachain/api/storage/encryption.py` | Explicit IPFS upload/download with AES-256-GCM |
| `hierachain/api/storage/endpoint_helpers.py` | Inline/CID selection and optional CID resolution |
| `hierachain/sdk/client.py`, `hierachain/sdk/async_client.py` | Sync/async HTTP clients with retry and circuit-breaker handling |
| `hierachain/cli/` | Click command groups: `chain`, `event`, `key`, `node`, `verify` |
| `hierachain/cli/store.py` | Config loading and invocation-owned durable hierarchy manager |
| `hierachain/cli/backup.py` | Offline node backup and restore with a SHA-256 manifest |

The REST groups are named `/api/ledger`, `/api/business` and `/api/admin`; they are not numbered API versions. The server broadcasts an event to WebSocket subscribers when a submission is newly accepted. The default `all` subscription receives the events of every chain the caller may read; channel events reach only connections subscribed to that channel. Block commits are not broadcast.

Private-collection members write, endorse and read encrypted data through the business routes. There are no contract routes.

Event routes accept inline payloads or existing CID references. They do not upload large payloads; `POST /api/ledger/chains/{chain_name}/payloads` stores one on IPFS. The environment-configured IPFS client requires a stable `HRC_IPFS_ENCRYPTION_KEY` containing 64 hexadecimal characters. SDK CID resolution is opt-in.

CLI chains attach to `--parent main`; nested parent chains are unsupported. `store.py` reuses configured durable storage across invocations rather than persisting chain history in a CLI JSON cache. Use `hrc --help` and each group's `--help` for exact arguments.

See [Ledger API](en/reference/api-ledger.md) · [API ledger tiếng Việt](vi/reference/api-ledger.md), [Business API](en/reference/api-business.md) · [API business tiếng Việt](vi/reference/api-business.md), and [CLI](en/modules/cli.md) · [CLI tiếng Việt](vi/modules/cli.md).

## Security

| Source | Responsibility |
| --- | --- |
| `hierachain/core/identity_loader.py` | Load the node's signing identity and trusted block keys |
| `hierachain/security/key_manager.py` | API key lifecycle and cached lookups |
| `hierachain/security/key_provider.py` | Signing-provider interface, local key provider and password-encrypted file vault |
| `hierachain/security/brute_force_protector.py` | Failed authentication tracking |
| `hierachain/security/verify/api_key_verifier.py` | Request API key, permissions and brute-force checks |
| `hierachain/core/block_verifier.py` | Canonical hash, Merkle, chain-link and trusted signature checks |
| `hierachain/security/verify/signature_verifier.py` | Signature verification helpers |
| `hierachain/core/cryptographic.py` | Ed25519 key pairs, signing and signature verification |
| `hierachain/security/sanitization.py` | Context-specific string/data transformations |
| `hierachain/config/secure_logging.py` | Security/audit logging helpers |
| `hierachain/security/key_file.py` | API key file: scopes, loading, adding a key, revocation store |

API-key authentication is conditional in base/dev/test settings and mandatory in production. MSP and policy helpers need explicit use; their presence does not authenticate every Python operation. Sanitization is not a complete SQL/NoSQL/shell injection or schema-validation boundary.

Hierarchical block signing uses Ed25519. The standalone `BlockVerifier` also supports trusted PEM EC/RSA/Ed25519/Ed448 public keys. `verify_chain()` checks the supplied sequence, including genesis, but does not prove it reaches an independently expected latest tip; an empty sequence is accepted.

See [Authorization](en/security/authorization-access-control.md) · [Phân quyền](vi/security/authorization-access-control.md).

## Network, integration and operations

| Source | Responsibility |
| --- | --- |
| `hierachain/network/remote_anchor.py` | Signed anchor envelopes, HTTP client and receipts for a remote Main Chain |

TLS termination for HTTP belongs to the deployment gateway.

There is no Arrow Flight client, ERP adapter directory, or Kubernetes namespace manager under `hierachain/`.

See [Deployment](en/architecture/deployment.md) · [Triển khai](vi/architecture/deployment.md).

## Configuration

Load environment variables before importing HieraChain. `settings.py` reads the dotenv path selected by `HRC_ENV_FILE`. Environment subclasses override some base defaults, and validation helpers return messages for callers to handle; they do not automatically validate every startup setting.

| Variable | Current behavior |
| --- | --- |
| `HRC_ENV` | Selects development/test/production settings; development is the fallback |
| `HRC_MAINCHAIN_CONSENSUS` | MainChain PoA/PoF selection; fallback alias `HRC_CONSENSUS_TYPE`, default `proof_of_authority` |
| `HRC_BLOCK_INTERVAL` | PoA spacing, default 0; PoF keeps its separate 5-second interval |
| `HRC_STORAGE_BACKEND` | Explicit storage choice; otherwise infer SQLite/PostgreSQL from the configured database URL or use the environment default |
| `DATABASE_URL` / `HRC_DATABASE_URL` | First nonblank value wins, in that order |
| `HRC_VALIDATOR_IDENTITY` | Persistent node identity path, default `validator_key.json` |
| `HRC_BLOCK_TRUSTED_KEYS_FILE` | Operator-provisioned trusted public-key map for block history |
| `HRC_AUTH_ENABLED` | Base/dev/test default false; production requires true |
| `HRC_ENABLE_ZK_PROOFS` / `HRC_ZK_REQUIRED_MAINCHAIN` | Not supported; `true` is rejected at startup |
| `HRC_IPFS_ENABLED` | API CID resolution integration, default false |
| `HRC_IPFS_HOST` | IPFS API multiaddr, default `/ip4/127.0.0.1/tcp/5001` |
| `HRC_IPFS_ENCRYPTION_KEY` | Stable 32-byte key encoded as 64 hex characters; required by the environment factory |

Base/development/production storage defaults to PostgreSQL; test settings default to memory unless a backend or database URL is supplied. The default database string is `postgresql://hiera:hiera@localhost:5432/hierachain`; production PostgreSQL startup requires an explicitly configured URL.

For complete defaults, startup requirements and integration limits, use [Configuration](en/reference/config.md) · [Cấu hình](vi/reference/config.md). For development commands, use [Developer guide](DEV_GUIDE.md).
