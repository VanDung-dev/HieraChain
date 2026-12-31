"""Federation consensus built from the environment, with production readiness checks."""

import ipaddress
import json
import os
from collections.abc import Mapping
from urllib.parse import urlparse

from hierachain.consensus.proof_of_federation import ProofOfFederation, valid_public_key_bytes


def validators_from_env() -> dict[str, dict[str, str]]:
    """Parse HRC_POF_VALIDATORS: JSON object leader_id -> {public_key, base_url, transport_token}."""
    raw = os.getenv("HRC_POF_VALIDATORS", "").strip()
    if not raw:
        return {}
    parsed: object = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("HRC_POF_VALIDATORS must be a JSON object")
    result: dict[str, dict[str, str]] = {}
    seen_public_keys: set[bytes] = set()
    for leader_id, entry in parsed.items():
        if not isinstance(leader_id, str) or not leader_id or not isinstance(entry, dict):
            raise ValueError("HRC_POF_VALIDATORS entries must be objects keyed by leader id")
        public_key = entry.get("public_key")
        base_url = entry.get("base_url", "")
        transport_token = entry.get("transport_token", "")
        if not isinstance(public_key, str) or not public_key:
            raise ValueError(f"HRC_POF_VALIDATORS entry {leader_id!r} requires a public_key string")
        decoded_public_key = valid_public_key_bytes(public_key)
        if decoded_public_key is None:
            raise ValueError(
                f"HRC_POF_VALIDATORS entry {leader_id!r} requires a valid "
                "hex-encoded 32-byte public_key"
            )
        if not isinstance(base_url, str):
            raise ValueError(f"HRC_POF_VALIDATORS entry {leader_id!r} requires a base_url string")
        if not isinstance(transport_token, str):
            raise ValueError(
                f"HRC_POF_VALIDATORS entry {leader_id!r} requires a transport_token string"
            )
        if decoded_public_key in seen_public_keys:
            raise ValueError(
                f"HRC_POF_VALIDATORS duplicate public_key for entry {leader_id!r}"
            )
        seen_public_keys.add(decoded_public_key)
        result[leader_id] = {
            "public_key": public_key,
            "base_url": base_url,
            "transport_token": transport_token,
        }
    return result


def _is_loopback_hostname(hostname: str) -> bool:
    lowered = hostname.strip().lower()
    if lowered in {"localhost", ".localhost"} or lowered.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(lowered).is_loopback
    except ValueError:
        return False


def _validate_production_readiness(
    instance: ProofOfFederation,
    validators: Mapping[str, Mapping[str, str]],
) -> None:
    min_validators = instance.minimum_validators()
    if len(validators) < min_validators:
        raise RuntimeError(
            f"Production PoF requires at least {min_validators} configured validators"
        )
    own_id = instance.own_leader_id()
    if own_id is None:
        raise RuntimeError(
            "Production PoF requires the node signing key to match a configured validator"
        )
    global_transport_token = (
        os.getenv("HRC_POF_TRANSPORT_TOKEN", "").strip()
        or instance._settings.POF_TRANSPORT_TOKEN
    )
    for leader_id in sorted(validators):
        if leader_id == own_id:
            continue
        entry = validators[leader_id]
        base_url = entry.get("base_url", "")
        if not base_url:
            raise RuntimeError(f"Production PoF validator {leader_id!r} requires a base_url")
        parsed = urlparse(base_url)
        hostname = parsed.hostname or ""
        if parsed.scheme not in {"http", "https"} or not hostname:
            raise RuntimeError(
                f"Production PoF validator {leader_id!r} requires an http(s) base_url"
            )
        if parsed.scheme == "http" and not _is_loopback_hostname(hostname):
            raise RuntimeError(
                f"Production PoF validator {leader_id!r} requires HTTPS or a loopback base_url"
            )
        if not global_transport_token and not entry.get("transport_token"):
            raise RuntimeError(
                f"Production PoF validator {leader_id!r} requires a transport credential "
                "(HRC_POF_TRANSPORT_TOKEN or per-validator transport_token)"
            )


def build_configured_pof(name: str, signing_key_hex: str | None = None) -> ProofOfFederation:
    """Build a ProofOfFederation with the validator set from the environment."""
    instance = ProofOfFederation(name, signing_key_hex=signing_key_hex)
    validators = validators_from_env()
    instance.configure_validators(validators)
    if instance._settings.env == "production":
        _validate_production_readiness(instance, validators)
    return instance
