---
title: "PoF Linking Layer over PoA"
description: "PoF for the MainChain: several nodes agree on every block, with a rotating leader that is replaced when it is unavailable."
---

# PoF Linking Layer over PoA

PoA is the primary internal consensus of each node and chain: it covers local block creation and ordering, and creator signing under the node's own authority identity. Each leader node keeps its own PoA-signed local ledger.

PoF is the linking layer on top of those PoA nodes. It connects PoA nodes to each other through a rotating leader by block height and quorum endorsements from the leader nodes. PoF endorsements are additive to the PoA creator signatures on blocks, never a replacement for them.

Selecting `proof_of_federation` for the MainChain makes the configured nodes keep one identical MainChain, in every environment including production. A block becomes final only after a quorum of nodes has voted for it, and another node takes over when the scheduled leader is unavailable. Sub-Chains always use PoA on their own node.

The [PoF sharing workflow](./pof.md) is a separate, business-level use: an issuer publishes a version from a PoA Sub-Chain and grants time-limited access through a durable issuer channel enabled with `HRC_FEDERATION_CHANNEL`. Sharing decides who may use a published version; the PoF linking layer endorses blocks across nodes.

## Selector configuration

* MainChain consensus is selected with `HRC_MAINCHAIN_CONSENSUS`, falling back to `HRC_CONSENSUS_TYPE`. Setting either to `proof_of_federation` selects PoF as the chain's own consensus type.
* Sub-Chains accept only `proof_of_authority`; any other `consensus_type` raises `ValueError`.
* `proof_of_authority` remains the default internal consensus selected when neither variable chooses PoF. The peer endpoints `POST /internal/pof/status`, `/endorse`, `/vote` and `/append` are registered in every environment and return HTTP 503 until a transport credential is configured.

## Validator configuration

Leader nodes are configured through the `HRC_POF_VALIDATORS` environment variable as a JSON object keyed by validator ID. Each entry requires a valid Ed25519 `public_key` in hex and may set `base_url`. An entry may also set an optional per-peer `transport_token` field; when an entry has no such field, the `HRC_POF_TRANSPORT_TOKEN` environment variable is used as the fallback transport credential. On the receiving node, a per-peer credential is accepted only for the node's own leader entry or the requesting leader's entry, so one validator's credential cannot authenticate requests for another validator.

```dotenv
HRC_POF_VALIDATORS={"node_a":{"public_key":"<hex Ed25519 public key>","base_url":"https://node-a.example.com","transport_token":"<per-peer credential>"},"node_b":{"public_key":"<hex Ed25519 public key>","base_url":"https://node-b.example.com"}}
HRC_POF_TRANSPORT_TOKEN=<fallback transport credential>
```

A validator public key is mandatory and unique per federation: a missing or invalid key is rejected rather than generated automatically, and registering the same public key under two validator IDs is rejected. Membership changes apply from an explicit height and do not rewrite the membership of earlier heights. When storage is bound to the chain, PoF persists its membership epochs with those effective heights, validator public keys, and per-height endorsed block hashes through the ledger storage state methods. On restart the node restores the stored epochs and endorsed hashes instead of rebuilding historical membership from the current environment, so a validator added during recovery only takes effect from a new height. Removing a validator keeps its public key metadata so historical heights remain verifiable, while only the latest epoch membership is active. If the durable consensus-state write fails while storage is bound, endorsement, validator changes, and finalization are refused rather than acknowledged in memory.

The member list is stored with the ledger. A node refuses to start when the validator IDs in `HRC_POF_VALIDATORS` differ from the stored members. A node whose signing key is not in the list logs a warning and can neither propose nor vote.

With `HRC_ENV=production`, startup also fails unless at least three validators are configured, the node's own signing key matches one of them, every other validator has a `base_url` using HTTPS or loopback HTTP, and every other validator has a transport credential, either its own or through `HRC_POF_TRANSPORT_TOKEN`. PoF needs durable ledger storage like every production MainChain.

## Requirements for a federation

* **Number of nodes**: a quorum is `floor(2n/3)+1`. Four nodes keep working with one node down. Three nodes need all three, so use at least four when an outage must not stop the MainChain.
* **Clocks**: leader slots follow the clock. Keep every node synchronized with NTP.
* **Trusted keys**: every node lists the block-signing keys of all members in its trusted block key map.
* **Same version**: upgrade all members together. Members of an earlier version do not have the vote endpoints.

## Leader rotation and quorum

Members are sorted by ID. The first slot of a height opens 5 seconds after the previous block, and each slot lasts 10 seconds (`view_seconds`). The leader is `members[(height + slot) % n]`, so when the scheduled leader does not finish a block in its slot, the next member proposes. Before the first block, slots are counted from the clock alone, so the nodes agree on them without a common genesis block. A slot without waiting events or an unfinished block produces nothing.

The leader decides one block in these steps:

1. **Status**: ask the other nodes for their latest block, and fetch missing blocks first.
2. **Endorse**: collect signed endorsements for the proposed block from a quorum. The scheduled leader's endorsement comes first in the block.
3. **Prepare**: collect a quorum of votes for the sealed block.
4. **Commit**: send the prepare votes as a certificate. Each node stores the block as locked before it answers with a commit vote.
5. **Append**: store the block and send it with the commit certificate to every node.

A node that locked a block votes for a different block at the same height only when it is shown a prepare certificate from a later slot, and a new leader must continue with the highest locked block it finds. Two different blocks therefore cannot both become final while fewer than one third of the nodes are dishonest. Votes, locks and the latest commit certificate are stored with the ledger before a node answers, so a restart does not forget them.

One endorsement per leader counts for each height and slot. Invalid endorsements and votes are dropped and do not invalidate an otherwise valid quorum. Peer requests run concurrently without holding the MainChain lock. Plain-HTTP peer URLs are refused, except for loopback URLs.

## Waiting proofs and catching up

Each node puts its own Sub-Chain registrations and proofs on the MainChain when it is the leader. With `n` nodes this can take about `n × 10` seconds. Until then `submit-proof` answers HTTP 202 without `main_chain_block_index`, and the proof stays queued on that node.

A node that was offline fetches the missing blocks from the other nodes and checks every block and the commit certificate of the newest one before storing them. When the nodes start for the first time, they take the signed genesis block of the leader that finishes the first block. When fewer nodes than a quorum are reachable, no block is made, a warning is logged and the events wait.

## Dishonest members

With `n` nodes, up to `(n - 1) / 3` members, rounded down, may lie or sign conflicting votes without splitting the MainChain: one of four, two of seven. The automated tests run one such member of four. It signs every vote it is asked for, runs twice with the same key, forgets its earlier votes, hides locked blocks and sends false history.

* **Dates**: a node does not endorse a block dated more than one slot (10 seconds) ahead of its own clock.
* **History**: a node checks each page of blocks and its endorsements before it asks for the next page.
* **Slow replies**: a node waits at most 5 seconds for a reply, reads at most 16 MiB, and keeps at most 8 requests open per member.

A dishonest member can still waste its own leader slots, propose any event that passes validation, and load the other nodes with requests. Remove its transport token and stop accepting its connections when you find one.

## Block validation and finalization

Block validation checks previous-hash linkage, height continuity, a timestamp at most 300 seconds ahead of the local clock (`max_clock_drift_seconds`), the minimum validator count, and a valid signature from the scheduled leader that other endorsements cannot replace. The block's PoA creator signature from local creation remains part of the block; PoF endorsements are added on top of it. Endorsement signing and proposal endorsement also refuse when the federation is below the minimum validator count, and endorsement verification requires the `proof_of_federation` consensus type in the endorsement details.

Endorsement signatures use a versioned message format. Legacy-format signatures are rejected by default; set `HRC_POF_ALLOW_LEGACY_SIGNATURES=true` only while migrating historical blocks.

## Try it locally

```bash
python -m scripts.verify_pof_failover
```

The script starts four production servers on `127.0.0.1` with temporary data, stops one leader, checks that the other three continue, starts it again and compares the four MainChains.

## Related

* [PoF sharing](./pof.md)
* [Proof of Authority](./poa.md)
* [Consensus mechanisms](../workflows/consensus_mechanisms.md)
* [Configuration](../reference/config.md)
