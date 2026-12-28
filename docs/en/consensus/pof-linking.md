---
title: "PoF Linking Layer over PoA"
description: "PoF linking layer over PoA nodes: rotating leader by height and quorum endorsements across PoA-signed local blocks."
---

# PoF Linking Layer over PoA

PoA is the primary internal consensus of each node and chain: it covers local block creation and ordering, and creator signing under the node's own authority identity. Each leader node keeps its own PoA-signed local ledger.

PoF is the linking layer on top of those PoA nodes. It connects PoA nodes to each other through a rotating leader by block height and quorum endorsements from the leader nodes. PoF endorsements are additive to the PoA creator signatures on blocks, never a replacement for them.

PoF can also be selected as a chain's own consensus type through the `proof_of_federation` selector in development and test environments. PoF block production is experimental: a missed quorum, an idle period longer than one hour, or a node that missed a block can halt the chain until an operator intervenes. With `HRC_ENV=production`, API startup and MainChain or Sub-Chain construction reject the selector; use `proof_of_authority` with an [external witness](../modules/cluster.md).

The [PoF sharing workflow](./pof.md) is a separate, business-level use: an issuer publishes a version from a PoA Sub-Chain and grants time-limited access through a durable issuer channel enabled with `HRC_FEDERATION_CHANNEL`. Sharing decides who may use a published version; the PoF linking layer endorses blocks across nodes.

## Selector configuration

* MainChain consensus is selected with `HRC_MAINCHAIN_CONSENSUS`, falling back to `HRC_CONSENSUS_TYPE`. Setting either to `proof_of_federation` selects PoF as the chain's own consensus type.
* A Sub-Chain selects the same per-chain consensus type with `config={"consensus_type": "proof_of_federation"}` in its Python configuration.
* `proof_of_authority` remains the default internal consensus selected when neither variable chooses PoF. The internal endorsement endpoint is registered in every environment and fails closed with HTTP 503 until a transport credential is configured.

## Validator configuration

Leader nodes are configured through the `HRC_POF_VALIDATORS` environment variable as a JSON object keyed by validator ID. Each entry requires a valid Ed25519 `public_key` in hex and may set `base_url`. An entry may also set an optional per-peer `transport_token` field; when an entry has no such field, the `HRC_POF_TRANSPORT_TOKEN` environment variable is used as the fallback transport credential. On the receiving node, a per-peer credential is accepted only for the node's own leader entry or the requesting leader's entry, so one validator's credential cannot authenticate requests for another validator.

```dotenv
HRC_POF_VALIDATORS={"node_a":{"public_key":"<hex Ed25519 public key>","base_url":"https://node-a.example.com","transport_token":"<per-peer credential>"},"node_b":{"public_key":"<hex Ed25519 public key>","base_url":"https://node-b.example.com"}}
HRC_POF_TRANSPORT_TOKEN=<fallback transport credential>
```

A validator public key is mandatory and unique per federation: a missing or invalid key is rejected rather than generated automatically, and registering the same public key under two validator IDs is rejected. Membership changes apply from an explicit height and do not rewrite the membership of earlier heights. When storage is bound to the chain, PoF persists its membership epochs with those effective heights, validator public keys, and per-height endorsed block hashes through the ledger storage state methods. On restart the node restores the stored epochs and endorsed hashes instead of rebuilding historical membership from the current environment, so a validator added during recovery only takes effect from a new height. Removing a validator keeps its public key metadata so historical heights remain verifiable, while only the latest epoch membership is active. If the durable consensus-state write fails while storage is bound, endorsement, validator changes, and finalization are refused rather than acknowledged in memory.

The production runtime rejects PoF before it reaches this configuration. As a second guard, `build_configured_pof()` with production settings also fails unless at least three validators are configured, the node's own signing key matches a configured validator, every peer URL is HTTPS or loopback HTTP, and every peer with a URL has a transport credential either per-validator or through `HRC_POF_TRANSPORT_TOKEN`.

## Leader rotation and quorum

The leader for a height is drawn from the membership effective at that height, following the sorted validator rotation. Endorsement by the height leader comes first. A valid quorum needs `floor(2n/3)+1` distinct valid endorsements from leader nodes over the membership epoch for that height, with one endorsement per leader per height, and the scheduled height leader's own endorsement must be valid. One invalid non-leader endorsement does not invalidate an otherwise valid quorum; forged endorsements are dropped during collection, and block assembly re-verifies every endorsement (leader membership, consensus type, round, block hash, and signature) before including it. `verify_quorum_signatures()` accepts a `block_index` so message-level checks use the membership epoch for that height rather than the current validator set. A second endorsement for a different block at the same height is refused, so a leader cannot endorse two different blocks at one height. Endorsements are collected concurrently from peers without holding the MainChain chain lock. Plain-HTTP peer URLs are refused, except for loopback URLs.

## Block validation and finalization

Block validation checks previous-hash linkage, height continuity, a maximum gap between block timestamps (3600 seconds by default), the minimum validator count, and a valid signature from the scheduled leader that other endorsements cannot replace. The block's PoA creator signature from local creation remains part of the block; PoF endorsements are added on top of it. Finalizing a block without a valid leader/key/quorum pathway raises an error instead of silently producing a block without the required endorsement pathway. MainChain treats a refused PoF finalization as a block that was not finalized and keeps the pending events for a later retry, while SubChain rejects the ordered block and keeps it out of storage. Leader rotation stays deterministic: if the scheduled leader for a height is unavailable, the height is not automatically skipped, and nodes fail loudly and wait for that leader rather than diverging on a different schedule. Endorsement signing and proposal endorsement also refuse when the federation is below the minimum validator count, and endorsement verification requires the `proof_of_federation` consensus type in the endorsement details.

Endorsement signatures use a versioned message format. Legacy-format signatures are rejected by default; set `HRC_POF_ALLOW_LEGACY_SIGNATURES=true` only while migrating historical blocks.

## Related

* [PoF sharing](./pof.md)
* [Proof of Authority](./poa.md)
* [Consensus mechanisms](../workflows/consensus_mechanisms.md)
* [Configuration](../reference/config.md)
