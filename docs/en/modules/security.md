---
title: "Security Module"
description: "Overview of the multi-layer security system: API authentication, key management, sanitization and ledger integrity."
icon: material/shield-lock
---

# Security Module (`hierachain/security/*`)

## Overview

The security module provides API-key authentication, key management, sanitization and signed ledger integrity. HTTP scope checks and direct Python calls have different enforcement paths.

## Five security areas

The design groups protections into five areas that work together:

<div class="grid cards" markdown>

*   :material-account-lock:{ .lg .middle } __Authorization and access__

    ---

    API key authentication and route-level permission checks.
    [:octicons-arrow-right-24: Details](../security/authorization-access-control.md)

*   :material-lock-alert:{ .lg .middle } __Secure logging__

    ---

    Structured JSON logs with sanitization and sensitive-field redaction.
    [:octicons-arrow-right-24: Details](../security/lockdown-logging.md)

*   :material-shield-check:{ .lg .middle } __Integrity and guard__

    ---

    API and ordering resource limits, with signed-block verification during ledger loading and commitment.
    [:octicons-arrow-right-24: Details](../security/fault-tolerance-integrity.md)

*   :material-security-network:{ .lg .middle } __Input sanitization__

    ---

    Input validation and sanitization against injection attacks.
    [:octicons-arrow-right-24: Details](../security/risk-analyzer.md)

*   :material-key-chain:{ .lg .middle } __Encryption and keys__

    ---

    Ed25519 key providers, node identity loading and IPFS AES-GCM encryption.
    [:octicons-arrow-right-24: Details](../security/encryption-keys.md)

</div>

## How it connects

The runtime applies these checks in their respective paths:

* The API limits request size and rate, and each ordering service limits its pending events. There is no CPU or memory limit; set one at deployment.
* Signed blocks are checked against operator-approved creator keys; consensus-message checks depend on the selected component.
* IPFS uploads encrypt by default. SQL ledger storage does not automatically encrypt all stored event details; configure storage encryption and access controls at deployment.

## Security configuration

Main settings live in `hierachain/config/settings.py`:

* `AUTH_ENABLED` turns API authentication on or off.

## Related

*   [Security Architecture](../architecture/security.md)
*   [Remote proof anchor](../workflows/proof-anchoring.md)

## Structured log field redaction

`sanitize_for_log()`, every `SecureLogger` level, security-event context, audit details and `log_user_action()` redact complete values identified by sensitive field names before traversing dictionaries and lists. Supported names include API keys, passwords, private keys, credentials, tokens, session IDs, authorization and prefixed secret fields, in snake_case, kebab-case or camelCase. Nested containers under a sensitive field become `***`; ordinary public keys remain visible. Existing string injection sanitization and text-pattern redaction still apply. Applications should supply secrets in named structured fields; arbitrary unnamed strings cannot reliably reveal their sensitivity.
