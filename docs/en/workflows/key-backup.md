---
title: "Key Backup & Restoration"
description: "Actual key backup/restore paths in HieraChain: CLI-generated Ed25519 keys and FileVaultProvider."
icon: material/key
---

# Key backup and restoration

## Node identity backup

Block signing requires a fixed node identity and an operator-approved trusted block key map. `HRC_VALIDATOR_IDENTITY` points to the identity JSON; `HRC_BLOCK_TRUSTED_KEYS_FILE` points to the trusted public key map. Follow [Quickstart](../getting-started/quickstart.md) to provision both files.

The identity contains `node_id`, `msp_id`, `signing_key` and `signing_public_key`. It may also hold a separate block signing key in `block_signing_key_id` and `block_signing_key`. `hrc node backup` copies the identity and the trusted key map together with the node's data; see [Durability and disaster recovery](../how-to/disaster-recovery.md). Any other copy needs the same restricted access. Restore them to the configured paths before starting the node. The signing private/public keys must match, and the trusted map must contain that node's approved signing public key.

Generating a new key changes the identity's signing authority. Update the trusted maps of every affected verifier through the deployment's provisioning process; copying a new private key alone does not authorize it.

## CLI key pair files

`hierachain/cli/key.py` provides these commands through `hrc`:

```bash
hrc key generate --output validator_key.json
hrc key show --input validator_key.json
hrc key verify --input validator_key.json
```

The default JSON output contains `private_key` and `public_key` as hexadecimal strings. The file is created with mode `0600` on POSIX systems, and generation refuses to overwrite an existing file. `show` masks the private key; `verify` checks whether the public key matches the private key.

This two-field file is accepted by `LocalKeyProvider.from_file()`. It is not a complete node identity and cannot be used directly as `HRC_VALIDATOR_IDENTITY`; add `--node-id <id>` (and optionally `--msp-id`) to generate a node identity file, and put the printed entry in `HRC_BLOCK_TRUSTED_KEYS_FILE`. `python -m hierachain` starts the API server; use `hrc` for key commands.

`hrc node backup` includes the file configured as `HRC_VALIDATOR_IDENTITY`; copy other key files yourself. After restoring a file, run `hrc key verify --input validator_key.json`. The CLI supplies no encryption, automatic rotation or backup distribution.

## Encrypted vault for development and tests

`FileVaultProvider` in `hierachain/security/key_provider.py` stores a key pair in a password-protected vault. It derives a Fernet key using `PBKDF2HMAC(SHA256, 310_000 iterations)`; Fernet uses AES-128-CBC and HMAC. Supply the password to the provider constructor and keep a recoverable copy in the application's secret-management system.

The provider uses password-derived encryption for a local vault file. Development and tests are its documented target, but the code has no environment gate that blocks production use; suitability depends on deployment controls and requirements. Production HSM or KMS integration requires an application-specific `KeyProvider`. The vault is a key provider, not a replacement for the complete node identity JSON.

`FileVaultProvider` receives its password through its constructor. Deployment backups must be configured by the operator.

## Private collections and federation

Back up `HRC_PRIVATE_COLLECTION_KEY` in a protected secret store separate from the registry snapshot. Restore the same key with the corresponding registry so encrypted collection keys can be unwrapped. Keep pre-migration backups protected if they still contain raw collection keys.

For PoF, retain the issuer control channel's signed history, the hierarchy registry, the node identity and trusted keys. Restore and verify that history before serving authorization. Recipients pin the issuer's public key and retain their own signing key if they issue import receipts. A recipient backup cannot restore a revoked grant.

## Related

- [Encryption & Keys](../security/encryption-keys.md): providers and key scope
