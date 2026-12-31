"""Verification of client signatures on ledger write requests."""

import os
from collections.abc import Mapping

from fastapi import HTTPException

from hierachain.config.serialization import loads_json
from hierachain.config.settings import get_settings
from hierachain.security.verify.signature_verifier import SignatureVerifier

signature_verifier = SignatureVerifier()

_trusted_sender_keys: tuple[str, float, frozenset[str]] | None = None


def _trusted_sender_key_set() -> frozenset[str] | None:
    global _trusted_sender_keys
    path = get_settings().BLOCK_TRUSTED_KEYS_FILE
    if not path:
        return None
    try:
        modified_at = os.path.getmtime(path)
    except OSError:
        return None
    if (
        _trusted_sender_keys is not None
        and _trusted_sender_keys[0] == path
        and _trusted_sender_keys[1] == modified_at
    ):
        return _trusted_sender_keys[2]
    try:
        with open(path, "rb") as trusted_file:
            raw_keys = loads_json(trusted_file.read())
    except (OSError, ValueError):
        return None
    if not isinstance(raw_keys, dict) or not raw_keys:
        return None
    keys = frozenset(
        value.removeprefix("0x").lower()
        for value in raw_keys.values()
        if isinstance(value, str) and value
    )
    _trusted_sender_keys = (path, modified_at, keys)
    return keys


def verify_signed_payload(payload: Mapping[str, object]) -> None:
    signature, sender = payload.get("signature"), payload.get("sender")
    if not signature:
        if get_settings().env == "production":
            raise HTTPException(422, "Signed events are required in production.")
        return
    if not isinstance(sender, str) or not sender:
        raise HTTPException(422, "A sender is required for a signed event.")
    trusted_senders = _trusted_sender_key_set()
    if trusted_senders is None and get_settings().env == "production":
        raise HTTPException(422, "Trusted identity registry is not configured for signed events.")
    if trusted_senders is not None and sender.removeprefix("0x").lower() not in trusted_senders:
        raise HTTPException(422, "Sender is not a registered trusted identity.")
    if not signature_verifier.verify_event_signature(payload, sender):
        raise HTTPException(422, "Cryptographic signature verification failed.")
