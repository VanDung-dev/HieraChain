---
title: "Proof of Federation (PoF)"
description: "Issuer-controlled PoF sharing workflow: expiration and revocation for versions published from PoA Sub-Chains."
---

# Proof of Federation (PoF)

PoF records sharing decisions between organizations. The issuer's PoA Sub-Chain anchors a version. The issuer signs a publication with its source block and the digest of the encrypted artifact, then signs a grant for one recipient organization. Each grant specifies `view`, `import`, or both, and a UTC Unix expiration time in seconds. The issuer's gateway retains and delivers the encrypted artifact through its existing access-controlled channel.

## Setup

1. Create a durable business channel containing only the issuer organization and set `HRC_FEDERATION_CHANNEL` to its ID on the issuer API. Issuer workers sharing the ledger use the same trusted signing identity.
2. Assign the issuer organization explicit `write` access to each source PoA Sub-Chain. Give issuer administrators the `federation:manage` API scope.
3. Register the recipient organization and its authorized users on the issuer. Give those users `federation:access`. Pin the issuer's public key in the recipient application and provide the recipient's Ed25519 receipt key when issuing its grant.

## API lifecycle

All routes use the prefix `/api/business/federation`.

| Method and path | Purpose |
|---|---|
| `POST /publications` | Publish `publication_id`, `chain_name`, `block_index` and `artifact_digest` |
| `POST /grants` | Issue `grant_id`, `publication_id`, `recipient_org`, `recipient_public_key`, `operations` and `expires_at` |
| `GET /issued-grants/{grant_id}` | Read status and receipts as issuer administrator |
| `GET /grants/{grant_id}` | Read status and receipts as an authorized recipient |
| `POST /grants/{grant_id}/authorize` | Obtain an issuer-signed decision for `operation`, `artifact_digest` and a fresh UUID `challenge` |
| `POST /revocations` | Revoke one grant or withdraw a publication for all grants using `target` and `target_id` |
| `POST /grants/{grant_id}/receipts` | Record recipient-signed `received` or `revocation_received` using `kind`, `reference` and `signature` |

Publication and grant IDs are UUIDs. Digests are SHA-256 hex strings. Keep the same IDs when retrying requests. A withdrawal blocks future grants for that publication. A revocation blocks its grant independently of any receipt. The issuer appends signed records linked by digest to durable channel storage before acknowledging writes. A persisted revocation takes effect while the record is still pending block finalization. Authorization checks refresh issuer state and fail closed when storage or validation fails. Receipt clients sign the bytes from `receipt_message()` with the recipient key. The reference is the digest of the signed grant for `received` or the digest of the relevant signed revocation for `revocation_received`.

## Copies and offline use

A copy consists of the artifact plus the signed publication and grant. Both Python SDK clients expose `authorize_federated_copy()`. The SDK verifies the signatures and artifact digest, asks the issuer for a fresh signed decision, then checks the response against the challenge for this operation. Gateways and importers must run this check before releasing or using a copy. If the issuer is offline, the copy's current authorization is unverified. Treat a failed check as a denial for that operation.

When the recipient reconnects, it can fetch the current status and acknowledge the revocation. A late `received` receipt adds an audit record while the grant stays revoked or withdrawn. A plaintext copy held outside the integrated application remains under the recipient's control. A revocation receipt confirms receipt of the notice.

For example, organization A shares an encrypted extract with B. B can retain a copy of the encrypted artifact and its signed records while disconnected. If A withdraws the version in the meantime, the SDK cannot obtain a new authorization offline, and the issuer rejects the next authorization request after B reconnects. The copy still refers to A's original publication and grant.

The issuer channel stores signed control records and their digests. Clinical data and patient identifiers belong in the separate protected transfer. PoF attests that the issuer published the selected artifact from a particular source block. Applications that need independent field-level inclusion proofs use a separate commitment scheme.

## PoF linking layer

This page covers the sharing workflow. The separate [PoF Linking Layer over PoA](./pof-linking.md) connects PoA nodes through rotating-leader endorsements and quorum checks added on top of each node's PoA-signed blocks. Production uses PoA as the internal chain consensus of each node and enables this sharing workflow over PoA Sub-Chains through `HRC_FEDERATION_CHANNEL`.
