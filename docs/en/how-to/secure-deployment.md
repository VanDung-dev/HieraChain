---
title: "Secure Deployment"
description: "Enable authentication, CORS, Rate Limit, API Key, and ordering limits; production environment configuration guide for HieraChain."
icon: material/shield-check
---

# Secure deployment

Configure API-key authentication, CORS, rate limits and ordering limits in HieraChain. Terminate HTTPS and configure HSTS at the enterprise reverse proxy or API gateway. Provision a signing identity and trusted key map as described in [Quickstart](../getting-started/quickstart.md) before starting chains.

## Environment preparation

* Manage secrets via environment variables/secret manager (do not commit .env to VCS).
* Enable appropriate logging (`LOG_LEVEL=INFO` or `WARNING`).

## Enable API-key authentication

In production, API key authentication is mandatory. `HRC_AUTH_ENABLED=false`, a missing key file, or an invalid key file prevents startup. Configure:

```dotenv
# .env
HRC_AUTH_ENABLED=true
HRC_API_KEY_LOCATION=header
HRC_API_KEY_NAME=X-API-Key
HRC_API_KEYS_FILE=/absolute/path/to/api-keys.json
HRC_API_KEY_REVOCATIONS_DB=/absolute/path/to/persistent/auth-state.sqlite3
```

Generate an initial key and save its metadata outside the repository:

```bash
export HRC_API_KEYS_SOURCE_FILE="$HOME/.config/hierachain/api-keys.json"
mkdir -p "$(dirname "$HRC_API_KEYS_SOURCE_FILE")"
hrc key create-api-key --user-id operator --file "$HRC_API_KEYS_SOURCE_FILE" \
  -p chains -p chains:manage -p events -p proofs -p organizations:manage -p channels:manage -p admin
```

Store the printed key in the client's secret manager. For Docker Compose, set `HRC_API_KEYS_SOURCE_FILE` to this host file; Compose mounts it read-only at `/run/secrets/hrc_api_keys` on every node. For a direct process, set `HRC_API_KEYS_FILE` to the same absolute path. Keep `HRC_API_KEY_REVOCATIONS_DB` on persistent writable storage shared by workers on each host. To share revocations and lockouts across hosts, set the same `HRC_AUTH_STATE_REDIS_URL` on every node and enable Redis persistence. `hrc key revoke-api-key --user-id <user>` revokes every key of a user, and servers sharing that state reject the keys at once; run it with the same revocation settings as the server, for example inside the node container. There is no administrative revocation endpoint. A running server reads the key file again when it changes, so keys created with `hrc key create-api-key` work on the next request. If the changed file is unusable, the server logs an error and keeps the previous keys; to block a key, use `hrc key revoke-api-key` rather than emptying the file. On a Linux host, Compose keeps showing a container the file that existed when it started, because the command replaces the file: restart the nodes after creating a key there. A mounted directory does not have this limit, so nodes started with `docker/docker-compose.single-writer.yml` need no restart.
The optional Compose `stress-test` profile also needs `HRC_API_KEY` set to one of the provisioned keys.

Client needs to send the header:

```bash
X-API-Key: <your-secret-key>
```

API key verification code: `hierachain/security/verify/api_key_verifier.py`. WebSocket clients must send the same header.

## CORS configuration

Only allow trusted origins in production:

```dotenv
# .env
HRC_CORS_ALLOW_ALL=false
HRC_CORS_ORIGINS=https://admin.example.com,https://console.example.com
```

## Configure HSTS at the HTTPS proxy

Set `Strict-Transport-Security` on HTTPS responses at the reverse proxy or API gateway. HieraChain does not add this header or expose a setting for it.

## Enable rate limiting

Mitigate DoS at the application level:

```dotenv
# .env
HRC_RATE_LIMIT=true
HRC_RATE_LIMIT_RPM=100
```

Note: actual deployment should combine rate limiting at the reverse proxy (Nginx/Envoy/API Gateway).

## Ordering limits

The API limits request bodies to 1 MiB (`add_payload_limit` in `hierachain/api/middleware.py`) and the ordering service accepts at most `HRC_EVENT_POOL_MAX_SIZE` pending events per Sub-Chain (default 10000). A full pool returns HTTP 503. Combine these limits with limits at the reverse proxy.

## Starting the service

```bash
python -m hierachain
```

Default serves at `http://localhost:2661`. Set `HRC_API_HOST`/`HRC_API_PORT` if needed.

## Verification

1. Missing API key → expect 401:

    ```bash
    curl -i http://localhost:2661/api/ledger/chains
    ```

2. With API key:

    ```bash
    curl -i -H "X-API-Key: <your-secret-key>" http://localhost:2661/api/ledger/chains
    ```

3. Check `/api/ledger/ready`; it returns 200 when the database, disk, journals, ordering and recovery are all healthy:

    ```bash
    curl -i http://localhost:2661/api/ledger/ready
    ```

## Secrets and configuration

* Do not log secrets from the running service or CI. The provisioning command prints the initial key once to the operator terminal; store it in a client secret manager.
* Use `python-dotenv` only in dev; production uses secrets systems (K8s Secret, Vault…).
* `hierachain/config/secure_logging.py` masks fields whose names look sensitive; it does not recognize secrets inside free text.
* Keep `.env` owner-only (mode 0600); production startup refuses a `.env` file that others can read.

## Production checklist

Below is a quick checklist for deploying HieraChain in production:

### Mandatory

```bash
# Set production environment
export HRC_ENV=production
# proof_of_federation is also supported; see the PoF page for its extra settings
export HRC_MAINCHAIN_CONSENSUS=proof_of_authority

# Configure PostgreSQL explicitly when using the PostgreSQL storage backend
export HRC_STORAGE_BACKEND=postgres
export DATABASE_URL=postgresql+psycopg://user:password@db:5432/hierachain
# HRC_DATABASE_URL may be used instead of DATABASE_URL

# Enable authentication
export HRC_AUTH_ENABLED=true
export HRC_API_KEYS_FILE=/absolute/path/to/api-keys.json

# Provisioned signing identity and trusted block keys
export HRC_VALIDATOR_IDENTITY=/absolute/path/to/identity.json
export HRC_BLOCK_TRUSTED_KEYS_FILE=/absolute/path/to/trusted-block-keys.json
```

Assign organization permissions to each private Sub-Chain before serving requests. A Sub-Chain without assignments uses the API key's resource scopes, which can span multiple organizations. See [Organization-to-SubChain access](../modules/hierarchical.md).

For persistent private collections, provision `HRC_PRIVATE_COLLECTION_KEY` through a protected secret store. For PoF sharing, set `HRC_FEDERATION_CHANNEL` to the issuer-only channel on a supported durable backend and provision federation scopes as described in [PoF sharing](../consensus/pof.md).

### Recommended

```bash
# Enable rate limiting
export HRC_RATE_LIMIT=true
export HRC_RATE_LIMIT_RPM=100

# HSTS header must be configured at the HTTPS reverse proxy.
```

### Optional enterprise integration

HSM, KMS and Vault are integrated externally through the application's `KeyProvider`; the package does not read Vault environment variables.

### Configuration check

Production startup rejects disabled authentication, a missing or invalid API-key file, API keys in the query string, open or wildcard CORS, in-memory storage, PostgreSQL storage without a database URL, and a missing or readable-by-others identity file. A MainChain with `proof_of_federation` also needs a complete member configuration; see [PoF between nodes](../consensus/pof-linking.md). Unknown environment names and the former ZK flags are rejected in every environment. Configure LDAP, HSM and SIEM integration in the host application or deployment.

## Related

* Security Module: [Security](../modules/security.md)
* Security Architecture: [Security (in-depth)](../architecture/security.md)
* Config Reference: [Config](../reference/config.md)
