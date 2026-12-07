---
title: "Adapters Module"
description: "Database adapters for SQLite, PostgreSQL, and Redis in hierachain/adapters/database/."
icon: material/vector-polyline
---

# Adapters Module (`hierachain/adapters/*`)

## 1. Overview

The `adapters` module provides the persistence layer for HieraChain. The core system defines common interfaces for database operations, allowing operators to select or switch database backends without changing business logic or consensus code.

### Main roles

* Standardizes database read and write operations for chains, blocks, events, proofs, and entity state.
* Supports multiple environments, with PostgreSQL as the default and SQLite as an explicitly selected backend.
* Enforces data isolation and input sanitization across database engines.

## 2. Available database adapters

All storage adapters reside in `hierachain/adapters/database/`.
The shared adapter interfaces are defined in `contract.py`. `sql_types.py` describes SQL driver capabilities and stored block and chain shapes. `redis_types.py` describes the synchronous Redis commands consumed by the adapters.

### 2.1 SQLite Database Adapter (`sqlite_adapter.py`)

An explicitly selected adapter for local deployments. PostgreSQL failure does not select SQLite automatically.

* Technology: SQLite3 via `sqlite3` and `hierachain/adapters/database/base/sql_adapter.py` (`SQLBase`).
* Schema: Initialized through `sqlite_schema.py`, creating tables for `chains`, `blocks`, `events`, `proofs`, and `chain_state`.
* Strengths: File-based storage and atomic writes without a separate database service.
* Indexes: Cover event IDs, entity IDs, event types, timestamps, chain names, and block hashes. Blocks also have a uniqueness constraint on `(chain_name, index)`.

### 2.2 PostgreSQL Database Adapter (`postgres_adapter.py`)

The relational database adapter for multi-node and enterprise deployments.

* Technology: PostgreSQL with connection pooling.
* Schema: Initialized through `postgres_schema.py` for the same ledger records as SQLite, using PostgreSQL column types and indexes.
* Strengths: High concurrent write capacity, connection pooling, enterprise backup tooling.
* `_execute_get_proof_history` is overridden with PostgreSQL `%s` placeholders; the inherited SQLite-style `?` form would fail on this driver.
* `__str__`/`__repr__` mask the password embedded in `database_url`.
* Query support uses SQL event indexes; partitioning is not automatically configured by this adapter.

### 2.3 Redis Database Adapter (`redis_adapter.py`)

There are two Redis adapters. `RedisStorageAdapter` supports auxiliary lookup and registry operations. HieraChain selects `RedisLedgerAdapter` in `redis_ledger.py` for `HRC_STORAGE_BACKEND=redis`.

* Technology: Redis via `redis-py`.
* Auxiliary layouts use hashes for chain metadata, JSON records for indexed events, and lists for proof history.
* The ledger adapter appends signed blocks to per-chain lists and reads events from those blocks. It checks the primary's AOF, fsync, eviction, and recovery configuration before accepting writes. See [Redis ledger requirements](./storage.md#redis-ledger).

## 3. Adapter comparison

| Feature | SQLiteAdapter | PostgresAdapter | RedisLedgerAdapter |
| :--- | :--- | :--- | :--- |
| Storage type | Relational file | Relational server | In-memory key-value |
| Typical deployment | Local storage on one host | Shared relational storage | Ledger storage on a Redis primary configured for durability |
| Query path | SQL | SQL | Scan canonical block lists |
| Persistence | SQLite commits | PostgreSQL commits | AOF with fsync on each write |
| External service | None | PostgreSQL | Redis |

## 4. Configuration and usage

### Configuration via settings

Set the storage backend using environment variables:

```bash
# Available backends: sqlite, postgres, redis, memory
export HRC_STORAGE_BACKEND=sqlite
export DATABASE_URL="sqlite:///data/ledger.db"

# Or for PostgreSQL
# export HRC_STORAGE_BACKEND=postgres
# export DATABASE_URL="postgresql://user:pass@localhost:5432/hierachain"
```

### Usage in code

#### Using SQLite

```python
from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter

adapter = SQLiteAdapter("data/ledger.db")
stats = adapter.get_chain_statistics("supply_chain_ledger")
print(f"Total blocks: {stats['total_blocks']}")
```

#### Using PostgreSQL

```python
from hierachain.adapters.database.postgres_adapter import PostgresAdapter

adapter = PostgresAdapter(database_url="postgresql://user:pass@localhost:5432/hierachain")
stats = adapter.get_chain_statistics("supply_chain_ledger")
print(f"Total blocks: {stats['total_blocks']}")
```

#### Using Redis

```python
from hierachain.adapters.database.redis_adapter import RedisStorageAdapter

adapter = RedisStorageAdapter(host="localhost", port=6379, db=0)
stats = adapter.get_chain_statistics("supply_chain_ledger")
print(f"Total blocks: {stats['total_blocks']}")
```

## 5. Security and validation

### Path traversal protection

The chain-creation API restricts chain names to letters, digits, underscores, and hyphens. `SQLiteAdapter` rejects database paths containing `..`. Configure database locations through trusted deployment settings.

### Secure logging

Adapters log queries and connection events through `SecureLogger`, redacting database credentials, auth tokens, and sensitive business details.

## 6. Maintenance and retention

* `HRC_SQL_RETENTION_DAYS` is not read by `hierachain/config/settings.py` and no runtime retention worker consumes it. No automatic event-history purge is wired to this name.
* Logging and journals: Persistent binary journals and forensic error records use `hierachain/core/parquet_log.py` and `hierachain/error_mitigation/journal.py`, keeping chain persistence decoupled from diagnostic logging.

## Related

* [Storage Module](./storage.md)
* [Configuration Reference](../reference/config.md)
* [Security Overview](./security.md)

Direct adapter callers manage connection lifetime and call `close()` when finished.
