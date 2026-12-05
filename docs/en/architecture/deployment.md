---
title: Deployment Architecture
description: HieraChain deployment models, ZMQ network configuration, Kubernetes resources and current operational limitations.
icon: material/server-network
---

# Deployment Architecture

## Runtime boundaries

An API process initializes a `HierarchyManager` with MainChain and registered Sub-Chains. Production uses PoA with a single writer per chain. Configure issuer-controlled sharing with `HRC_FEDERATION_CHANNEL`. [PoF setup](../consensus/pof.md) · [Consensus scope](../workflows/consensus_mechanisms.md)

For one production ledger, `docker/docker-compose.single-writer.yml` runs one API writer with PostgreSQL and a persistent journal volume. Route ledger traffic to that writer. The four-node Compose and Kubernetes stress environments use independent ledgers per node.

## Network and configuration

| Setting | Runtime default | Purpose |
|---------|-----------------|---------|
| `HRC_API_PORT` | `2661` | REST and WebSocket API |
| `HRC_P2P_PORT` | `5555` | ZeroMQ transport; container manifests override it |
| `HRC_PEERS` | Empty | Comma-separated seed peers; `peer-id@host:port` identifies a peer |
| `HRC_P2P_ENABLED` | `true` in dev/test, `false` in production | Starts the development API's network layer |

Use `python -m hierachain` or `hrc node start`. Provision distinct identities, trusted block keys, production API keys and SQL credentials before startup. A health response is liveness; readiness uses `/api/ledger/ready`. Keep the database and each node's `data/` journals persistent. Shared SQL registry storage does not remove the ordering journal's writer ownership requirements.

Terminate HTTPS and configure public access limits at the gateway. Keep the development P2P listener on a trusted network and set `HRC_P2P_ENABLED=false` for production. Optional IPFS requires its daemon and a 32-byte encryption key. See [Secure deployment](../how-to/secure-deployment.md) and [Configuration](../reference/config.md).

## Kubernetes assets

`docker/k8s/` contains Deployment/StatefulSet, service, storage and configuration examples. The base kustomization uses the `hierachain` namespace; `templates/` contains separate Sub-Chain templates. `HierarchyManager` does not create namespaces or pods when a Python Sub-Chain is created. Namespace boundaries alone do not isolate CPU, memory or network traffic; requests/limits and network policy must be configured at deployment.

Resources depend on the manifest: `node-deployment.yaml` uses 1 CPU/1 GiB requests and limits, while `node-statefulset.yaml` requests 500m CPU/1 GiB and limits 2 CPU/2 GiB. These are manifest values, not runtime requirements or tested capacity guarantees.

Review the chosen manifest before deployment. For example, `node-deployment.yaml` currently invokes `hrc start`, while the CLI provides `hrc node start`; it also contains an IPFS encryption-key placeholder. The StatefulSet has separate identity secret mounts. These files are deployment examples, not a complete provisioned production environment. This documentation update does not modify or validate the cluster manifests.

## Related

* [Recovery](../how-to/disaster-recovery.md)
* [Testing and isolated deployment workloads](../dev/testing.md)
