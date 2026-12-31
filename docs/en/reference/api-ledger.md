---
title: API Ledger
description: "HieraChain REST API Ledger documentation: endpoints, schema, request/response examples, and error cases."
icon: material/numeric-1-circle
---

# API Ledger

## Purpose

Describes the REST endpoints in API Ledger used to interact with HieraChain: chain management, event recording, proof submission, entity tracing, statistics, and block retrieval.

The unsigned `curl` event examples are for development. Both event submission routes require a signed payload in production. See [Signing event requests](#signing-event-requests).

## Submitting an event with IPFS details

To keep a large JSON payload out of the ledger:

1. Send the content to `POST /api/ledger/chains/{chain_name}/payloads` as `{"details": {...}, "metadata": {...}}`. The API encrypts it, stores it on IPFS and returns `details_cid`, `details_nonce` and `details_metadata` with HTTP 201.
2. Submit the reference as `details_cid`, `details_nonce` and, if used, `details_metadata`. Use `details` only for inline storage. A request with both `details` and `details_cid` returns HTTP 422.

```bash
curl -X POST "http://localhost:2661/api/ledger/chains/supply_chain/events" \
     -H "Content-Type: application/json" \
     -H "X-API-Key: your_api_key" \
     -d '{
       "entity_id": "CONTRACT-2024-001",
       "event_type": "contract_signed",
       "details_cid": "QmXoypizjW3WknFiJnKLwHCnL72vedxjQkDDP1mXWo6uco",
       "details_nonce": "a1b2c3d4e5f6789012345678"
     }'
```

The ledger commits to the CID and event metadata. Retrieval depends on the configured IPFS node, and decryption requires the original key, nonce and AAD. See [IPFS storage](../workflows/ipfs-storage.md).

## Endpoint Overview

```mermaid
sequenceDiagram
    participant Client
    participant API as API Ledger
    participant Sub as Sub-Chain
    participant Main as Main Chain

    Client->>API: POST /api/ledger/chains/{chain_name}/create
    API->>Sub: Initialize Sub-Chain
    API-->>Client: 201 Created

    Client->>API: POST /api/ledger/chains/{chain_name}/events
    API->>Sub: Add event to ordering service
    Sub->>Sub: Journal and enqueue event
    API-->>Client: 200 OK (Event ID accepted for ordering)
    Note over Sub: Background batching, block finalization, and persistence happen later

    Client->>API: POST /api/ledger/chains/{chain_name}/submit-proof
    API->>Sub: Get Proof
    Sub->>Main: Submit Proof (Data Anchoring)
    Main-->>Sub: Confirm
    API-->>Client: 200 OK (Proof ID)
```

* GET `/api/ledger/health`: Liveness.
* GET `/api/ledger/ready`: Readiness of the database, disk, journals, ordering and recovery; HTTP 503 while any check fails.
* GET `/api/ledger/chains`: List Main Chain and the Sub-Chains the requester may read.
* POST `/api/ledger/chains/{chain_name}/create`: Create a Sub-Chain with optional query parameter `chain_type` (default `generic`). With authentication enabled, the key requires `chains` and `chains:manage`. Returns `201` on creation or `200` if the chain already exists.
* POST `/api/ledger/chains/{chain_name}/events`: Add an event to a Sub-Chain. Requires `events` access; the authenticated API-key `user_id` becomes `submitted_by`, and a supplied `sender`/`signature` pair is verified against the canonical request payload. Production rejects unsigned events with HTTP 422.
* POST `/api/ledger/chains/{chain_name}/payloads`: Encrypt a JSON payload and store it on IPFS for a later event. Requires `events` access and write access on the Sub-Chain. Returns HTTP 503 when IPFS is disabled or unavailable.
* GET `/api/ledger/chains/{chain_name}/events/status?event_id={event_id}`. Read the ordering status of a Sub-Chain event. Requires the `chains` API scope and read access on the Sub-Chain.
* POST `/api/ledger/channels/{channel_id}/organizations/{org_id}/events`: Add an event to a channel using the authenticated API-key user and the organization's registered write role.
* GET `/api/ledger/channels/{channel_id}/events/status?event_id={event_id}`. Read the status of a channel event. Requires the `chains` API scope and channel read access.
* POST `/api/ledger/chains/{chain_name}/submit-proof`: Submit proof from Sub-Chain to Main Chain. When the MainChain uses PoF and it is another node's turn, returns HTTP 202 without `main_chain_block_index`; the queued proof is finalized later.
* GET `/api/ledger/chains/{chain_name}/stats`: Get chain statistics.
* GET `/api/ledger/chains/{chain_name}/blocks?limit=10&offset=0&resolve_cid=false`: Get block list (paginated). If `resolve_cid=true`, automatically load detailed data from IPFS.
* GET `/api/ledger/chains/{chain_name}/blocks/{index_or_hash}`: Get details of a specific block.
* GET `/api/ledger/entities/{entity_id}/trace[?chain_name=...&resolve_cid=false]`: Trace events from readable Sub-Chains. Each event includes its source `chain`, and `chains` lists the Sub-Chains with matching events. If `resolve_cid=true`, decrypt event details from IPFS.
* POST `/api/ledger/chains/{chain_name}/entities`: Register an entity on a Sub-Chain (`202`).
* GET `/api/ledger/chains/{chain_name}/entities/{entity_id}`: Read the current state of an entity.
* POST `/api/ledger/chains/{chain_name}/entities/{entity_id}/actions`: Submit a rule-checked operation (`202`).
* POST `/api/ledger/cross-chain-operations`: Record one operation on two Sub-Chains through 2PC (`202`).
* GET `/api/ledger/cross-chain-operations/{operation_id}`: Read the state of a cross-chain operation.
* GET `/api/ledger/chains/{chain_name}/organizations`: List the organizations assigned to a Sub-Chain. This route and the next two need an authenticated key with `chains` and `chains:manage`.
* PUT `/api/ledger/chains/{chain_name}/organizations/{org_id}`: Assign an organization with `{"permissions": ["read", "write", "proofs"]}` (one or more). The first assignment limits the Sub-Chain to assigned organizations.
* DELETE `/api/ledger/chains/{chain_name}/organizations/{org_id}`: Remove an assignment.

## Channel Event Submission

Submit an event to a channel and organization already provisioned in the active `HierarchyManager`. The API key must have `events` permission. The server uses the verified API-key `user_id` as the submitter and checks that user's registered organization role against the channel write policy; caller-provided `sender` does not determine membership or role.

```bash
curl -X POST "http://localhost:2661/api/ledger/channels/supply_chain/organizations/acme/events" \
     -H "Content-Type: application/json" \
     -H "X-API-Key: your_api_key" \
     -d '{
       "entity_id": "PRODUCT-2024-001",
       "event_type": "production_start",
       "details": {"batch": "BATCH-001"}
     }'
```

Unknown channels return `404`; an absent authenticated user or a user outside the organization's allowed write role returns `403`. API-key authentication must be enabled and the key must have `events` permission. The active `HierarchyManager` must restore the channel and member registry from configured persistent storage, or have them provisioned in memory before the request. Managed channels on SQLite, PostgreSQL or `RedisLedgerAdapter` persist pending events and signed blocks in a separate append-only stream. The ACK confirms acceptance. Finalization occurs when the batch size or timeout is reached, or when explicitly requested. Event writes do not rewrite the full registry. The memory backend is process-local.

Supply an `event_id` to retry a channel submission safely. The same authenticated user and organization can resend the same channel event and receive the original ID. A new ledger entry triggers a WebSocket notification. The channel assigns the stored receipt timestamp. Reusing an ID with different stored content returns `409`.

## Event status and proof receipts {#event-status-and-proof-receipts}

Sub-Chain status responses contain `chain_name`, `event_id`, and `status`. `pending`, `processing`, and `certified` describe progress before durable block storage. `ordered` confirms that the event is in a persisted block. The endpoint reports `rejected` when the rejection has been recorded durably.

Channel status responses contain `channel_id`, `event_id`, and `status`. `pending` means the channel accepted the event and is waiting for finalization. `ordered` means the event appears in a finalized block. With durable channel storage, that block has been signed and persisted.

Both status endpoints return HTTP 404 for an unknown event. If recovery or storage prevents the lookup from resolving its status, the API can return HTTP 503.

A successful proof submission returns the anchored Sub-Chain block hash (`proof_hash`), the Main Chain block that records it (`main_chain_block_index`), and the anchored Sub-Chain block index (`sub_chain_block_index`). A conflicting anchor returns HTTP 409.

## Main Schemas (from `hierachain/api/ledger/schemas.py`)

* `EventRequest`

    * `entity_id: str`
    * `event_type: str`
    * `event_id: str | None` (Client idempotency key; resend unchanged content to reuse it)
    * `timestamp: float | None` (Client event time; resend the original value with a retried `event_id`)
    * `details: dict[str, object] | None` (On-chain data)
    * `details_cid: str | None` (Off-chain CID reference)
    * `details_nonce: str | None` (24 hex characters, required with `details_cid`)
    * `details_metadata: dict[str, object] | None`
    * `sender: str | None`
    * `signature: str | None`

* `EventResponse`

    * `success: bool`
    * `message: str`
    * `event_id: str | None`

* `ChainInfoResponse`

    * `name: str`
    * `type: str` ("main" | "sub")
    * `block_count: int`
    * `latest_block_hash: str | None`

* `ProofSubmissionResponse`

    * `success: bool`
    * `message: str`
    * `proof_id: str | None`
    * `proof_hash: str | None`
    * `main_chain_block_index: int | None`
    * `sub_chain_block_index: int | None`

* `EntityTraceResponse`

    * `entity_id: str`
    * `chains: list[str]`
    * `events: list[dict[str, object]]`

* `ChainStatsResponse`

    * `chain_name: str`
    * `total_blocks: int`
    * `total_events: int`
    * `proof_count: int | None`
    * `registered_sub_chains: int | None`

## Entity operations {#entity-operations}

These endpoints check the entity's state and the domain rules before they queue an event. Writes need the `events` scope and write access to the Sub-Chain; reads need `chains` and read access. A Sub-Chain stored by an old version without entity support returns `409`.

| `action` | Fields |
| --- | --- |
| `start_operation` | `operation_type` |
| `complete_operation` | `operation_type`; the operation must be running |
| `allocate_resource` | `resource_type`, `resource_id`, `allocation_type` (`assigned`, `reserved`, `released`, `transferred`), `target_entity_id` |
| `quality_check` | `check_type`, `check_result` (`passed`, `failed`, `pending`) |
| `update_status` | `status`, `reason` |
| `approve` | `approval_type`, `approval_status` (`approved`, `rejected`, `pending`) |

Every action also accepts `details`. The inspector or approver is the authenticated user. A `202` means the event is in the ordering journal; the entity state changes once its block is committed.

## Cross-chain operations {#cross-chain-operations}

The entity must be registered on both chains, and the caller needs write access to both. Choose an `operation_id` (UUID) yourself so that a repeated request returns the first operation instead of starting another; the same ID with different content returns `409`. `state` is `committed`, `rolled_back`, `failed`, or `in_doubt` while both chains confirm their blocks. Poll the GET endpoint until it leaves `in_doubt`. See [Cross-Chain 2PC](../workflows/cross-chain-2pc.md).

```bash
curl -s -X POST http://localhost:2661/api/ledger/chains/production/entities \
  -H 'X-API-Key: '"$HRC_API_KEY" -H 'Content-Type: application/json' \
  -d '{"entity_id": "PROD-001", "data": {"product": "sample"}}'

curl -s -X POST http://localhost:2661/api/ledger/chains/production/entities/PROD-001/actions \
  -H 'X-API-Key: '"$HRC_API_KEY" -H 'Content-Type: application/json' \
  -d '{"action": "start_operation", "operation_type": "assembly", "details": {"line": "A1"}}'

curl -s -X POST http://localhost:2661/api/ledger/cross-chain-operations \
  -H 'X-API-Key: '"$HRC_API_KEY" -H 'Content-Type: application/json' \
  -d '{"operation_id": "5f1c2a34-6b7d-4e8f-9a0b-1c2d3e4f5a6b", "source_chain": "production", "destination_chain": "storage", "entity_id": "PROD-001", "operation_type": "transfer", "details": {"quantity": 5}}'
```

In production these writes must be signed by a key in `HRC_BLOCK_TRUSTED_KEYS_FILE`. Sign the canonical bytes of the submitted fields, including `sender` and excluding `signature`, plus the path identifiers: `chain_name` for registration, `chain_name` and `entity_id` for actions, nothing extra for cross-chain operations. Send the path identifiers only in the URL. The ledger keeps the signed content with the event.

## Signing event requests {#signing-event-requests}

Pass an application-owned Ed25519 `KeyPair` to build the request. Sign the validated request body, including `sender` and excluding `signature`. Submit the result with an API key that has the applicable write access.

```python
from time import time
from uuid import uuid4

from hierachain.api.ledger.schemas import EventRequest
from hierachain.core.cryptographic import KeyPair
from hierachain.security.verify.signature_verifier import SignatureVerifier


def build_signed_event(signing_key: KeyPair) -> dict[str, object]:
    request = EventRequest(
        entity_id="PRODUCT-2024-001",
        event_type="quality_check",
        event_id=str(uuid4()),
        timestamp=time(),
        details={"result": "passed"},
        sender=signing_key.public_key,
    ).model_dump(exclude_none=True)
    request["signature"] = signing_key.sign(SignatureVerifier.get_canonical_bytes(request))
    return request
```

Send the returned dictionary as JSON to the event endpoint. Keep the original signed dictionary for retries with the same `event_id` and `timestamp`.

## Usage Examples

Assuming the server is running at `http://localhost:2661`:

### 1. Health check

```bash
curl -s http://localhost:2661/api/ledger/health
```

### 2. Create Sub-Chain

```bash
curl -X POST http://localhost:2661/api/ledger/chains/supply_chain/create
```

Response (201):

```json
{
  "success": true,
  "message": "Sub-chain 'supply_chain' created successfully",
  "chain_name": "supply_chain"
}
```

### 3. Add event to Sub-Chain

```bash
curl -X POST http://localhost:2661/api/ledger/chains/supply_chain/events \
  -H "Content-Type: application/json" \
  -d '{
        "entity_id": "PROD-001",
        "event_type": "production_complete",
        "details": {"quantity": 100}
      }'
```

Response:

The event ID below is illustrative; generated IDs are 32-character lowercase hexadecimal strings.

```json
{
  "success": true,
  "message": "Event queued for chain 'supply_chain'",
  "event_id": "a1b2c3d4e5f67890a1b2c3d4e5f67890"
}
```

The response acknowledges that the event was journaled and queued for ordering; block creation and persistence happen asynchronously.

Choose inline `details` or an off-chain `details_cid` with `details_nonce`. A request containing both `details` and `details_cid` returns HTTP 422, including when `details` is an empty object. Sign only the fields in the chosen form.

### 4. Submit proof to Main Chain

```bash
curl -X POST http://localhost:2661/api/ledger/chains/supply_chain/submit-proof
```

Response:

This example anchors Sub-Chain block `1` in Main Chain block `5`. The Main Chain assigns proof IDs using its proof sequence.

```json
{
  "success": true,
  "message": "Proof submitted from 'supply_chain' to main chain",
  "proof_id": "PROOF-2",
  "proof_hash": "4f4bb59f98bfce90b00534973d9186742cafc746a39e12ef15ed52dff03d67d6",
  "main_chain_block_index": 5,
  "sub_chain_block_index": 1
}
```

### 5. Get block details

**Endpoint**: `GET /api/ledger/chains/{chain_name}/blocks/{index_or_hash}`

Get detailed data of a specific block by Index (number) or Hash (string).

**Query Parameters**:

* `resolve_cid` (boolean): If `True`, the server will decrypt `details_cid` from IPFS and return the original data in `details` field.

**Example**:
```bash
curl -X GET "http://localhost:2661/api/ledger/chains/supply_chain/blocks/10?resolve_cid=true" \
     -H "X-API-Key: your_api_key"
```

### 6. Trace entity across all chains

```bash
curl -s "http://localhost:2661/api/ledger/entities/PROD-001/trace"
```

Or limited to a single chain:

```bash
curl -s "http://localhost:2661/api/ledger/entities/PROD-001/trace?chain_name=supply_chain"
```

### 7. Get chain statistics

```bash
curl -s http://localhost:2661/api/ledger/chains/supply_chain/stats
```

### 8. Get paginated blocks

```bash
curl -s "http://localhost:2661/api/ledger/chains/supply_chain/blocks?limit=5&offset=0"
```

## Status Codes & Common Errors

* 200 OK: Success for most GET/POST cases.
* 201 Created: Sub-Chain created successfully.
* 202 Accepted: An entity or cross-chain operation was accepted; its blocks are committed later.
* 400 Bad Request: Invalid `chain_name` when creating (only allows `[a-zA-Z0-9_\-]`).
* 403 Forbidden. The caller lacks the required resource or organization permission.
* 404 Not Found. The requested chain, channel, or event is missing.
* 409 Conflict. An event ID was reused with different content, or the durable proof anchor conflicts with the requested Sub-Chain tip. Also returned when an entity operation does not fit the entity's state or the domain rules.
* 422 Unprocessable Entity. An event failed request validation or signature verification.
* 503 Service Unavailable. Ordering or channel persistence could not accept the request.
* 500 Internal Server Error: Internal processing error (e.g., error when listing chains, adding events, submitting proofs, statistics, or retrieving blocks).

## Implementation Notes (abbreviated from `hierachain/api/ledger/events.py`)

* Lazy DI: uses lightweight singletons `get_hierarchy_manager()` and `get_entity_tracer()` for request lifecycle.
* `POST /api/ledger/chains/{chain_name}/events`: uses the supplied `timestamp` and otherwise sets `time.time()`; passes a supplied `event_id` through as the ordering idempotency key; unsigned inline events without `details` use `{}`. Signed requests retain the original fields for later verification.
* `POST /api/ledger/chains/{chain_name}/submit-proof`: delegates to `HierarchyManager.submit_proof_to_main_chain()`; success means the signed MainChain proof block was finalized and verified after readback from SQLite, PostgreSQL or `RedisLedgerAdapter`. Missing or unsupported storage returns an error.
* `GET /api/ledger/chains/{chain_name}/blocks`: uses `Block.to_event_list()` to return independent event payloads. Optional CID resolution runs on the response payload.

## Related

* Overall architecture: [Overview](../architecture/overview.md)
* Hierarchical module: [Hierarchical](../modules/hierarchical.md)
* Core module: [Core](../modules/core.md)

Block listing accepts `limit` from 1 to 100 (default 10) and `offset >= 0`; invalid values return HTTP 422. This bounds the number of blocks, not the total bytes of their events. A concurrent sub-chain registration conflict returns HTTP 409.
