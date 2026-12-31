---
title: "API Business"
description: "API business endpoint summary and curl examples — aligned with hierachain/api/business/*."
icon: material/numeric-2-circle
---

# API Business

API Business exposes channels, private collections, organization management and issuer-controlled federation sharing.

## Source Code Components

* Router/Endpoints: `hierachain/api/business/router.py`
* Schemas: `hierachain/api/business/schemas.py`
* Server integration: `hierachain/api/server.py` (registers Business router)

## Main Endpoints

```mermaid
sequenceDiagram
    participant User
    participant API as API business
    participant Channel as Channel

    User->>API: POST /channels
    API->>Channel: Create channel
    API-->>User: Channel ID

    User->>API: POST /channels/{id}/private-collections
    API->>Channel: create_private_collection(...)
    API-->>User: OK

    User->>API: POST /organizations
    API-->>User: Organization ID
```

* `GET  /api/business/health`: service health check.
* `POST /api/business/channels`: create a channel. Requires `chains` and `channels:manage` API key permissions.
* `GET  /api/business/channels/{channel_id}`: get channel info.
* `POST /api/business/channels/{channel_id}/private-collections`: create a private collection in the channel. Requires `channels:manage`; the request is delegated to `Channel.create_private_collection(...)` and collection members must belong to the channel.
* `POST /api/business/organizations`: register an organization. Requires `chains` and `organizations:manage`; the verified API key user becomes its first administrator.
* `POST /api/business/organizations/{org_id}/members`: an organization administrator registers a member with role `admin` or `member`. The member ID must match that member's API key user ID.
* `GET  /api/business/organizations/{org_id}`: get organization info.
* `GET  /api/business/channels/{channel_id}/proposals`: list pending channel changes.
* `POST /api/business/channels/{channel_id}/organizations/{org_id}/proposals`: propose a channel change.
* `POST /api/business/channels/{channel_id}/organizations/{org_id}/proposals/{proposal_id}/endorsements`: endorse a change.
* `DELETE /api/business/channels/{channel_id}/organizations/{org_id}/proposals/{proposal_id}`: withdraw a change.
* `PUT  /api/business/channels/{channel_id}/organizations/{org_id}/private-collections/{collection}/data/{key}`: write a private value.
* `POST /api/business/channels/{channel_id}/organizations/{org_id}/private-collections/{collection}/data/{key}/endorsements`: endorse a pending value.
* `GET  /api/business/channels/{channel_id}/organizations/{org_id}/private-collections/{collection}/data/{key}`: read a private value.

## Provisioning and permissions

Provisioning requires API key authentication to be enabled. A trusted operator assigns `organizations:manage` and `channels:manage` scopes when provisioning API keys; these routes do not issue keys. Organization creation also requires `chains`, and the key's verified user ID becomes the first organization administrator. Member registration requires `chains` and an existing organization administrator. Channel creation and private-collection creation require `chains` and `channels:manage`. Event submission uses the authenticated API key user ID and channel role policy.

The organization, member, and channel registry is saved and restored through configured SQLite, PostgreSQL or `RedisLedgerAdapter` storage. Redis ledger startup requires [durable AOF configuration](../modules/storage.md#redis-ledger). The in-memory backend is process-local. `ca_config` is retained as API-process metadata and is not used to verify member certificates. Direct Python channel and private-collection methods accept organization IDs as endorsements and require a trusted caller; they do not verify endorsement signatures.

Channel blocks close when the batch reaches `block_size` (default 500) or the oldest pending event reaches `batch_timeout` in seconds (default 2). The timer resumes from pending ledger records on restart. Persistent private collections require `HRC_PRIVATE_COLLECTION_KEY` to protect collection keys outside the database. See [Configuration](config.md).

```bash
ORG_PROVISIONER_KEY=replace-me
ORG_ADMIN_KEY=replace-me
CHANNEL_PROVISIONER_KEY=replace-me

curl -s -X POST http://localhost:2661/api/business/organizations \
  -H 'X-API-Key: '"$ORG_PROVISIONER_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"org_id": "orgA", "ca_config": {}}'

curl -s -X POST http://localhost:2661/api/business/organizations/orgA/members \
  -H 'X-API-Key: '"$ORG_ADMIN_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"member_id": "userB", "role": "member"}'

curl -s -X POST http://localhost:2661/api/business/channels \
  -H 'X-API-Key: '"$CHANNEL_PROVISIONER_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"channel_id": "test_channel", "organizations": ["orgA"], "policy": {"read": "MEMBER", "write": "ADMIN", "endorsement": "MAJORITY"}}'
```

Event submissions also require the `events` API key permission.

## Channel changes

All routes in this section and the next need the `chains` scope and membership in the channel; other callers get `404`. Only an administrator of the named organization can propose, endorse or withdraw.

| `action` | `parameters` |
| --- | --- |
| `update_policy` | one or more of `read`, `write`, `endorsement` |
| `suspend` | `reason` (optional) |
| `resume` | none |
| `add_organization`, `remove_organization` | `organization_id` |

The proposer's organization counts as the first endorsement. The change applies as soon as the channel's `endorsement` policy is met, and the response `status` becomes `applied`; until then it is `pending`. An endorsement counts only while its user is still an administrator, and an organization being removed has no vote on its own removal. Unknown fields return `422`; a duplicate proposal, or one that does not fit the channel's state, returns `409`.

```bash
curl -s -X POST http://localhost:2661/api/business/channels/test_channel/organizations/orgA/proposals \
  -H 'X-API-Key: '"$ORG_ADMIN_KEY" -H 'Content-Type: application/json' \
  -d '{"action": "suspend", "parameters": {"reason": "audit"}}'
```

## Private data {#private-data}

Writing and endorsing follow the channel's write policy, reading follows its read policy, and the organization must belong to the collection. A new value stays in `pending` until the collection's `endorsement_policy` is met, then becomes `committed`; the previous committed value stays readable meanwhile. Endorse with the `value_hash` from the write or read response, so an organization approves exactly the value it has seen. Responses carry `Cache-Control: no-store`.

```bash
curl -s -X PUT http://localhost:2661/api/business/channels/test_channel/organizations/orgA/private-collections/sensitive_docs/data/doc-1 \
  -H 'X-API-Key: '"$ORG_ADMIN_KEY" -H 'Content-Type: application/json' \
  -d '{"value": {"terms": "net-30"}}'

curl -s -X POST http://localhost:2661/api/business/channels/test_channel/organizations/orgB/private-collections/sensitive_docs/data/doc-1/endorsements \
  -H 'X-API-Key: '"$ORG_B_ADMIN_KEY" -H 'Content-Type: application/json' \
  -d '{"value_hash": "'"$VALUE_HASH"'"}'
```

## Federation API

`hierachain/api/business/federation.py` registers the `/api/business/federation` routes. See [PoF sharing](../consensus/pof.md) for the endpoint table, issuer setup and recipient workflow.

Publication, grant, revocation and receipt writes return a signed envelope with `record` and `signature`. Grant status reads return `status`, `publication`, `grant`, `revocation` and `receipts`. Authorization returns a signed `decision` for the requested operation and challenge. Successful responses and errors handled by the federation routes carry `Cache-Control: no-store`.

The route returns `401` for missing authentication, `403` for insufficient permission or an operation outside the grant, `404` for a missing or inaccessible record, `409` for a lifecycle or record conflict, and `503` if issuer state is unavailable. Invalid request schemas return `422`.

## Curl Examples

```bash
# Health
curl -s http://localhost:2661/api/business/health

# Create channel
curl -s -X POST http://localhost:2661/api/business/channels \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: '"$CHANNEL_PROVISIONER_KEY" \
  -d '{"channel_id": "test_channel", "organizations": ["orgA"], "policy": {"read": "MEMBER", "write": "ADMIN", "endorsement": "MAJORITY"}}'

# Get channel
curl -s http://localhost:2661/api/business/channels/test_channel \
  -H 'X-API-Key: '"$CHANNEL_PROVISIONER_KEY"

# Create private collection for channel
curl -s -X POST \
  http://localhost:2661/api/business/channels/test_channel/private-collections \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: '"$CHANNEL_PROVISIONER_KEY" \
  -d '{"name": "sensitive_docs", "members": ["orgA"], "config": {"block_to_purge": 1000, "endorsement_policy": "MAJORITY"}}'

# Organization
curl -s -X POST http://localhost:2661/api/business/organizations \
  -H 'Content-Type: application/json' \
  -H 'X-API-Key: '"$ORG_PROVISIONER_KEY" \
  -d '{"org_id": "orgA", "ca_config": {}}'

# Get organization
curl -s http://localhost:2661/api/business/organizations/orgA \
  -H 'X-API-Key: '"$ORG_PROVISIONER_KEY"
```

If API key authentication is enabled (production), add the header per `settings.API_KEY_NAME` (default `X-API-Key`).

## Security & Configuration

* API key authentication via `security/verify/api_key_verifier.py` (when `AUTH_ENABLED=true`).
* Keys, signing and access control: [Security Module](../modules/security.md).
* Host/port configuration and security in `hierachain/config/settings.py`.

## Related

* API Ledger: [API Ledger](api-ledger.md)
* Security Architecture: [Security (in-depth)](../architecture/security.md)
* Modules: [API](../modules/api.md)
