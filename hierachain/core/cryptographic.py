"""
Security Utilities for HieraChain.

This module provides cryptographic primitives for the HieraChain Ledger,
focusing on Ed25519 for digital signatures as required for enterprise-grade security.
"""

import binascii
import logging
import os
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

from nacl.encoding import HexEncoder
from nacl.exceptions import BadSignatureError
from nacl.signing import SigningKey, VerifyKey

_verify_thread_pool = ThreadPoolExecutor(max_workers=os.cpu_count() or 4)

logger = logging.getLogger(__name__)


class CryptoError(Exception):
    """Base exception for cryptographic errors."""


class KeyPair:
    """
    Represents an Ed25519 key pair for signing and verification.
    """
    def __init__(self, private_key: SigningKey | None = None) -> None:
        if private_key:
            self._signing_key: SigningKey = private_key
        else:
            self._signing_key = SigningKey.generate()
        self._verify_key: VerifyKey = self._signing_key.verify_key

    @property
    def public_key(self) -> str:
        """Return the public key as a hex string."""
        return self._verify_key.encode(encoder=HexEncoder).decode('utf-8')

    @property
    def private_key(self) -> str:
        """Return the private key as a hex string (CAUTION: Sensitive)."""
        return self._signing_key.encode(encoder=HexEncoder).decode('utf-8')

    @classmethod
    def generate(cls) -> 'KeyPair':
        """Generate a new random key pair."""
        return cls()

    @classmethod
    def from_private_key(cls, private_key_hex: str) -> 'KeyPair':
        """Load a key pair from a hex-encoded private key."""
        try:
            private_key_bytes = HexEncoder.decode(private_key_hex.encode('utf-8'))
            signing_key = SigningKey(private_key_bytes)
            return cls(signing_key)
        except (binascii.Error, ValueError) as e:
            raise CryptoError(f"Invalid private key format: {e!s}")

    def sign(self, message: bytes) -> str:
        """
        Sign a message and return the signature as a hex string.
        
        Args:
            message: The message bytes to sign.
            
        Returns:
            Hex-encoded signature string.
        """
        try:
            signed = self._signing_key.sign(message)
            return signed.signature.hex()
        except (TypeError, ValueError) as e:
            raise CryptoError(f"Signing failed: {e!s}")


@lru_cache(maxsize=1024)
def _get_verify_key(public_key_hex: str) -> VerifyKey:
    return VerifyKey(HexEncoder.decode(public_key_hex.encode('utf-8')))


def verify_signature_standalone(
    public_key_hex: str, message: bytes, signature_hex: str
) -> bool:
    """
    Pure function to verify an Ed25519 signature.
    Designed to be picklable for multiprocessing.

    Args:
        public_key_hex: The signer's public key in hex format.
        message: The original message bytes.
        signature_hex: The signature in hex format.

    Returns:
        True if valid, False otherwise.
    """
    try:
        verify_key = _get_verify_key(public_key_hex)

        signature_bytes = binascii.unhexlify(signature_hex)
        if len(signature_bytes) != 64:
            return False

        verify_key.verify(message, signature_bytes)
        return True
    except (BadSignatureError, ValueError, binascii.Error):
        return False
    except Exception as e:
        logger.error("Unexpected error during verification: %s", str(e))
        return False


def verify_signature(public_key_hex: str, message: bytes, signature_hex: str) -> bool:
    """
    Verify an Ed25519 signature.
    
    Args:
        public_key_hex: The signer's public key in hex format.
        message: The original message bytes.
        signature_hex: The signature in hex format.

    Returns:
        True if valid, False otherwise.
    """
    return verify_signature_standalone(public_key_hex, message, signature_hex)


def generate_key_pair_hex() -> tuple[str, str]:
    """
    Helper to generate a raw public/private key pair in hex.
    
    Returns:
        Tuple(public_key_hex, private_key_hex)
    """
    kp = KeyPair.generate()
    return kp.public_key, kp.private_key


def _verify_single_item(item: Mapping[str, object]) -> bool:
    """Verify a single signature item. Returns False on any error."""
    pk = item.get('public_key')
    msg: object = item.get('message')
    sig = item.get('signature')
    
    if not isinstance(pk, str) or not isinstance(sig, str) or msg is None:
        return False
    
    if isinstance(msg, str):
        msg = msg.encode('utf-8')
    
    if not isinstance(msg, (bytes, bytearray)):
        return False
    
    return verify_signature_standalone(pk, bytes(msg), sig)


def verify_batch_signatures(items: Sequence[Mapping[str, object]]) -> list[bool]:
    """
    Verify a batch of signatures, designed for multiprocessing/multithreading.
    
    Args:
        items: List of dicts, each containing:
                - 'public_key': hex string
                - 'message': bytes or string (if string, will be encoded)
                - 'signature': hex string

    Returns:
        List of booleans corresponding to validity of each item.
    """
    if len(items) < 4:
        return [_verify_single_item(item) for item in items]
    return list(_verify_thread_pool.map(_verify_single_item, items))


def trusted_client_ip(host: str | None, forwarded_for: str | None, trusted_proxies: str) -> str:
    """Resolve the client IP, honouring X-Forwarded-For only from trusted proxies."""
    if host is None:
        return "unknown"
    trusted = {ip.strip() for ip in trusted_proxies.split(",") if ip.strip()}
    if forwarded_for and host in trusted:
        return forwarded_for.split(",")[0].strip() or host
    return host


def _key_digest(api_key: str) -> str:
    """Return a stable API-key denylist index, not a stored password verifier."""
    import hashlib
    return hashlib.sha256(api_key.encode()).hexdigest()
