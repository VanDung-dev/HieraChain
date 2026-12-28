---
title: "Configuration"
description: "Environment variables and settings in hierachain/config/settings.py; override methods and default values."
icon: material/tune
---

# System configuration

## Purpose

This page lists the main HieraChain settings, their defaults, and how to override them. All values are defined in `hierachain/config/settings.py` and read from environment variables or constants.

## Scope

* Applies to API, CLI, and Sub-Chain/Main Chain components that run in the same Python process.
* Does not cover deployment plumbing such as Kubernetes manifests or reverse proxies. It only covers vars that HieraChain reads directly.

## Accessing configuration in code

```python
from hierachain.config.settings import settings

print(settings.API_HOST, settings.API_PORT)
print(settings.CONSENSUS_TYPE)
print(settings.AUTH_ENABLED)
```

## Environment variables and defaults

### Runtime environment

* `HRC_ENV` selects the config class; `ENV` is used when `HRC_ENV` is unset or blank. `HRC_ENV` takes precedence when both are set. Values are case-insensitive and ignore surrounding whitespace: `dev` / `development`, `test` / `testing`, or `production` / `prod` / `product` (default when both are blank: development). An unknown nonblank value raises an error instead of selecting development.
* `.env` is loaded before environment-backed settings are defined. Set `HRC_ENV_FILE` to use another dotenv file. Existing process environment values take precedence over values in that file.

### API

* `HRC_API_HOST` (default: `localhost` in dev, `127.0.0.1` in production)
* `HRC_API_PORT` (default: `2661`)
* `API_VERSION` (constant: `ledger`; business/admin routes have their own prefixes)

### Consensus and blockchain

* `HRC_CONSENSUS_TYPE` / `HRC_MAINCHAIN_CONSENSUS` (alias, default: `proof_of_authority`). `proof_of_federation` is an experimental per-chain consensus type and is rejected in production. [PoF Linking Layer over PoA](../consensus/pof-linking.md)
* `HRC_FEDERATION_CHANNEL` (default: empty). Set to the durable issuer-only channel ID to enable PoF publication and access control. The sharing workflow uses PoA Sub-Chains. [PoF setup](../consensus/pof.md)
* `HRC_POF_VALIDATORS` (PoF linking only): JSON object keyed by validator ID; each entry requires a unique Ed25519 `public_key` in hex and may set `base_url` and an optional per-peer `transport_token`. Missing or duplicate public keys are rejected. [PoF Linking Layer over PoA](../consensus/pof-linking.md)
* `HRC_POF_TRANSPORT_TOKEN` (PoF linking only): fallback transport credential used when a validator entry has no `transport_token`; per-peer credentials are scoped to the receiving node's leader entry or the requesting leader entry. Plain-HTTP peer URLs are refused except loopback.
* `HRC_POF_ALLOW_LEGACY_SIGNATURES` (default: `false`). When `true`, PoF verification accepts legacy raw block-hash signatures for historical data and logs a warning; use only for migration, since versioned endorsement signatures are the default format.
* `HRC_BLOCK_INTERVAL` (default `0.0` seconds) sets additional PoA spacing. A positive interval makes validation require at least half that spacing. Sub-Chain ordering defaults to `block_size=50` and `batch_timeout=1.0` second.
* Call `HierarchyManager.configure_auto_proof_submission(enabled, interval=60.0)` to control automatic proof submission. It is disabled by default.
* `HRC_VALIDATOR_IDENTITY`: complete node identity file path (default: `validator_key.json`). It requires node/MSP IDs, signing private/public keys and transport private/public keys; the two-field `hrc key generate` output alone is insufficient. See [Quickstart](../getting-started/quickstart.md).
* `HRC_BLOCK_TRUSTED_KEYS_FILE`: required JSON file mapping `creator_id` to Ed25519 public-key hex. The local block signing key in `HRC_VALIDATOR_IDENTITY` must match its entry. Missing or mismatched files stop chain/API startup. Every block, including genesis, requires a trusted signature. Existing unsigned chains need migration before startup.
* For routine block signing key rotation, set both `block_signing_key_id` and `block_signing_key` in the identity file. The latter holds the Ed25519 private key in hex. Provision a fresh ID and its public key in the trust file before rotating. Retain the public keys of historical blocks so full startup verification can check them. New blocks use the configured ID as `creator_id` while the node and federation retain their existing identity and signing credentials. Identities without these fields continue to use `node_id` and the existing signing key for blocks.

### Storage and cache

* `HRC_STORAGE_BACKEND` / `DATABASE_URL` / `HRC_DATABASE_URL` (defaults: `postgres` in development and production, `memory` in tests; recognized values: `sqlite`, `postgres` / `postgresql`, `redis`, `memory`). An unknown backend stops API startup and chain storage initialization. `HierarchyManager` and Sub-Chain orderers use `RedisLedgerAdapter` for `redis`, requiring a writable primary, healthy AOF, fsync on every write, no eviction and no truncated AOF loading; see [Redis ledger requirements](../modules/storage.md#redis-ledger). Redis remains available for the separate indexing, authentication-state, and rate-limit adapters.
* In production, when the selected backend is PostgreSQL, set `DATABASE_URL` or `HRC_DATABASE_URL` explicitly. API startup rejects the built-in local fallback URL; it does not test database connectivity.
* `DATABASE_URL` takes precedence when nonblank. An empty or whitespace-only value falls back to `HRC_DATABASE_URL`.
* If PostgreSQL is unavailable, chain storage initialization fails. Set `HRC_STORAGE_BACKEND=sqlite` to select SQLite explicitly.
  Without a database URL, this uses `hierachain.db` for MainChain storage and `data/<chain>/hierachain.db` for each managed Sub-Chain orderer. An explicitly configured SQL backend and database URL must agree.
* With `HRC_STORAGE_BACKEND=memory`, the hierarchy uses an in-memory registry and each orderer uses a private in-memory SQLite database for blocks. Local ordering journals still use files. Use a durable ledger backend for recovery across process restarts.
* Cache instances: `AdvancedCache(max_size=10000, eviction_policy="lru")` accepts per-instance settings; `set(key, value, ttl=...)` sets entry TTL. `KeyManager` uses its own key/permission caches and `cache_ttl` (default: `300` seconds). Ordering's `block_cache_size` remains a service configuration key (default: `100`), not a `Settings` attribute.
* Removed unused configuration: `ADVANCED_CACHING_ENABLED`, `BLOCK_CACHE_SIZE`, `EVENT_CACHE_SIZE`, `ENTITY_CACHE_SIZE`, `BLOCK_CACHE_POLICY`, `EVENT_CACHE_POLICY`, `ENTITY_CACHE_POLICY`, `ENTITY_TTL`, and `hierachain.core.cache.DEFAULT_CACHE_CONFIG`. These names never controlled runtime caches; remove direct imports/accesses and configure the cache instance or service that actually uses them.
* DB: `DATABASE_URL` (development fallback: `postgresql://localhost:5432/hierachain`, with no embedded credentials; do not rely on this fallback in production)
* Redis: `HRC_REDIS_HOST` or `REDIS_HOST` (`localhost`), `HRC_REDIS_PORT` or `REDIS_PORT` (`6379`), `REDIS_DB` (`0`). HRC-prefixed names take precedence.

### IPFS (off-chain storage)

* `HRC_IPFS_ENABLED` (default: `false`). Turns IPFS on or off for large data.
* `HRC_IPFS_HOST` (default: `/ip4/127.0.0.1/tcp/5001`). IPFS daemon address.
* `HRC_IPFS_AUTO_PIN` (default: `true`). Pins data after upload so it is not garbage collected.
* `HRC_IPFS_TIMEOUT` (default: `120` seconds). Max wait for IPFS calls.
* `HRC_IPFS_ENCRYPTION_KEY`: required by the IPFS environment factory, exactly 64 hex characters (32 bytes). Missing or invalid values raise `IPFSError`. Nodes reading the same encrypted object need the same key, nonce and metadata AAD; preserve the key across restarts.

### Parallel processing and resources

* `HRC_EVENT_POOL_MAX_SIZE` (default: `10000`) bounds the ordering event queue.

### Security and authentication

* Authentication: `HRC_AUTH_ENABLED` (default `false` in dev/test and required `true` in production; an explicit `false` prevents production startup)
* `HRC_API_KEYS_FILE`: required in production. Path to a readable, nonempty JSON key map; keys must be at least 32 characters and each entry needs a `user_id` and nonempty `permissions` list. The file is loaded when the API app starts; changing the key map still requires recreating each node or restarting each direct process.
* `HRC_API_KEY_REVOCATIONS_DB` (default: `data/api_key_revocations.sqlite3`): durable local API key revocations and brute-force lockouts for the production API. All workers on one host must use the same persistent, writable file.
* `HRC_AUTH_STATE_REDIS_URL` (optional): when set, API key revocations, brute-force lockouts, secure-event nonce replay guards and the verify-identity rate limit use the same Redis instance across hosts. Configure Redis persistence if this state must survive a Redis restart. Backend errors reject the request rather than using local state.
* `HRC_API_STATE_DB` (optional, default: empty): when set and `HRC_AUTH_STATE_REDIS_URL` is empty, secure-event nonce replay guards and the verify-identity rate limit use this shared SQLite file. This is the multi-worker option for one host; leave empty to use the process-local memory fallback.
  The single-writer Compose profile sets this to `/app/data/api-state.sqlite3` on the writer volume.
* `HRC_API_KEY_LOCATION` (`header`), `HRC_API_KEY_NAME` (`X-API-Key`)
* `HRC_PRIVATE_COLLECTION_KEY`: a 32-byte hex wrapping key required for persistent private collections. Keep it outside the ledger database and share it with processes that open the same registry. On opening a legacy registry, HieraChain generates fresh collection keys and re-encrypts existing entries before saving the migrated registry. Backups made before migration can still contain the previous keys.
* `HRC_MASTER_KEY_SOURCE=env` remains accepted for compatibility with the existing environment-secret behavior. Other `HRC_MASTER_KEY_SOURCE` values and any nonempty `HRC_MASTER_KEY_FILE` stop configuration loading with an error because no alternate master-key provider is implemented. This does not change the separate `FileVaultProvider` API.
* Brute-force protection:
    * `HRC_BF_MAX_FAILURES` (default: `5`)
    * `HRC_BF_LOCKOUT_SECONDS` (default: `900` = 15 minutes)
    * `HRC_BF_WINDOW_SECONDS` (default: `300` = 5 minutes)
    * Redis lockout TTL follows `HRC_BF_LOCKOUT_SECONDS`; lockout checks read the shared key on each request. SQLite and Redis count failures atomically across workers. Redis uses its server time and an atomic Lua update for the failure window and lockout threshold. Memory/file attempt counts remain local to one process.

### Node identity

* `HRC_NODE_ID` (default: `default-node`; `NODE_ID` is a fallback alias). HRC-prefixed names take precedence.

### CORS

* `HRC_CORS_ALLOW_ALL` (`true` in dev, `false` in production)
* `HRC_CORS_ORIGINS` (CSV list of domains; production requires explicit values)
* `CORS_ALLOW_METHODS` (list of allowed methods)
* `CORS_ALLOW_HEADERS` (list of allowed headers)

### HTTPS

HieraChain does not add `Strict-Transport-Security`. Configure HSTS at the HTTPS reverse proxy.

### Rate limiting

* `HRC_RATE_LIMIT` (`false` in dev/test; `true` in production)
* `HRC_RATE_LIMIT_RPM` (default: `100` requests/minute)
* `HRC_RATE_LIMIT_BACKEND`: `memory` (single node) or `redis` (multi-node or cluster).
* With the `redis` backend, Redis errors and timeouts reject non-exempt requests with HTTP 503 (fail-closed). Redis checks run off the API event loop.
* The admin replay/rate-limit store is separate from `HRC_RATE_LIMIT_BACKEND`: configure `HRC_API_STATE_DB` or `HRC_AUTH_STATE_REDIS_URL`. If the configured store is unavailable, secure-event and verify-identity requests return HTTP 503 instead of falling back to process-local state.

### Monitoring and metrics

* `/metrics` is always enabled at the application level (admin permission required) and exports the default Prometheus registry plus ledger business gauges.
* `HRC_TRUSTED_PROXIES` (default: `127.0.0.1`). Trusted reverse proxy IPs (for HTTP/2, HTTP/3).

### Zero-knowledge (ZK)

* `HRC_ENABLE_ZK_PROOFS` (default: `false`)
* `HRC_ZK_MODE` (`mock` or `production`, default `mock`)
* `HRC_ZK_VERIFICATION_KEY`, `HRC_ZK_PROVING_KEY`, `HRC_ZK_CIRCUIT` (file paths)
* `HRC_ZK_REQUIRED_MAINCHAIN` (default: `false`)

Production startup rejects `HRC_ENABLE_ZK_PROOFS=true` and `HRC_ZK_REQUIRED_MAINCHAIN=true`. Production proving and verification are unavailable.

Mock is for development only. When `HRC_ENV=production`, constructing `ZKProver` with `mode="mock"` raises `ZKProvingError`; production proving/verifying is still unimplemented. Enabling flags or configuring keys/circuits does not supply a production backend.

### Cross-level state sync

* `HRC_CROSS_LEVEL_SYNC` (default: `true`)
* `HRC_CROSS_LEVEL_BATCH` (default: `100`)
* `HRC_CROSS_LEVEL_TIMEOUT` (default: `30.0` seconds)
* `HRC_AUTO_PROOF_SUBMISSION` (runtime default `false`) lets managed Sub-Chains submit due proofs to MainChain during idle periods. The single-writer Compose profile enables it by default.
* `HRC_PROOF_SUBMISSION_INTERVAL` (default `60` seconds) sets the minimum interval between automatic proof submissions, and the interval of ledger reconciliation and witness anchoring. Use a positive integer. A block containing only the previous anchor's acknowledgement and consensus metadata does not trigger another anchor.
* `HRC_REMOTE_MAINCHAIN_URL` (default empty): base URL of an external MainChain used as a witness. When set, every managed Sub-Chain is anchored there automatically, independently of `HRC_AUTO_PROOF_SUBMISSION`. Use HTTPS outside a trusted network. See [Automatic witness and reconciliation](../modules/cluster.md).
* `HRC_REMOTE_MAINCHAIN_API_KEY` (default empty): API key sent to the witness; it needs the `proofs` permission.
* `HRC_2PC_TTL_SECONDS` (default: `86400`): retention for resolved cross-chain transactions in coordinator memory. Unresolved or actively claimed transactions are never pruned; `0` disables pruning.

### Integration

Applications own ERP synchronization and submit business events through REST or the SDK. See [Web2 integration](../how-to/integrate-web2.md).

### Settings without runtime support

`HRC_BLOCK_CREATION_MODE`, `HRC_BLOCK_MAX_WAIT_SEC`, `HRC_PARQUET_ROLL_INTERVAL`, `HRC_POSTGRES_SYNC_MODE` and `HRC_SQL_RETENTION_DAYS` are not read by `hierachain/config/settings.py`; setting them has no effect. HieraChain does not change batching, rotate Parquet, start a SQL batch worker or purge old events from these names. Configure batching on the ordering service/Sub-Chain itself.

### Logging

* `LOG_LEVEL`: the selected environment class fixes this attribute to `DEBUG` in dev/test and `WARNING` in production. Setting the `LOG_LEVEL` environment variable does not override those class values.
* `HRC_LOG_FORMAT`: `text` (default) or `json` (for centralized logging like ELK/Loki).
* `HRC_LOG_SQL_DETAIL` (default: `false`)

The launchers configure Uvicorn separately: `python -m hierachain` selects `debug` for a DEBUG settings level and `info` otherwise; `hrc node start` uses `info`. `HRC_LOG_FORMAT` controls the application formatter.

### CLI

* `CLI_CONFIG_FILE` (default: `data/config.yaml`; default node config used by `hrc --config`)

## Example .env (development)

Add a signing identity and trusted-key map from the [Quickstart](../getting-started/quickstart.md) before initializing chains.

```dotenv
HRC_ENV=dev
HRC_API_HOST=0.0.0.0
HRC_API_PORT=2661
HRC_CONSENSUS_TYPE=proof_of_authority
HRC_AUTH_ENABLED=false
HRC_CORS_ALLOW_ALL=true
DATABASE_URL=postgresql://localhost:5432/hierachain
```

## Recommended production configuration (minimum)

```dotenv
HRC_ENV=production
HRC_API_KEYS_FILE=/run/secrets/api_keys.json
HRC_VALIDATOR_IDENTITY=/run/secrets/identity.json
HRC_BLOCK_TRUSTED_KEYS_FILE=/run/secrets/trusted_block_keys.json
HRC_API_KEY_REVOCATIONS_DB=/var/lib/hierachain/api_key_revocations.sqlite3
HRC_NODE_ID=node1
HRC_API_HOST=0.0.0.0
HRC_AUTH_ENABLED=true
HRC_CORS_ALLOW_ALL=false
HRC_CORS_ORIGINS=https://portal.example.com
HRC_RATE_LIMIT=true
DATABASE_URL=postgresql://user:pass@db:5432/hierachain
HRC_STORAGE_BACKEND=postgres
HRC_IPFS_ENABLED=true
HRC_IPFS_HOST=/ip4/ipfs/tcp/5001
HRC_IPFS_ENCRYPTION_KEY=your_32_byte_hex_key_here
```
