"""
Tests for storage logging security.
"""

from typing import cast

import pytest

from hierachain.security.security_utils import KeyPair
from hierachain.security.verify.signature_verifier import SignatureVerifier


class TestSignatureVerifier:
    @pytest.fixture
    def verifier(self) -> SignatureVerifier:
        return SignatureVerifier()

    @pytest.fixture
    def keypair(self) -> KeyPair:
        return KeyPair.generate()

    def test_verify_event_signature_ed25519(self, verifier: SignatureVerifier, keypair: KeyPair) -> None:
        # 1. Create a sample event
        event = {
            "entity_id": "test_user",
            "event": "CREATE",
            "timestamp": 123456789.0,
            "details": {"foo": "bar"}
        }
        
        # 2. Sign it manually using the same canonicalization rule
        # Use new secure canonicalization with Unicode normalization
        message = SignatureVerifier.get_canonical_bytes(event)
        signature = keypair.sign(message)
        
        # 3. Add signature to event
        signed_event = event.copy()
        signed_event['signature'] = signature
        
        # 4. Verify
        assert verifier.verify_event_signature(signed_event, keypair.public_key) is True

    def test_verify_event_signature_invalid(self, verifier: SignatureVerifier, keypair: KeyPair) -> None:
        event = {
            "entity_id": "test_user",
            "event": "CREATE",
            "timestamp": 123456789.0
        }
        message = SignatureVerifier.get_canonical_bytes(event)
        signature = keypair.sign(message)
        
        signed_event = event.copy()
        signed_event['signature'] = signature
        
        # Tamper with data
        signed_event['timestamp'] = cast(float, signed_event['timestamp']) + 1.0
        
        assert verifier.verify_event_signature(signed_event, keypair.public_key) is False

    def test_verify_embedded_signature(self, verifier: SignatureVerifier, keypair: KeyPair) -> None:
        event = {
            "event_id": "evt_123",
            "entity_id": "test_user",
            "event": "status_update",
            "details": {
                "sender_public_key": keypair.public_key
            }
        }

        message = SignatureVerifier.get_canonical_bytes(event)
        signature = keypair.sign(message)
        
        signed_event = event.copy()
        signed_event['signature'] = signature
        
        # Verify using extracted key
        assert verifier.verify_embedded_signature(signed_event) is True

    def test_batch_verify(self, verifier: SignatureVerifier, keypair: KeyPair) -> None:
        # Create multiple events
        batch_input = []
        
        for i in range(5):
            event = {"index": i, "data": "test"}
            msg = SignatureVerifier.get_canonical_bytes(event)
            sig = keypair.sign(msg)
            signed_event = event.copy()
            signed_event['signature'] = sig
            
            # Make one invalid
            if i == 2:
                signed_event['data'] = "tampered"
            
            batch_input.append({
                "item": signed_event,
                "public_key": keypair.public_key,
                "type": "event"
            })
            
        results = verifier.batch_verify(batch_input)
        assert len(results) == 5
        assert results[0] is True
        assert results[1] is True
        assert results[2] is False  # Tampered
        assert results[3] is True
        assert results[4] is True

    def test_missing_signature(self, verifier: SignatureVerifier, keypair: KeyPair) -> None:
        event = {"foo": "bar"}
        assert verifier.verify_event_signature(event, keypair.public_key) is False
