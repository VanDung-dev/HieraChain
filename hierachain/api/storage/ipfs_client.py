"""
IPFS Client for HieraChain Private Swarm.

This module provides a client for interacting with a Private IPFS Swarm,
including download and decryption of payloads referenced by CID.

The client is designed to work with local IPFS daemons running in a private network,
ensuring that all data stored remains within the enterprise boundary.
"""

import json
import os
from collections.abc import Mapping
from typing import Self

import httpx

from hierachain.api.storage.encryption import AESEncryption, EncryptionError
from hierachain.config.secure_logging import SecureLogger
from hierachain.config.serialization import (
    JSONObject,
    JSONValue,
    dumps_canonical_json,
    loads_json,
    require_json_object,
)

logger = SecureLogger("hierachain.storage.ipfs_client")


class IPFSError(Exception):
    """Base exception for IPFS-related errors."""



def _parse_multiaddr(addr: str) -> tuple[str, int]:
    """Parse multiaddr format /ip4/<host>/tcp/<port> to (host, port)."""
    parts = addr.strip("/").split("/")
    return parts[1], int(parts[3])


class IPFSClient:
    """
    Client for interacting with Private IPFS Swarm with encryption support.

    Key Features:
    - Upload and download files from IPFS
    - Built-in AES-256-GCM encryption and decryption
    - Support for both raw bytes and JSON data
    - Connection pooling and error handling

    Security Model:
    - Data is encrypted before it is added to IPFS
    - Only nodes with the correct key can decrypt
    - CIDs can be public, but underlying data remains secure
    """

    _host: str
    _port: int

    def __init__(
        self,
        ipfs_host: str = "/ip4/127.0.0.1/tcp/5001",
        encryption_key: bytes | None = None,
        timeout: int = 120,
    ) -> None:
        """
        Initialize IPFS client.

        Args:
            ipfs_host: IPFS daemon API address (multiaddr format)
            encryption_key: 32-byte AES-256 key. If None, creates a new key.
            timeout: Request timeout in seconds

        Raises:
            IPFSError: If IPFS client library is not available or connection fails
        """
        self._host, self._port = _parse_multiaddr(ipfs_host)
        self._timeout: int = timeout

        # Initialize encryption
        self._encryption: AESEncryption = AESEncryption(encryption_key)

        # Lazy connection - only connect when needed
        self._client: httpx.Client | None = None

        logger.info(
            "IPFS client initialized",
            host=ipfs_host,
            encryption_enabled=True,
        )

    @property
    def encryption_key(self) -> bytes:
        """Get the encryption key (return a copy to prevent modification)."""
        return bytes(self._encryption.key)  # Return copy for safety

    # ---- Connection Management ----

    @property
    def client(self) -> httpx.Client:
        """Get the connected HTTP client, ensuring connection."""
        if self._client is None:
            try:
                # Optimize HTTP connection pool limits for heavy concurrent IPFS downloads
                limits = httpx.Limits(
                    max_keepalive_connections=50,
                    max_connections=150,
                )
                client_instance = httpx.Client(
                    base_url=f"http://{self._host}:{self._port}",
                    timeout=self._timeout,
                    limits=limits,
                )
                # Test connection
                resp = client_instance.post("/api/v0/version")
                resp.raise_for_status()
                self._client = client_instance
                logger.info("Connected to IPFS daemon", host=self._host)
            except httpx.HTTPError as e:
                logger.error("Failed to connect to IPFS daemon", error=str(e))
                raise IPFSError(f"Failed to connect to IPFS daemon: {e!s}")
        
        # Explicit type check for linters
        if self._client is None:
            raise IPFSError("IPFS client is not initialized")
        return self._client

    def _ensure_connected(self) -> None:
        """Ensure IPFS client is connected, connect if needed."""
        _ = self.client

    def upload_json(self, payload: object, metadata: Mapping[str, object] | None = None) -> tuple[str, str]:
        ciphertext, nonce = self._encryption.encrypt(
            dumps_canonical_json(payload), dumps_canonical_json(metadata) if metadata else None,
        )
        try:
            response = self.client.post(
                "/api/v0/add", params={"pin": "true"}, files={"file": ("payload", ciphertext)},
            )
            response.raise_for_status()
            cid = require_json_object(loads_json(response.content)).get("Hash")
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            logger.error("Failed to add data to IPFS", error=str(exc))
            raise IPFSError(f"Failed to add data to IPFS: {exc!s}") from exc
        if not isinstance(cid, str) or not cid:
            raise IPFSError("IPFS did not return a CID")
        return cid, nonce.hex()

    def download_bytes(
        self,
        cid: str,
        encrypted: bool = True,
        nonce: str | None = None,
        metadata: Mapping[str, object] | None = None,
    ) -> bytes:
        """
        Download and optionally decrypt data from IPFS.

        Args:
            cid: IPFS Content Identifier
            encrypted: Whether the data is encrypted
            nonce: Encryption nonce (hex string) required if encrypted=True
            metadata: Optional metadata used as AAD during encryption

        Returns:
            Decrypted bytes (or raw bytes if encrypted=False)

        Raises:
            IPFSError: If download fails or CID not found
            EncryptionError: If decryption fails
        """
        try:
            # Validate CID format (alphanumeric check)
            if not cid or not all(c.isalnum() for c in cid):
                raise IPFSError("Invalid CID format")

            # Download from IPFS via Kubo RPC
            self._ensure_connected()
            resp = self.client.post(f"/api/v0/cat?arg={cid}")
            resp.raise_for_status()
            download_data = resp.content

            logger.debug("Data downloaded from IPFS", cid=cid, size=len(download_data))

            # Decrypt if needed
            if encrypted:
                if nonce is None:
                    raise IPFSError("Nonce is required for decrypting data")

                # Validate nonce format and length
                if len(nonce) != 24:
                    raise IPFSError("Invalid nonce length: must be 24 hex characters")
                try:
                    nonce_bytes = bytes.fromhex(nonce)
                except ValueError:
                    raise IPFSError("Invalid nonce format: must be hex characters")

                # Deserialize metadata for AAD
                aad = (
                    dumps_canonical_json(metadata)
                    if metadata
                    else None
                )

                plaintext = self._encryption.decrypt(download_data, nonce_bytes, aad)

                logger.debug(
                    "Data decrypted successfully", decrypted_size=len(plaintext)
                )

                return plaintext
            else:
                return download_data

        except EncryptionError:
            raise
        except (httpx.HTTPError, ValueError) as e:
            logger.error("Failed to download data from IPFS", cid=cid, error=str(e))
            raise IPFSError(f"Failed to download data from CID {cid}: {e!s}")

    def download_json(
        self,
        cid: str,
        encrypted: bool = True,
        nonce: str | None = None,
        metadata: Mapping[str, object] | None = None,
    ) -> JSONValue:
        """
        Download and optionally decrypt JSON data from IPFS.

        Args:
            cid: IPFS Content Identifier
            encrypted: Whether the data is encrypted
            nonce: Encryption nonce (hex string)
            metadata: Optional metadata used as AAD

        Returns:
            Decrypted JSON value
        """
        try:
            json_bytes = self.download_bytes(
                cid, encrypted=encrypted, nonce=nonce, metadata=metadata
            )
            return loads_json(json_bytes)
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise IPFSError(f"JSON deserialization failed: {e!s}")

    # ---- Misc ----

    def get_stats(self, cid: str) -> JSONValue:
        """
        Get statistics for a CID.

        Args:
            cid: IPFS Content Identifier

        Returns:
            Dict with size, type, and other stats

        Raises:
            IPFSError: If stat fails
        """
        try:
            self._ensure_connected()
            resp = self.client.post(f"/api/v0/files/stat?arg=/ipfs/{cid}")
            resp.raise_for_status()

            logger.debug("Retrieved IPFS stats", cid=cid)
            return loads_json(resp.content)

        except httpx.HTTPError as e:
            logger.error("Failed to get stats", cid=cid, error=str(e))
            raise IPFSError(f"Failed to get stats for CID {cid}: {e!s}")

    def is_available(self, cid: str) -> bool:
        """
        Check if content is available on IPFS network.

        Args:
            cid: IPFS Content Identifier

        Returns:
            True if content is available, False otherwise
        """
        try:
            self._ensure_connected()
            resp = self.client.post("/api/v0/files/stat", params={"arg": f"/ipfs/{cid}"})
            return resp.is_success
        except (IPFSError, httpx.HTTPError):
            logger.debug("Content not available", cid=cid)
            return False

    def get_daemon_version(self) -> JSONObject:
        """
        Get IPFS daemon version information.

        Returns:
            Dict with version info

        Raises:
            IPFSError: If version check fails
        """
        try:
            self._ensure_connected()
            resp = self.client.post("/api/v0/version")
            resp.raise_for_status()
            version = require_json_object(loads_json(resp.content))

            # Safe access to Version key with default value
            logger.debug(
                "Retrieved IPFS daemon version",
                version=version.get("Version", "unknown"),
            )
            return {"version": version.get("Version", "unknown")}

        except (httpx.HTTPError, KeyError) as e:
            logger.error("Failed to get daemon version", error=str(e))
            raise IPFSError(f"Failed to get daemon version: {e!s}")

    def close(self) -> None:
        """Close the IPFS client connection."""
        if self._client is not None:
            try:
                self._client.close()
                logger.info("IPFS client connection closed")
            except Exception as e:
                logger.warning("Error closing IPFS client", error=str(e))
            finally:
                self._client = None

    def __enter__(self) -> Self:
        """Context manager entry."""
        return self

    def __exit__(self, *exc: object) -> None:
        """Context manager exit."""
        self.close()

    def __repr__(self) -> str:
        return f"<IPFSClient host={self._host}:{self._port}>"


def create_ipfs_client_from_env() -> IPFSClient:
    """
    Create IPFS client from environment variables.

    Environment Variables:
        HRC_IPFS_HOST: IPFS daemon API address (default: /ip4/127.0.0.1/tcp/5001)
        HRC_IPFS_ENCRYPTION_KEY: Hex-encoded 256-bit encryption key
        HRC_IPFS_TIMEOUT: Request timeout in seconds (default: 120)

    Returns:
        Configured IPFSClient instance
    """
    ipfs_host = os.getenv("HRC_IPFS_HOST", "/ip4/127.0.0.1/tcp/5001")
    timeout = int(os.getenv("HRC_IPFS_TIMEOUT", "120"))

    # Require a stable key so existing IPFS payloads remain decryptable.
    key_hex = os.getenv("HRC_IPFS_ENCRYPTION_KEY")
    if key_hex is None or len(key_hex) != 64 or any(
        char not in "0123456789abcdefABCDEF" for char in key_hex
    ):
        raise IPFSError(
            "HRC_IPFS_ENCRYPTION_KEY is required and must contain exactly "
            "64 hexadecimal characters (32 bytes)"
        )

    encryption_key = bytes.fromhex(key_hex)
    logger.info("Using encryption key from environment variable")

    return IPFSClient(
        ipfs_host=ipfs_host,
        encryption_key=encryption_key,
        timeout=timeout,
    )
