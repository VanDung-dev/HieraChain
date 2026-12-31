"""
AES-256-GCM Encryption Module for IPFS Data.

This module provides encryption-at-rest for data stored in IPFS,
ensuring that even if CIDs are exposed, the underlying data remains secure.
Only authorized nodes with the correct encryption keys can decrypt the data.
"""

import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from hierachain.config.secure_logging import SecureLogger

logger = SecureLogger("hierachain.storage.encryption")


class EncryptionError(Exception):
    """Base exception for encryption-related errors."""


class AESEncryption:
    """
    AES-256-GCM encryption handler for securing data before IPFS storage.

    Uses AES-256-GCM (Galois/Counter Mode) which provides:
    - Confidentiality: Data is encrypted
    - Authenticity: Built-in authentication tag prevents tampering
    - Performance: Hardware-accelerated on most modern CPUs

    Key Features:
    - 256-bit keys for maximum security
    - Unique nonce for each encryption operation
    - Authentication tag to detect tampering
    - Support for additional authenticated data (AAD)
    """

    def __init__(self, encryption_key: bytes | None = None) -> None:
        """
        Initialize AES encryption handler.

        Args:
            encryption_key: 32-byte encryption key. If None, generates a new key.
                            In production, this should come from secure key management.

        Raises:
            EncryptionError: If key is invalid
        """
        if encryption_key is None:
            self._key: bytes = AESGCM.generate_key(bit_length=256)
        else:
            self._key = encryption_key

        if len(self._key) != 32:
            raise EncryptionError("Encryption key must be exactly 32 bytes (256 bits)")

        self._aesgcm: AESGCM = AESGCM(self._key)

    @property
    def key(self) -> bytes:
        """Get the encryption key (handle with care - sensitive material)."""
        return self._key

    def encrypt(
        self,
        plaintext: bytes,
        associated_data: bytes | None = None
    ) -> tuple[bytes, bytes]:
        """
        Encrypt plaintext using AES-256-GCM.

        Args:
            plaintext: Data to encrypt
            associated_data: Optional additional authenticated data (AAD).
                           This data is authenticated but not encrypted.
                           Useful for metadata like CID, timestamp, etc.

        Returns:
            Tuple of (ciphertext, nonce)
            - ciphertext: Encrypted data with authentication tag appended
            - nonce: 12-byte nonce used for this encryption (must be stored)

        Raises:
            EncryptionError: If encryption fails
        """
        try:
            # Generate a unique nonce for this encryption
            nonce = os.urandom(12)  # 96 bits recommended for GCM

            # Encrypt with optional AAD
            ciphertext = self._aesgcm.encrypt(nonce, plaintext, associated_data)

            logger.debug(
                "Data encrypted successfully",
                plaintext_size=len(plaintext),
                ciphertext_size=len(ciphertext)
            )

            return ciphertext, nonce

        except Exception as e:
            logger.error("Encryption failed", error=str(e))
            raise EncryptionError(f"Encryption failed: {e!s}")

    def decrypt(
        self,
        ciphertext: bytes,
        nonce: bytes,
        associated_data: bytes | None = None
    ) -> bytes:
        """
        Decrypt ciphertext using AES-256-GCM.

        Args:
            ciphertext: Encrypted data with authentication tag
            nonce: 12-byte nonce used during encryption
            associated_data: Optional AAD (must match what was used in encryption)

        Returns:
            Decrypted plaintext

        Raises:
            EncryptionError: If decryption fails or data is tampered
        """
        try:
            plaintext = self._aesgcm.decrypt(nonce, ciphertext, associated_data)

            logger.debug(
                "Data decrypted successfully",
                ciphertext_size=len(ciphertext),
                plaintext_size=len(plaintext)
            )

            return plaintext

        except Exception as e:
            logger.error("Decryption failed", error=str(e))
            raise EncryptionError(f"Decryption failed (data may be tampered): {e!s}")

    @staticmethod
    def generate_key() -> bytes:
        """
        Generate a new random 256-bit encryption key.

        Returns:
            32-byte encryption key
        """
        return AESGCM.generate_key(bit_length=256)

    def __repr__(self) -> str:
        return "<AESEncryption key_length=256bits>"
