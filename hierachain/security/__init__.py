"""
Security module for HieraChain.

Provides identity management, access control, key management,
and verification services for the HieraChain Ledger.
"""

# Security Utilities & Logging
from hierachain.config.secure_logging import (
    SecureLogger,
    get_security_logger,
)
from hierachain.core.cryptographic import (
    CryptoError,
    KeyPair,
    verify_signature,
)
from hierachain.core.identity_loader import load_node_identity

# Access Control & Protection
from hierachain.security.brute_force_protector import BruteForceProtector

# Key Management
from hierachain.security.key_manager import KeyManager
from hierachain.security.key_provider import (
    FileVaultProvider,
    KeyProvider,
    LocalKeyProvider,
)
from hierachain.security.sanitization import (
    is_safe_input,
    sanitize_dict,
    sanitize_error_message,
    sanitize_for_output,
    sanitize_list,
    sanitize_string,
)

# Verification
from hierachain.security.verify import (
    APIKeyVerifier,
    BlockVerifier,
    ResourcePermissionChecker,
    SignatureVerifier,
    VerificationResult,
    VerificationStatus,
    require_chain_access,
    require_event_access,
    require_proof_access,
)

__all__ = [
    "load_node_identity",

    # Key Management
    "KeyManager",
    "KeyProvider",
    "LocalKeyProvider",
    "FileVaultProvider",

    # Access Control & Protection
    "BruteForceProtector",
    "sanitize_string",
    "sanitize_dict",
    "sanitize_list",
    "sanitize_for_output",
    "sanitize_error_message",
    "is_safe_input",

    # Verification
    "BlockVerifier",
    "VerificationStatus",
    "VerificationResult",
    "APIKeyVerifier",
    "ResourcePermissionChecker",
    "require_event_access",
    "require_chain_access",
    "require_proof_access",
    "SignatureVerifier",

    # Security Utilities & Logging
    "SecureLogger",
    "get_security_logger",
    "KeyPair",
    "CryptoError",
    "verify_signature",
]
