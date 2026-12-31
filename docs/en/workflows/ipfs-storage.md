---
title: "IPFS Encrypted Storage"
description: "Offloading large business data payloads to encrypted IPFS storage, anchoring only cryptographic CIDs."
icon: material/harddisk
---

# IPFS encrypted storage

## Overview

`IPFSClient` encrypts JSON payloads with AES-256-GCM, adds and pins them on the Kubo daemon, and reads them back. Clients of the API use `POST /api/ledger/chains/{chain_name}/payloads` or the SDK method `upload_payload()`, then submit an event with the returned CID, nonce and metadata. They need neither the encryption key nor access to the daemon. Configure the daemon and its network access separately; the client does not enforce a private swarm.

`create_ipfs_client_from_env()` requires `HRC_IPFS_ENCRYPTION_KEY` to contain exactly 64 hexadecimal characters (32 bytes). Missing or malformed keys raise `IPFSError`. Preserve this key across restarts so previously encrypted objects remain readable. A directly constructed client can generate an in-memory key when none is supplied; that key is not a persistent recovery mechanism.

## Upload and download

```mermaid
sequenceDiagram
    participant Caller as Application
    participant IC as IPFSClient
    participant AES as AESEncryption
    participant IPFS as Kubo daemon
    Caller->>IC: upload_json(payload, metadata)
    IC->>AES: encrypt(JSON bytes, canonical metadata AAD)
    AES-->>IC: ciphertext, random 12-byte nonce
    IC->>IPFS: POST /api/v0/add (pin=true)
    IPFS-->>IC: CID
    IC-->>Caller: CID, nonce
    Note over Caller: Retain CID, nonce and metadata; protect key separately
    Caller->>IC: download_json(cid, nonce=nonce, metadata=metadata)
    IC->>IPFS: POST /api/v0/cat?arg=cid
    IPFS-->>IC: ciphertext
    IC->>AES: decrypt(ciphertext, nonce, same metadata AAD)
    AES-->>IC: Authenticated plaintext
    IC-->>Caller: Decoded JSON
```

The ciphertext includes the GCM authentication tag. The nonce is returned separately as 24 hexadecimal characters. It is public metadata, not the encryption key. When metadata was used as additional authenticated data (AAD), supply the same metadata during download.

The upload pins the ciphertext on the daemon that receives it. An upload that no event refers to stays pinned until an operator removes it, and repeating an upload creates another CID because each encryption uses a new nonce. Retain pins and backups according to the daemon's operational policy. See the [SDK example](../reference/sdk-reference.md) for the full sequence.

## Security and integration

| Property | Implementation |
|:---------|:---------------|
| Confidentiality | AES-256-GCM, applied before the content leaves the client |
| Integrity | GCM tag verification with the same key, nonce and AAD |
| Nonce | Random 96-bit nonce per encryption; replay detection requires application state |
| Key configuration | Stable `HRC_IPFS_ENCRYPTION_KEY` required by the environment factory |
| Authorization | The API endpoint requires write access to the chain; `IPFSClient` itself does not check permissions |

Keep the key in a secret manager. Store the CID, nonce, encryption flag and any AAD metadata needed for retrieval. Encryption does not prevent someone who can replay an old CID from requesting the same object again.

## Errors

Upload and download failures raise `IPFSError`; encryption failures propagate as `EncryptionError`. The client has no automatic three-attempt retry or Risk Alerts integration. The application decides whether to retry and how to report failures.

`IPFSClient.is_available(cid)` checks `/api/v0/files/stat` with `arg=/ipfs/<cid>` and returns `False` for unsuccessful responses or connection failures. It does not prove that the caller has the correct decryption key.

The upload endpoint returns HTTP 404 for an unknown Sub-Chain and HTTP 503 when IPFS is disabled, not configured or unreachable.

## Key classes and methods

| Operation | Method | File |
|:----------|:-------|:-----|
| JSON upload | `IPFSClient.upload_json()` | `hierachain/api/storage/ipfs_client.py` |
| Upload endpoint | `upload_payload()` | `hierachain/api/ledger/events.py` |
| JSON download | `IPFSClient.download_json()` | `hierachain/api/storage/ipfs_client.py` |
| Environment factory | `create_ipfs_client_from_env()` | `hierachain/api/storage/ipfs_client.py` |

## Related

- [Key Backup](./key-backup.md): operator-managed key storage
