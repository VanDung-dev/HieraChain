"""Node-local projection snapshots for Sub-Chains.

A snapshot is a JSON file at ``data/<chain>/snapshot.json`` written
atomically (tmp + replace + fsync). It is only an optimization: startup
still verifies every block signature/hash chain first, and a snapshot is
used only when its tip hash matches the verified block at that index and
its node signature over the payload digest verifies. A snapshot with a
missing or invalid signature is discarded and state is rebuilt from blocks.
"""

import logging
import os
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from typing import cast

from hierachain.config.serialization import dumps_json, loads_json, require_json_object
from hierachain.core.cryptographic import KeyPair, verify_signature

logger = logging.getLogger(__name__)

_SIGNATURE_FIELD = "signature"


def _valid_chain_name(chain_name: str) -> bool:
    return bool(chain_name) and "/" not in chain_name and "\\" not in chain_name and chain_name not in {".", ".."}


def snapshot_path(chain_name: str) -> Path:
    return Path.cwd() / "data" / chain_name / "snapshot.json"


def _signature_message(payload: Mapping[str, object]) -> bytes:
    chain_name = payload.get("chain_name")
    tip_index = payload.get("tip_index")
    tip_hash = payload.get("tip_hash")
    if not isinstance(chain_name, str) or type(tip_index) is not int or not isinstance(tip_hash, str):
        raise ValueError("Snapshot payload is missing its signed tip fields")
    unsigned = {key: value for key, value in payload.items() if key != _SIGNATURE_FIELD}
    digest = sha256(dumps_json(unsigned, sort_keys=True).encode("utf-8")).hexdigest()
    return f"{chain_name}|{tip_index}|{tip_hash}|{digest}".encode("utf-8")


def sign_snapshot(payload: Mapping[str, object], signing_keypair: KeyPair) -> dict[str, object]:
    signed = dict(payload)
    signed[_SIGNATURE_FIELD] = signing_keypair.sign(_signature_message(payload))
    return signed


def verify_snapshot(payload: Mapping[str, object] | None, public_key_hex: str | None) -> bool:
    if payload is None or not public_key_hex:
        return False
    signature = payload.get(_SIGNATURE_FIELD)
    if not isinstance(signature, str) or not signature:
        return False
    try:
        message = _signature_message(payload)
    except (TypeError, ValueError):
        return False
    return verify_signature(public_key_hex, message, signature)


def write_snapshot(chain_name: str, payload: Mapping[str, object]) -> bool:
    if not _valid_chain_name(chain_name):
        return False
    path = snapshot_path(chain_name)
    tmp_path = path.with_suffix(".json.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = dumps_json(payload).encode("utf-8")
        descriptor = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        return True
    except (OSError, TypeError, ValueError) as exc:
        logger.warning("Failed to write projection snapshot for %s: %s", chain_name, exc)
        return False


def read_snapshot(chain_name: str) -> dict[str, object] | None:
    if not _valid_chain_name(chain_name):
        return None
    try:
        raw = snapshot_path(chain_name).read_bytes()
        return cast(dict[str, object], require_json_object(loads_json(raw)))
    except (OSError, TypeError, ValueError):
        return None
