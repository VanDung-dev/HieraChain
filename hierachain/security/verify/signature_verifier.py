"""
Signature Verification Module

Provides robust signature verification for Events,
supporting Ed25519 (via PyNaCl) and ECDSA (via cryptography).
"""

import unicodedata
from collections.abc import Mapping, Sequence

from hierachain.config.secure_logging import get_security_logger
from hierachain.config.serialization import dumps_canonical_json
from hierachain.core.cryptographic import verify_batch_signatures, verify_signature
from hierachain.security.sanitization import sanitize_dict, sanitize_string

logger = get_security_logger()


def normalize_ledger_event_fields(fields: Mapping[str, object]) -> dict[str, object]:
    normalized = dict(fields)
    for name in ("entity_id", "event_type"):
        value = normalized.get(name)
        if isinstance(value, str):
            normalized[name] = sanitize_string(value)
    details = normalized.get("details")
    if isinstance(details, dict):
        normalized["details"] = sanitize_dict(details)
    return normalized


class SignatureVerifier:
    """
    Verifies signatures for Events.
    Supports Ed25519 (default) and ECDSA algorithms.
    """

    def __init__(self) -> None:
        pass

    def verify_event_signature(self, event: Mapping[str, object], public_key: str) -> bool:
        """
        Verify the signature of an event.
        
        The event dict must contain a 'signature' field.
        The signature is verified against the canonical JSON representation of the event
        WITHOUT the 'signature' and 'data' (if strictly binary) fields, depending on
        signing spec.
        
        Assumes the signed content is the JSON dump of the event excluding 'signature'.
        
        Args:
            event: Event dictionary.
            public_key: Hex string of the public key.
            
        Returns:
            True if valid, False otherwise.
        """
        signature = event.get("signature")
        if not isinstance(signature, str) or not signature:
            logger.debug("Event has no signature")
            return False

        # Reconstruct the message that was signed
        message_bytes = self._get_signable_event_content(event)
        
        return self._verify_any(public_key, message_bytes, signature)

    def verify_embedded_signature(self, event: Mapping[str, object]) -> bool:
        """
        Verify the signature of an event where the public key is embedded.
        
        Args:
            event: Event dictionary with signature and sender_public_key in details.
            
        Returns:
            True if valid, False otherwise.
        """
        signature = event.get("signature")
        if not isinstance(signature, str) or not signature:
            logger.debug("Event has no signature")
            return False

        details = event.get("details")
        public_key: object = details.get("sender_public_key") if isinstance(details, Mapping) else None
        if not isinstance(public_key, str) or not public_key:
            logger.warning("Cannot verify event: Public key not found in details")
            return False

        message_bytes = self._get_signable_event_content(event)
        return self._verify_any(public_key, message_bytes, signature)

    def verify_event_with_key(self, event: Mapping[str, object], public_key: str) -> bool:
        """
        Verify event with an explicitly provided public key.
        """
        signature = event.get("signature")
        if not isinstance(signature, str) or not signature:
            return False
        message_bytes = self._get_signable_event_content(event)
        return self._verify_any(public_key, message_bytes, signature)

    def batch_verify(self, items: Sequence[Mapping[str, object]]) -> list[bool]:
        """
        Batch verify multiple items (events or transactions).
        Each item must have 'item' (the dict) and 'public_key'.
        
        Args:
            items: List of dicts -> [
                {'item': event_dict, 'public_key': hex_key, 'type': 'event'|'tx'}
            ]
            
        Returns:
            List of booleans.
        """
        batch_input = [self._build_batch_entry(entry) for entry in items]
        return verify_batch_signatures(batch_input)

    def _build_batch_entry(self, entry: Mapping[str, object]) -> dict[str, str | bytes]:
        """
        Build a single batch entry for verification, preserving index mapping.

        Args:
            entry: Dict with 'item', 'public_key' and optional 'type' ('event'|'tx')

        Returns:
            Dict suitable for verify_batch_signatures, or empty dict if invalid.
        """
        item_data = entry.get('item')
        pk = entry.get('public_key')

        if not isinstance(item_data, dict) or not isinstance(pk, str):
            return {}
        signature: object = item_data.get("signature")
        if not isinstance(signature, str):
            return {}

        msg = self._get_signable_event_content(item_data)

        return {
            'public_key': pk,
            'message': msg,
            'signature': signature
        }

    def _verify_any(self, public_key: str, message: bytes, signature: str) -> bool:
        """
        Try to verify with supported algorithms.
        Attempts Ed25519 first (default standard).
        """
        # Strip 0x prefix if present (cryptographic libraries expect pure hex)
        public_key = public_key.removeprefix("0x")
        signature = signature.removeprefix("0x")

        # 1. Try Ed25519 (PyNaCl) - Fast and standard for HieraChain
        if verify_signature(public_key, message, signature):
            return True
            
        # 2. Try ECDSA (secp256k1/prime256v1) if Ed25519 failed
        # This allows hybrid networks or external wallet integration
        if self._verify_ecdsa(public_key, message, signature):
            return True
            
        return False

    @staticmethod
    def _verify_ecdsa(public_key_hex: str, message: bytes, signature_hex: str) -> bool:
        """
        Verify standard ECDSA signature (e.g., from generic crypto libs).
        Supports secp256k1 and other common curves if cryptography library is present.
        """
        try:
            from cryptography.exceptions import InvalidSignature
            from cryptography.hazmat.primitives import hashes, serialization
            from cryptography.hazmat.primitives.asymmetric import ec
        except ImportError:
            logger.warning("cryptography library not available for ECDSA verification")
            return False

        try:
            # Strip 0x prefix if present
            public_key_hex = public_key_hex.removeprefix("0x")
            signature_hex = signature_hex.removeprefix("0x")

            # Decode hex strings
            pub_key_bytes = bytes.fromhex(public_key_hex)
            sig_bytes = bytes.fromhex(signature_hex)

            # Attempt to load public key (try different formats)
            try:
                # Try SubjectPublicKeyInfo (PEM/DER)
                public_key = serialization.load_der_public_key(pub_key_bytes)
            except (ValueError, TypeError):
                # Log and return False if format is unknown or unsupported
                logger.debug("Unsupported or invalid ECDSA public key format")
                return False

            # Verify signature if it's an Elliptic Curve key
            if isinstance(public_key, ec.EllipticCurvePublicKey):
                public_key.verify(sig_bytes, message, ec.ECDSA(hashes.SHA256()))
                return True
            
            return False

        except InvalidSignature:
            return False
        except (ValueError, TypeError) as e:
            logger.debug("ECDSA verification format error: %s", e)
            return False
        except Exception as e:
            logger.error(
                "Unexpected error during ECDSA verification: %s", e, error=str(e)
            )
            return False


    @staticmethod
    def _canonicalize_value(v: object) -> object:
        """Recursively canonicalize values for consistent hashing."""
        if isinstance(v, dict):
            return {k: SignatureVerifier._canonicalize_value(v[k]) for k in sorted(v.keys())}
        elif isinstance(v, list):
            return [SignatureVerifier._canonicalize_value(item) for item in v]
        elif isinstance(v, str):
            # Normalize Unicode to NFC form
            return unicodedata.normalize('NFC', v)
        elif isinstance(v, float):
            # Format floats consistently to avoid precision issues
            return f"{v:.16f}".rstrip('0').rstrip('.') if '.' in f"{v:.16f}" else f"{v:.16f}"
        else:
            return v

    @staticmethod
    def get_canonical_bytes(data: Mapping[str, object]) -> bytes:
        """
        Get cryptographically canonical bytes for signing/hashing.
        Fixes JSON canonicalization vulnerabilities.
        """
        canonical = SignatureVerifier._canonicalize_value(data)
        return dumps_canonical_json(canonical)

    @staticmethod
    def _get_signable_event_content(event: Mapping[str, object]) -> bytes:
        """
        Get canonical bytes for event signing.
        Excludes 'signature'.
        """
        event_copy = dict(event)
        if 'signature' in event_copy:
            del event_copy['signature']

        return SignatureVerifier.get_canonical_bytes(event_copy)


