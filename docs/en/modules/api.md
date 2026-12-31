---
title: "API Module"
description: "Multi-protocol API system: REST ledger/business/admin and WebSocket. Multi-layer security integration and IPFS data management."
icon: material/api
---

# API Module (`hierachain/api/*`)

## Overview

The API module handles communication between external clients and the HieraChain core. It is built on FastAPI and supports REST and WebSocket. Performance is the main design goal, so the same service can serve both protocols without separate deployments.

### Core components

Importing API client helpers, such as `hierachain.api.storage.ipfs_client`, does not create the server application. The `app` and `create_app` exports load the server when requested; production authentication requirements remain enforced. API lifespan shutdown closes its hierarchy manager and resets the lazy manager/tracer providers, including after a failed startup.

* FastAPI server (`server.py`) is the entry point. It sets up middleware, authentication, and routers.
* The REST API has three groups (ledger, business, admin) for core operations, business features, and system administration. Nodes also call each other through `/internal/pof/*` and `/internal/mainchain/anchors`.
* The WebSocket gateway checks read access when delivering subscriptions. Sub-Chains use `broadcast_event()`, and channels use `broadcast_channel_event()`. Block commits are not announced.
* IPFS integration handles off-chain data with AES-256-GCM encryption. Large payloads stay off chain and only the CID is stored on chain.

## Architecture and security

The API uses layered middleware. Each request passes through the same checks before it reaches a handler.

### HTTP security

* HTTP middleware adds CSP, X-Frame-Options set to DENY and X-Content-Type-Options set to nosniff. It does not add HSTS; configure that header at the HTTPS reverse proxy.
* Payload middleware limits POST/PUT/PATCH bodies to 1 MiB. It checks a supplied Content-Length and reads the stream when that header is absent.
* CORS controls which origins can call the API. Production requires an explicit allow list.

### Rate limiting

Rate limiting counts requests per client IP address and supports two backends (`HRC_RATE_LIMIT_BACKEND`):

* In-memory for single-node deployments.
* Redis for clusters where counters must stay in sync.

Rate limiting is on by default only in production; set `HRC_RATE_LIMIT=true` elsewhere. The default limit is 100 requests per minute, configured with `HRC_RATE_LIMIT_RPM`.

### Authentication

`APIKeyVerifier` checks the `X-API-Key` header for HTTP and WebSocket access. Production requires `HRC_AUTH_ENABLED=true` and a provisioned `HRC_API_KEYS_FILE`; dev/test can disable authentication. Connecting to the WebSocket and subscribing requires `chains` and `events` (or `all`). Production WebSocket requests fail closed if the app has no enabled verifier or the verifier returns no auth context.

## REST API reference

### ledger: core ledger

These endpoints interact directly with ledger state:

* `GET /api/ledger/health` checks that the process answers; `GET /api/ledger/ready` also checks the database, disk, journals, ordering and recovery.
* `GET /api/ledger/chains` lists Main Chains and Sub-Chains.
* `POST /api/ledger/chains/{chain_name}/create` provisions a new sub-chain and requires an authenticated user with `chains:manage`.
* `GET /api/ledger/chains/{chain_name}/stats` retrieves block, event, and proof counts.
* `POST /api/ledger/chains/{chain_name}/events` submits an event. To keep a large payload off chain, first send it to `POST /api/ledger/chains/{chain_name}/payloads`, which encrypts it, stores it on IPFS and returns the CID fields for the event. Optional `event_id` and `timestamp` let a retry reuse the ordering idempotency key instead of appending a duplicate. A supplied `details_cid` requires a nonempty, 24-character hexadecimal `details_nonce`; omission or null returns HTTP 422. When a signature is supplied, the API verifies it over the canonical request payload, retains `signature_content`, and preserves the signing identity as `sender`; `submitted_by` is the authenticated API-key user. Production rejects unsigned events with HTTP 422. Legacy signatures cover `details.payload` when it is a string; the submission acknowledgement precedes certification.
* `GET /api/ledger/chains/{chain_name}/events/status?event_id={event_id}` returns `chain_name`, `event_id`, and `status`. It requires the `chains` API scope and read permission on the Sub-Chain. `pending`, `processing`, and `certified` are intermediate states. `ordered` means a block containing the event is durably stored, and `rejected` means ordering rejected the event. The endpoint returns HTTP 404 for an unknown event when ordering is available, or HTTP 503 when an unresolved status cannot be determined during recovery or maintenance.
* `GET /api/ledger/channels/{channel_id}/events/status?event_id={event_id}` returns `channel_id`, `event_id`, and `status`. It requires the `chains` API scope and Channel read permission. `pending` identifies an event awaiting its signed block and `ordered` identifies an event in a stored block. Channel submission returns an ID even when the request omits one.
* `POST /api/ledger/chains/{chain_name}/submit-proof` returns the durable `proof_id`, `proof_hash`, `main_chain_block_index`, and `sub_chain_block_index` where available.
  It returns HTTP 202 when a PoF MainChain has queued the proof until this node's turn, and HTTP 409 when a conflicting MainChain anchor prevents confirmation of the requested Sub-Chain tip.
  Once the MainChain proof is durable, a delayed acknowledgement on the Sub-Chain can be retried independently of the HTTP receipt.
* `GET /api/ledger/chains/{chain_name}/blocks` lists blocks with pagination and optional CID decoding.
* `GET /api/ledger/chains/{chain_name}/blocks/{index_or_hash}` fetches a single block by index or hash.
* `GET /api/ledger/entities/{id}/trace` traces an entity across the chain hierarchy.

See the [ledger write and recovery contract](../workflows/ledger-write-contract.md) for scoped identity, HTTP 409 on conflicting retries, and durable acknowledgement.

### business: enterprise features

These endpoints support business workflows:

* Channels create private communication paths between organizations (`POST /api/business/channels`). Private collections are managed per channel (`POST /api/business/channels/{channel_id}/private-collections`), require `channels:manage`, and are delegated to `Channel.create_private_collection(...)`.
* Organizations and members register through the hierarchical organization service (`POST /api/business/organizations`, `POST /api/business/organizations/{org_id}/members`).

### admin: system and admin

These endpoints are for node and system operations:

* `POST /api/admin/verify-identity` lets a node sign a 1–256 character hex challenge to prove its identity. It requires the `chains` and `admin` permissions; attempts are limited to 10 per minute per client IP, per API process unless a shared state store is configured.
* `GET /api/admin/status` requires the `admin` permission and returns the status, version, number of active Sub-Chains and uptime.
* `GET /api/admin/reconciliation` requires the `admin` permission and returns the latest check of stored ledger data.
* `POST /api/admin/maintenance/run` requires `chains:manage`, submits the pending proofs of every Sub-Chain and finalizes the MainChain block.
* `POST /api/admin/chains/{chain_name}/secure-events` checks the canonical signature synchronously, then journals and queues the event. HTTP 200 returns `status="queued"`, an ordering event ID in `event_hash`, and the acknowledgement time in `timestamp`; clients expecting `committed` must update. This response does not establish block commitment. Ordering and journal replay reverify the original `signature_content` and its binding to the ordered fields. Queue backpressure returns HTTP 503 with `event_id` and `journaled` in `detail`.
  If the orderer confirms it stopped before journaling, the API releases the nonce reservation so the client can retry the same signed request. A durable or uncertain write retains the reservation and a repeated nonce returns HTTP 409 while it is active.
  If the nonce reservation is absent or expired, the ledger still matches the same signed request to its original event ID in that Sub-Chain. Reusing the same sender and nonce with different signed content returns HTTP 409. Retained journals let the orderer recover pre-upgrade secure-event IDs.

## WebSocket (real-time streaming)

Connect to `/ws`. To select a chain when connecting, pass `chain_name`, for example `/ws?chain_name=supply_chain`.

When authentication is enabled, send the `X-API-Key` header in the WebSocket handshake. The connection and each subscription require both `chains` and `events` permissions. Sub-Chain deliveries use chain read grants. Channel deliveries check the authenticated user's current membership and role against the channel read policy.

### Main message types

* Client to server
    * `subscribe` subscribes to a chain or event type.
    * `ping` keeps the connection alive.
* Server to client
    * `connected` opens the stream and carries the connection ID.
    * `event` pushes event details to subscribers.
    * `subscribed` confirms the subscription.

## Observability

* `X-Request-ID` adds a UUID to each request for log tracing.
* `/metrics` is always registered and requires the `admin` permission. It exposes the default `prometheus_client` registry plus ledger business gauges (ordering active/pending/block counts, journal bytes and poisoned state per chain, disk free bytes, WebSocket connections, auth-failure and rate-rejection totals), updated at scrape time. Without `prometheus-client` the endpoint serves the same series as plain-text exposition.

## Quick usage guide (curl)

### Write an event to a chain

```bash
curl -X POST http://localhost:2661/api/ledger/chains/my_chain/events \
  -H "Content-Type: application/json" \
  -H "X-API-Key: your_secret_key" \
  -d '{
    "entity_id": "ITEM-123",
    "event_type": "quality_check",
    "details": {"status": "passed", "inspector": "AI-Agent"}
  }'
```

### Trace an entity

```bash
curl "http://localhost:2661/api/ledger/entities/ITEM-123/trace?resolve_cid=true" \
  -H "X-API-Key: your_secret_key"
```

## Related

* [Hierarchical Structure](./hierarchical.md)
* [Storage & IPFS Integration](./storage.md)
* [Security & Identity](../security/encryption-keys.md)


### JSON encoding

Explicit JSON responses and HTTP exception handlers use FastAPI/Starlette `JSONResponse`. Default responses and response models retain FastAPI/Pydantic validation, serialization and OpenAPI schemas. Request-validation errors retain status `422` and the `detail` list. WebSocket messages use standard-library JSON encoded as UTF-8 text frames.
