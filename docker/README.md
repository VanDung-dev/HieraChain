# HieraChain Docker and Kubernetes test infrastructure

This directory contains a single-writer deployment, a four-node Compose test
cluster, isolated container tests, an ordering benchmark, and Kubernetes test
manifests. Run the commands below from the repository root.

## File layout

| Path | Purpose |
| --- | --- |
| `docker-compose.yml` | Four nodes, one PostgreSQL service per node, Nginx gateway, Redis, and four IPFS peers |
| `docker-compose.single-writer.yml` | One API writer, provisioned PostgreSQL, and a persistent journal volume |
| `docker-compose.test.yml` | Isolated runtime checks with PostgreSQL 16 |
| `docker-compose.benchmark.yml` | Signed-event ordering benchmark with PostgreSQL 16 |
| `docker-compose.k8s-stress.yml` | Docker entry point for the same in-cluster Kubernetes runner |
| `Dockerfile` | `source`, `test`, `benchmark`, and final `production` stages |
| `entrypoint.sh` | Environment initialization and optional WireGuard setup |
| `hierachain.sh`, `lib/common.sh` | Cluster setup, stress execution, and cleanup wrapper |
| `scripts/` | Identity generation, network delay rules, benchmark entry point, and chaos helpers |
| `tests/` | Deterministic container runtime tests |
| `stress/` | Network, resource, failure, and other stress tests |
| `ipfs/init.sh` | IPFS initialization for the private swarm |
| `k8s/` | Kustomize resources, stress runner, and additional deployment templates |
| `kind-config.yaml` | Separate Kind configuration; the wrapper does not create a Kind cluster |

## Deploying one production ledger

Provision a PostgreSQL database accessible from the container. Select the
production image built from the current revision and prepare a read-only host
directory with `api-keys.json`, `identity.json` and `trusted_block_keys.json`.
Keep the existing identity and volume when replacing a writer.

Set `HRC_WRITER_IMAGE`, `HRC_WRITER_DATABASE_URL`, `HRC_WRITER_CONFIG_DIR` and
`HRC_WRITER_DATA_VOLUME` in the deployment environment. Create the named volume
once for a fresh ledger, or attach the existing or restored volume for recovery.

```bash
docker volume create "$HRC_WRITER_DATA_VOLUME"
docker compose --env-file /dev/null -f docker/docker-compose.single-writer.yml up -d
```

The writer binds to loopback on port `2661` by default. Route the production
gateway to this endpoint and check `/api/ledger/ready` before sending traffic.
Proof submission runs automatically by default in this deployment. Set
`HRC_PROOF_SUBMISSION_INTERVAL` to adjust the default 60-second interval.

Keep only one writer active against the database and journal volume. Back up
and restore them together using the [recovery guide](../docs/en/how-to/disaster-recovery.md).
The four-node environments below keep separate histories per node and are
intended for stress tests.

## Prerequisites

Use Docker Engine, Docker Desktop, or OrbStack with Compose v2. The cluster
requires Linux containers with WireGuard support and the `NET_ADMIN` capability.
Its fixed bridge subnets must not overlap your existing networks:
`172.28.1.0/24`, `172.28.2.0/24`, `172.28.3.0/24`, `172.29.0.0/24`, and
`10.0.0.0/24`.

The wrapper also uses Bash, `uv`, OpenSSL, and `curl`. Prepare the repository
Python environment with `uv sync`. Run the wrapper as a regular user; it rejects
root and `sudo`. The images use Python 3.12.

Docker and Kubernetes setup create separate test API-key fixtures automatically.
To use a custom fixture, generate one at an unused absolute path:

```bash
export HRC_API_KEYS_SOURCE_FILE="$HOME/hierachain-hospital-test-keys.json"
.venv/bin/python docker/scripts/generate_node_identities.py --hospital-api-keys "$HRC_API_KEYS_SOURCE_FILE"
```

The generator keeps existing files and node identities intact. The fixture
contains `stress-platform` and the three distinct partner users
`hospital-b-access`, `hospital-c-access` and `hospital-d-access`. The runner
uses the platform key from the mounted fixture by default. For Docker, export
the custom `HRC_API_KEYS_SOURCE_FILE` before setup and stress. Optionally export
`HRC_API_KEY` with the platform key from that file. For Kubernetes, export the
custom fixture path before setup. The runner reads the deployed Secret.
The stress runner checks the fixture before starting load and verifies that A
accepts each partner credential. The APIs load key files at startup.

## Four-node Docker cluster

### Refresh a running test cluster

To update an existing test cluster while keeping the ledger volumes and node
identities, prepare the Docker fixture and recreate only the four API
containers:

```bash
bash -c '
  source docker/lib/common.sh
  init_env docker
  configure_docker_hospital_api_keys setup
  check_hospital_api_keys
  ensure_keys
  build_image
  $COMPOSE up -d --no-deps --no-build --force-recreate --wait node1 node2 node3 node4
'
bash docker/hierachain.sh stress docker --reuse
```

### Fresh setup

`setup docker` recreates the test cluster. It overwrites node identities and
trusted block key maps, regenerates the IPFS swarm key, builds a wheel and image,
then removes existing Compose containers and volumes before starting services.
Use it for a fresh test environment where existing data can be discarded.

```bash
bash docker/hierachain.sh setup docker
bash docker/hierachain.sh stress docker --reuse
```

Setup creates `docker/nodes/hospital-test-api-keys.json` on the first run and
keeps that fixture on later runs. The wrapper gives this file priority over
the API key settings in `.env` and selects its `stress-platform` key. The
same path is used when running `stress docker --reuse` in a new shell.

The wrapper creates missing `.env` files from `docker/.env.HRC.example`. The
nodes run production PoA with a separate PostgreSQL ledger, signing identity and
API-key authentication for each node. P2P consensus and ZK are disabled. The default
PostgreSQL credentials are test credentials, and the gateway serves HTTP.

Each node has its own PostgreSQL database and IPFS peer. WireGuard connects the
nodes at `10.200.1.1`, `10.200.2.1`, `10.200.3.1`, and `10.200.4.1`.
The US, EU, and Asia labels select `tc` delay rules within the local runtime;
they do not deploy nodes in different geographic regions.

| Endpoint | Access |
| --- | --- |
| Gateway API | `http://localhost:2660/api/` |
| Gateway liveness | `http://localhost:2660/gateway-health` |
| Node liveness through the gateway | `http://localhost:2660/api/ledger/health` |
| Node readiness through the gateway | `http://localhost:2660/api/ledger/ready` |
| PostgreSQL | Loopback ports `5432`, `5433`, `5434`, and `5435` |

The gateway binds to `127.0.0.1:2660`; node APIs listen on container port `2661`.
Setup checks gateway and node liveness, and a failed final gateway check only
prints a message. A successful wrapper exit alone does not establish readiness
or cluster-wide consistency.

### Key persistence

The wrapper obtains the IPFS payload encryption key from the exported
`IPFS_ENCRYPTION_KEY`, then `.env`, then `docker/.env`, and finally
`docker/ipfs/encryption.key`. It creates the last file once if needed and reuses
it. The value must be 64 hexadecimal characters. Compose maps this host variable
to the nodes' `HRC_IPFS_ENCRYPTION_KEY`.

Keep the encryption key available when reusing data. `setup` resets the swarm
key and node identities, but it does not intentionally rotate the persisted
payload encryption key.

### Stress tests

With the test key fixture configured, reuse the cluster:

```bash
bash docker/hierachain.sh stress docker --reuse

# Extend the configurable measurement windows.
bash docker/hierachain.sh stress docker --reuse --duration 60
```

The wrapper runs all of `docker/stress/` with `REAL_REQUESTS=true`. Docker stress
defaults to 15 seconds per network-condition, network-simulation, and
failure-scenario case. Tests with explicit measurement windows keep their own
durations; `--duration` is not a timeout for the whole suite.

The four direct endpoints represent hospitals A through D in node order.
Each hospital writes and anchors its own signed records. A shares an encrypted
excerpt with B and C. B can view and import, C can view, and D has no grant.
The test stores a duplicate on B's data volume, disconnects B from A, then
revokes B's grant and withdraws the publication. After A restarts and B reconnects,
the SDK denies both the stored copy and its duplicate. Late receipts are recorded
while the publication stays withdrawn. Only synthetic records are used.

The Docker runner checks that a client key is configured and performs an
authentication preflight against the targets before live tests run. The runner
mounts `/var/run/docker.sock`, and some scenarios alter running containers or
network conditions. Run the suite against an expendable test cluster.

Without `--reuse`, the Docker stress command generates fresh identities, builds
the image, removes containers and volumes, and starts a new cluster first.
Reports from the wrapper's Compose runner are written to:

```text
logs/report/docker_stress_report.html
logs/report/docker_stress_report.xml
```

### Direct Compose commands and cleanup

Prepare the identities, trusted key maps, and IPFS keys with the wrapper before
starting Compose directly. Export the wrapper's fixture path, or the custom
file used at setup. Supply the same `IPFS_ENCRYPTION_KEY` through your shell or
`.env`:

```bash
export HRC_API_KEYS_SOURCE_FILE="$PWD/docker/nodes/hospital-test-api-keys.json"
docker compose --env-file .env -f docker/docker-compose.yml up -d

# Stop containers while retaining volumes.
docker compose --env-file .env -f docker/docker-compose.yml stop
```

A production image build also requires a current `hierachain-*.whl` under
`docker/dist/`. The wrapper builds it with `uv build --wheel -o docker/dist`
after removing stale build output and older wheels. The `test` and `benchmark`
stages install the source tree and do not require this prebuilt wheel.

To discard the cluster and its Docker volumes:

```bash
bash docker/hierachain.sh down docker
```

This calls Compose `down --remove-orphans -v`, deleting node data, PostgreSQL
data, and IPFS data volumes. Host files under `docker/nodes/`, `docker/ipfs/`,
and `logs/` remain. The parsed `--force` flag does not control this behavior;
volume removal happens without it.

## Isolated container tests

Run the `test` image stage without starting the four-node cluster:

```bash
docker compose -f docker/docker-compose.test.yml \
  --profile docker-test run --build --rm docker-tests
```

The profile starts an isolated PostgreSQL 16 service and checks three things:
explicit test configuration and runtime directories, journal replay after abrupt
process exit, and PostgreSQL adapter connectivity to an empty ledger. Journal
fsync remains enabled. Authentication, P2P, IPFS, and rate limiting are disabled
for this profile.

The application limit defaults to 1 CPU and 1 GiB of memory. Override
`DOCKER_TEST_CPUS` and `DOCKER_TEST_MEMORY` when needed. Cleanup removes its
services and anonymous volumes:

```bash
docker compose -f docker/docker-compose.test.yml --profile docker-test down -v
```

## Ordering throughput benchmark

The benchmark requires a signing identity and matching trusted block key map.
The current Compose file does not mount them, and the benchmark script does not
create them. Running the unmodified file with `up` therefore fails during
`OrderingService` initialization.

Prepare a separate identity directory containing `identity.json` and
`trusted_block_keys.json`, following
[Quickstart](../docs/en/getting-started/quickstart.md). An existing generated
`docker/nodes/node1/` directory also contains these files. Do not regenerate
identities belonging to a running cluster just to run the benchmark.

Mount that directory to run the default workload of 5,000 signed events with a
batch size of 100:

```bash
export BENCHMARK_IDENTITY_DIR="/absolute/path/to/benchmark-identity"
docker compose -f docker/docker-compose.benchmark.yml run --build --rm \
  --volume "$BENCHMARK_IDENTITY_DIR:/app/config/identity:ro" \
  --env HRC_VALIDATOR_IDENTITY=/app/config/identity/identity.json \
  --env HRC_BLOCK_TRUSTED_KEYS_FILE=/app/config/identity/trusted_block_keys.json \
  throughput
```

Override the workload with:

```bash
BENCHMARK_EVENTS=20000 BENCHMARK_BATCH_SIZE=500 \
docker compose -f docker/docker-compose.benchmark.yml run --build --rm \
  --volume "$BENCHMARK_IDENTITY_DIR:/app/config/identity:ro" \
  --env HRC_VALIDATOR_IDENTITY=/app/config/identity/identity.json \
  --env HRC_BLOCK_TRUSTED_KEYS_FILE=/app/config/identity/trusted_block_keys.json \
  throughput
```

This measures one local `OrderingService` backed by PostgreSQL 16 and an
append-only journal with fsync enabled. It reports submitted, committed,
rejected, and unfinished event counts, committed events per second, and observed
submit-to-commit p95/p99 latency. Latency includes submission and draining delay.
The benchmark raises an error if rejected or unfinished events remain. It does
not measure four-node network consensus throughput.

The application limit defaults to 1 CPU and 1 GiB; override `BENCHMARK_CPUS` and
`BENCHMARK_MEMORY` to change it. The JSON result is printed to the container log
and written to `/app/logs/benchmark_debug.log`. `/app/data` and `/app/log` use
anonymous volumes, so retain any results you need before removing them:

```bash
docker compose -f docker/docker-compose.benchmark.yml down -v
```

## Kubernetes stress testing

The wrapper's `k8s` mode uses the current `kubectl` context and a local
`hierachain:latest` image. Start OrbStack Kubernetes first:

```bash
orbctl start k8s
bash docker/hierachain.sh setup k8s
bash docker/hierachain.sh stress k8s --reuse --duration 15
```

Setup creates and validates `docker/nodes/hospital-k8s-test-api-keys.json`,
then loads it into the cluster as `hierachain-api-keys`. Later setup runs reuse
the fixture. If an existing cluster has only an operator key, run `setup k8s`
again to update the Secret and restart the API pods. `stress k8s --reuse`
uses the credentials already deployed to the cluster.

Setup and stress without `--reuse` build the image and apply the Kustomize resources:
four node pods with SQLite data PVCs, four private IPFS pods, Redis, and an
Nginx gateway. Deployment preserves the namespace, PVCs and existing identity,
encryption and swarm secrets. New K8s identities are generated separately from
Docker Compose identities. The identity init container installs the signing
identity and trusted block keys. The wrapper keeps the signing identities on redeploy.

The wrapper waits for workload rollouts and all eight node/IPFS pods to be
ready. It then runs pytest synchronously through `kubectl exec` in the
`stress-tester` pod, using all four node DNS names. Pytest also checks all four
node APIs and the configured IPFS API before collecting live tests. The production image includes `kubectl` for
chaos tests. The runner's service account can only get/delete the four node
pods and execute commands in them; the test node pods have `NET_ADMIN` for
network fault injection.

The wrapper copies HTML and JUnit reports into `logs/report/`, removes the
runner pod and returns failure if pytest or report retrieval fails. It never
falls back to Docker Compose after a K8s failure. `TEST_DURATION` controls load
test duration, not a timeout for the entire suite. Docker-only recovery and
resource-monitoring checks may skip on K8s; inspect the report's skip reasons.

The ConfigMap selects `HRC_ENV=production` and enables authentication. The gateway
NodePort is `32660` and the node API NodePort is `32661`. These test manifests
are for isolated test environments. Other clusters need the image loaded into
their runtime or published to a registry before deployment. The standalone
`docker-compose.k8s-stress.yml` uses the same in-cluster runner and accepts
`KUBECONFIG_SOURCE` to select the kubeconfig it mounts.

`setup k8s` also preserves data by default. `setup k8s --force`,
`stress k8s --force` without `--reuse`, and `down k8s` delete the entire
`hierachain` namespace, including PVCs; backing-volume retention depends on the
cluster's reclaim policy. Only resources listed in `k8s/kustomization.yaml` are
applied during deployment; additional templates are not deployed automatically.
