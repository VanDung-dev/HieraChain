---
title: "Fault-tolerance & Integrity"
description: "Actual resource protection and integrity checks in HieraChain (no separate Resource Guard/Integrity module)."
icon: material/shield-check
---

# Fault tolerance and integrity

Resource limits and ledger integrity checks run in the API middleware, ordering service and block verifier.

## Resource protection

* Rate and payload limits live in `hierachain/api/middleware.py` (`add_rate_limit`, `add_payload_limit` with `HRC_RATE_LIMIT`, `HRC_RATE_LIMIT_RPM`, `HRC_RATE_LIMIT_BACKEND`, `HRC_TRUSTED_PROXIES`). For POST, PUT, and PATCH requests, a parseable `Content-Length` is checked against 1 MiB; `request.stream()` byte counting runs only when the header is absent.
* `HRC_EVENT_POOL_MAX_SIZE` defaults to 10,000 and bounds the ordering queue.
* Use app middleware together with reverse proxy limits. Resource monitoring belongs to the host application.

## Integrity checks

Ledger loading and verification use the following mechanisms:

* Merkle and chain links in `hierachain/core/block.py` and `core/merkle_tree.py` (domain-separated `0x01` prefix) and `consensus/ordering/storage.py:_verify_chain_links()` (`previous_hash` chain).
* Proof verification in `ProofLedger.verify_proof()` (`hierachain/hierarchical/main_chain/proof_ledger.py`) and `BlockVerifier` (`hierachain/core/block_verifier.py`).
* Runtime integrity checks use chain links, Merkle roots, proof verification, and consensus validation. Signed projection snapshots only speed up a restart; the blocks stay the source of truth. Restoring an earlier state is an operator task: see [Disaster recovery](../how-to/disaster-recovery.md).
* `BlockVerifier.verify_chain()` checks the sequence supplied. For a nonempty sequence, the first block must be genesis at index `0` with `previous_hash` equal to `"0"`, and links among supplied blocks are checked. An empty sequence returns `VALID`. The API has no expected tip height or hash, so a valid prefix that omits later blocks can pass.

```mermaid
graph LR
    A[Block finalize] --> B[previous_hash check]
    B --> C[Merkle root verify]
    C --> D[Proof verify on MainChain]
    D --> E[Operational recovery if needed]
```

## Related

*   [Journal](../modules/journal.md)
*   [Secure Logging](./lockdown-logging.md)
