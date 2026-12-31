---
title: "Encryption & Keys"
description: "Signing keys, API keys and operator-managed key storage."
icon: material/key-chain
---

# Encryption and keys

This security layer manages system secrets. That includes encryption keys, signing key pairs and node identities.

## Key manager and key providers

File: `hierachain/security/key_manager.py`, `hierachain/security/key_provider.py`

This code creates and uses key pairs:

* Ed25519 support uses Ed25519 for fast and secure digital signatures.
* Pluggable providers support several key sources:

    * `LocalKeyProvider` keeps keys in local memory.
    * `FileVaultProvider` keeps encrypted data on disk with Fernet, using AES-128-CBC with HMAC.

* API keys are hashed with SHA-256 before they reach storage or caches (`HashedKeyStorage`, cache and permission keys). The API server's `KeyManager.revoke_key()` persists API key revocation through SQLite or a configured shared Redis backend. When no revocation store is passed, `KeyManager` uses `SQLiteRevocationStore` at `HRC_API_KEY_REVOCATIONS_DB`. Revocation checks bypass cached key permissions.

## Node identity

File: `hierachain/core/identity_loader.py`

`load_node_identity()` reads the node identity configured by `HRC_VALIDATOR_IDENTITY`. The identity contains the node ID, MSP identifier string and Ed25519 signing key pair, and optionally a separate block signing key. Loading rejects a signing public key that does not match its private key; production also requires file mode `0600`. There are no X.509 certificates and no mutual TLS; terminate TLS at the reverse proxy.

## Key backup and recovery

Files: `hierachain/cli/key.py`, `hierachain/cli/backup.py`, `hierachain/security/key_provider.py` (`FileVaultProvider`)

The available mechanisms are:

* `hrc node backup` copies the node identity, trusted key map, API key file and `.env` with the data of a stopped node and records SHA-256 hashes. The copies are not encrypted. See [Durability and disaster recovery](../how-to/disaster-recovery.md).

* Generation runs `hrc key generate --output validator_key.json` (CLI) to create an Ed25519 pair via `Ed25519PrivateKey.generate()` and write `{private_key, public_key}` hex JSON. The new file has mode `0600` on POSIX systems; generation refuses to overwrite an existing file. With `--node-id`, the command writes a node identity (`node_id`, `msp_id`, `signing_key`, `signing_public_key`) for `HRC_VALIDATOR_IDENTITY`. The `show` and `verify` commands inspect either file.
* Encrypted vault (dev and test only) uses `FileVaultProvider` to encrypt the vault file with `PBKDF2HMAC(SHA256, 310_000 iter)` and `Fernet(AES-128-CBC+HMAC)`. Its password is passed to the provider constructor. Production HSM or KMS support requires an application-specific `KeyProvider`; no built-in master-key provider exists.
* Backups are not distributed, rotated or cleaned up automatically. Copy vault files and any key file outside the configured paths yourself.

## Key scope

* Block signing loads a complete node identity through `HRC_VALIDATOR_IDENTITY`, including an Ed25519 signing pair. The CLI file containing only `private_key` and `public_key` is a provider file, not that complete identity. Back up the identity and `HRC_BLOCK_TRUSTED_KEYS_FILE` together; see [Key Backup](../workflows/key-backup.md). There is no master-key provider; startup rejects `HRC_MASTER_KEY_FILE`.
* API keys are managed by `KeyManager` (create, revoke, permission, cached via `KeyStorage`/`KeyCacheManager`), not per-entity signing keys.
* There is no built-in hierarchy like Master to Domain to Entity. Domain isolation relies on Sub-Chain separation.

## Related

*   [Authorization & Access Control](./authorization-access-control.md)
