"""
Module for loading and managing node identity and peer public keys.
"""

import logging
import os
from collections.abc import Mapping

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from hierachain.config.serialization import loads_json, require_json_object, require_json_string
from hierachain.config.settings import settings
from hierachain.core.cryptographic import CryptoError, KeyPair

logger = logging.getLogger(__name__)

class NodeIdentity:
    """Loaded identity of a node."""
    def __init__(self, data: Mapping[str, object]) -> None:
        self.node_id: str = require_json_string(data["node_id"])
        self.msp_id: str = require_json_string(data["msp_id"])
        self.signing_keypair: KeyPair = KeyPair.from_private_key(require_json_string(data["signing_key"]))
        self.signing_public_key: str = require_json_string(data["signing_public_key"])
        if self.signing_keypair.public_key != self.signing_public_key:
            raise ValueError("Node signing public key does not match its private key")
        block_key_id = data.get("block_signing_key_id")
        block_key = data.get("block_signing_key")
        if block_key_id is None and block_key is None:
            self.block_signing_key_id: str = self.node_id
            self.block_signing_keypair: KeyPair = self.signing_keypair
        elif (
            isinstance(block_key_id, str) and block_key_id.strip() == block_key_id and block_key_id
            and isinstance(block_key, str) and block_key
        ):
            self.block_signing_key_id = block_key_id
            self.block_signing_keypair = KeyPair.from_private_key(block_key)
        else:
            raise ValueError("Configure both block_signing_key_id and block_signing_key")
        self.transport_secret_key: bytes = require_json_string(data.get("transport_secret_key", "")).encode("utf-8")
        self.transport_public_key: bytes = require_json_string(data.get("transport_public_key", "")).encode("utf-8")

def load_node_identity() -> NodeIdentity | None:
    """Load node identity from the configured path."""
    path = settings.VALIDATOR_IDENTITY_PATH
    if not os.path.exists(path):
        logger.warning("Identity file not found at %s. Node will run without fixed identity.", path)
        return None
    
    try:
        with open(path, "rb") as f:
            data = loads_json(f.read())
        return NodeIdentity(require_json_object(data))
    except (AttributeError, CryptoError, KeyError, OSError, TypeError, ValueError) as e:
        logger.error("Failed to load node identity from %s: %s", path, e)
        return None

def load_all_peer_public_keys(peers_file: str) -> dict[str, str]:
    """Load public keys for all peers from a central file (for strict trust policy)."""
    if not os.path.exists(peers_file):
        return {}
    try:
        with open(peers_file, "rb") as f:
            data = require_json_object(loads_json(f.read()))
        return {
            node_id: require_json_string(require_json_object(identity)["signing_public_key"])
            for node_id, identity in data.items()
        }
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as e:
        logger.error("Failed to load peer public keys from %s: %s", peers_file, e)
        return {}


def load_trusted_block_keys(path: str) -> dict[str, bytes]:
    """Load the operator-approved node ID to Ed25519 public key map."""
    if not path:
        raise RuntimeError("HRC_BLOCK_TRUSTED_KEYS_FILE is required")
    try:
        with open(path, "rb") as trusted_file:
            raw_keys = loads_json(trusted_file.read())
        if not isinstance(raw_keys, dict) or not raw_keys:
            raise ValueError("Trusted block key map must be a non-empty object")
        result = {}
        for creator_id, public_hex in raw_keys.items():
            if not isinstance(creator_id, str) or not creator_id:
                raise ValueError("Trusted block creator ID must be non-empty")
            if not isinstance(public_hex, str):
                raise ValueError(f"Trusted block key for {creator_id} must be hex")
            public_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_hex))
            result[creator_id] = public_key.public_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        return result
    except (OSError, ValueError, TypeError) as exc:
        raise RuntimeError(f"Cannot load trusted block keys from {path}: {exc}") from exc


def _require_owner_only_identity_file() -> None:
    if settings.env != "production":
        return
    path = settings.VALIDATOR_IDENTITY_PATH
    if os.path.exists(path) and os.stat(path).st_mode & 0o077:
        raise RuntimeError(f"Node identity file must be owner-only (0600): {path}")


def require_block_identity(
    node_identity: NodeIdentity | None = None,
    trusted_public_keys: dict[str, bytes] | None = None,
) -> tuple[NodeIdentity, dict[str, bytes]]:
    """Resolve a signer and require its public key in the trusted map."""
    _require_owner_only_identity_file()
    identity = node_identity or load_node_identity()
    if identity is None:
        raise RuntimeError("A fixed node identity is required to sign blocks")
    keys = (
        trusted_public_keys if trusted_public_keys is not None
        else load_trusted_block_keys(settings.BLOCK_TRUSTED_KEYS_FILE)
    )
    key_id, keypair = block_signer(identity)
    expected = Ed25519PublicKey.from_public_bytes(
        bytes.fromhex(keypair.public_key)
    ).public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    if keys.get(key_id) != expected:
        raise RuntimeError(f"Node {identity.node_id} has no matching trusted block key for {key_id}")
    return identity, keys


def block_signer(identity: NodeIdentity) -> tuple[str, KeyPair]:
    return (
        getattr(identity, "block_signing_key_id", identity.node_id),
        getattr(identity, "block_signing_keypair", identity.signing_keypair),
    )
