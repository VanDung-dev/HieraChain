# HieraChain tests

The suite is organized around what the product claims to be: a trustworthy
single-node hierarchical ledger for enterprise traceability/audit, where each
node signs its own blocks under Proof-of-Authority (PoA) and leaders can be
linked to each other through Proof-of-Federation (PoF) rotation. Tests that
cannot fail, tests of mocks asserting their own return values, and tests of
removed features were deleted during the 2026 restructuring; directory
membership below describes the intent of each group.

## Layout

| Path | Coverage |
| --- | --- |
| `unit/core/` | Blocks, chains, Merkle trees, Arrow data, hashing, serialization, world state |
| `unit/ordering/` | Single-node ordering: admission, journal-before-publish, idempotency, recovery, watchdog, adversarial inputs |
| `unit/consensus/poa/` | PoA as the node-local signing authority: membership, timing, signed main/sub-chain blocks |
| `unit/consensus/pof/` | PoF leader linking: rotation schedule, cross-leader block verification, the standalone quorum helper |
| `unit/hierarchical/` | HierarchyManager, main-chain proof anchoring, sub-chains, channels, federation, cross-chain recovery |
| `unit/domains/` | Domain events and entity lifecycle inside a sub-chain |
| `unit/security/` | Block/Ed25519 verification, API keys, revocation, brute-force protection, sanitization, ZK scope |
| `unit/adapters/` | SQLite/PostgreSQL/Redis storage adapters and the channel-ledger SQL storage |
| `unit/api/` | FastAPI server, ledger/business/admin routes, WebSocket, IPFS helpers |
| `unit/network/` | ZMQ transport lifecycle (experimental leader transport; not wired into proof submission) |
| `unit/config/` | Environment/settings capture and storage-backend selection |
| `unit/sdk/`, `unit/cli/`, `unit/cluster/` | Python clients, `hrc` CLI, cross-level sync regressions |
| `unit/regression/` | Cross-cutting regression packs (serialization, imports, input acceptance, runtime) |
| `integration/backends/` | Live PostgreSQL/Redis behavior; skip-gated without services (see below) |
| `integration/durability/` | Journal durability, determinism after recovery, confirmed-risk regressions, durable Redis ledger |
| `integration/cross_chain/` | Cross-chain 2PC and consensus integration through real managers |
| `integration/api/{ledger,business,admin}/` | In-process FastAPI tests per route group |
| `integration/zk_mock/` | Mock-proof binding checks. Mock proofs are SHA-256 fixtures, **not** production ZK security evidence (production proving/verifying is unimplemented) |
| `scenarios/` | Edge cases and recovery behavior |
| `scenarios/audit/` | End-to-end audit trail: one entity traced across sub-chains, anchored in the main chain, tamper-evident |
| `support/infra.py` | Test harness helpers (backend provisioning, registry/event assertions). Not a test file |
| `tooling/` | Checks about this repository's own tooling (docker scripts, type policy, CI gate, terminology). Excluded from the default run; invoke explicitly |

## PoA and PoF scope (as tested)

- **PoA (default, production-supported):** a block is valid when it is signed
  by a trusted authority key. Tests under `unit/consensus/poa/` and
  `unit/security/test_block_verifier.py` pin membership epochs, timing, and
  mandatory signatures. Production runtime validation rejects PoF and ZK
  modes; disabled-auth access and other fail-open edges are pinned by tests
  where they remain current behavior.
- **PoF (legacy rotating leader):** `validate_block` enforces the height
  rotation schedule and verifies **one** leader signature
  (`_verify_block_quorum`). The multi-signature helper
  `verify_quorum_signatures` (2n/3 + 1 distinct validators) exists but is
  not called by the block-validation path; `test_pof_leader_linking.py`
  tests rotation, cross-leader verification, tamper rejection, and the
  quorum helper as separate, honestly-named units. There is no replicated
  Byzantine consensus or automatic leader failover.
- **WebSocket block notifications:** `broadcast_new_block` currently has no
  production caller; subscribers receive accepted-event broadcasts. Tests
  cover the wired event path only.

## Markers

`pytest.ini` registers `recovery`, `integration`, `critical`, `high`,
`medium`, `low`, `stress`, `security`, `advanced`, `slow`, `docker`.
`conftest.py` assigns `integration`, `critical`, `security`, `recovery`,
and `slow` by path during collection (ordering lifecycle/recovery, block
verification, cross-chain recovery, audit traceability, and the PoF
linking tests are `critical`; backend/live files are `slow`), so e.g.
`-m critical` selects the durability core without per-file decoration.

## Environment preparation

Install the locked development dependencies and activate the repository
environment:

```bash
uv sync --frozen --extra dev
source .venv/bin/activate
export HRC_ENV=test
export HRC_AUTH_ENABLED=false
```

Use an expendable checkout without application data. The autouse
`clean_journal_data` fixture recursively deletes the repository's entire
`data/` directory at the beginning and end of each executed test session,
regardless of which file you select. Stop processes that use the same
data first.

Backend provisioning is lazy: docker/topology setup only runs when the
selected items include integration/backend tests (unit-only runs do not
pay for it). Files under `integration/backends/` skip their backend cases
when the required environment variables are missing; a run with skips
does not verify those backends. Use disposable services and databases.

| Variable | Consumers |
| --- | --- |
| `HRC_TEST_POSTGRES_URL` | `integration/backends/test_bulk_storage.py`, `test_registry_multiworker.py`, `test_cli_postgres.py`; `unit/core/test_block_event_ownership.py` |
| `HRC_P2_TEST_POSTGRES_URL` | `integration/backends/test_live_backends.py` |
| `HRC_P2_TEST_REDIS_URL` | `integration/backends/test_live_backends.py`, `test_redis_adapter_integration.py`; `unit/security/test_shared_redis_state.py` |
| `HRC_TEST_REDIS_PORT` | `integration/backends/test_registry_multiworker.py` |
| `HRC_REDIS_LEDGER_TEST_URL` / `HRC_REDIS_LEDGER_TEST_CONTAINER` | `integration/durability/test_redis_ledger.py` |

After provisioning, verify required backends with:

```bash
python -m pytest tests/integration/backends/test_live_backends.py -v --fail-on-skip
```

`--fail-on-skip` is defined in `tests/conftest.py` and makes any reported
skip fail the session.

## Run selected files and cases

Run files sequentially (journal state, database state, and background
workers can interfere when files share resources):

```bash
python -m pytest tests/unit/core/test_blockchain.py -v
python -m pytest tests/unit/consensus/pof/test_pof_leader_linking.py -v
python -m pytest tests/scenarios/audit/test_audit_traceability.py -v
python -m pytest tests/tooling/test_type_policy.py -v   # explicit tooling run
```

## Benchmarks

A few performance-shaped cases remain inside unit files (for example
`test_blockchain_performance_with_large_number_of_events`); they assert
real behavior and are not timing gates. For measurements use
`--benchmark-only` on a single case, or
[`scripts/benchmark_throughput.py`](../scripts/benchmark_throughput.py).
Results depend on the host; some cases assert elapsed-time limits and can
flake under shared CPU.

## Reports and CI

The CI workflow invokes pytest separately for each file under
`tests/unit`, `tests/integration`, and `tests/scenarios` on Python
3.11–3.14, plus a required backend job (PostgreSQL/Redis via
`--fail-on-skip`). Docker/stress suites under `docker/` are separate.
Inspect individual file outcomes and skips when assessing coverage:
passing local component tests does not establish live-backend or
deployed-cluster behavior.

## Additional tools

```bash
python -m scripts.static_analysis
python -m scripts.check_types          # typing gate vs .github/type-check-baseline.json
python -m scripts.verify_storage
```
