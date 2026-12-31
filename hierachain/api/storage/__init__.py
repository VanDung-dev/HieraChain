"""
Storage module for HieraChain API.

This module provides integration with distributed storage systems like IPFS
for off-chain data storage with encryption support.
"""

from .encryption import AESEncryption, EncryptionError
from .endpoint_helpers import (
    close_ipfs_client,
    download_from_ipfs,
    get_ipfs_client,
    is_ipfs_enabled,
    process_event_details,
    resolve_cid_field,
    resolve_event_details,
    resolve_multiple_events,
)
from .ipfs_client import IPFSClient, IPFSError, create_ipfs_client_from_env
from .utils import (
    format_cid_display,
    is_cid_string,
)

__all__ = [
    # IPFS Client
    "IPFSClient",
    "IPFSError",
    "create_ipfs_client_from_env",
    # Encryption
    "AESEncryption",
    "EncryptionError",
    # Utilities
    "is_cid_string",
    "format_cid_display",
    # Endpoint Helpers
    "get_ipfs_client",
    "is_ipfs_enabled",
    "download_from_ipfs",
    "process_event_details",
    "resolve_cid_field",
    "resolve_event_details",
    "resolve_multiple_events",
    "close_ipfs_client",
]
