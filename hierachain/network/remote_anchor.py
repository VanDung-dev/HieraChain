from __future__ import annotations

import logging
import os
import tempfile
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict
from urllib.parse import quote

import httpx
from cryptography.hazmat.primitives import serialization as crypto_serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from hierachain.config.serialization import (
    dumps_json,
    loads_json,
    require_json_int,
    require_json_object,
    require_json_string,
)
from hierachain.core.cryptographic import KeyPair, verify_signature

if TYPE_CHECKING:
    from hierachain.core.block import Block

logger = logging.getLogger(__name__)

ANCHOR_DOMAIN = "HRC-REMOTE-ANCHOR-V1"


class AnchorReceipt(TypedDict):
    main_chain_name: str
    sub_chain: str
    device_id: str
    block_index: int
    proof_id: str
    proof_hash: str
    status: str


class RemoteAnchorError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code: int | None = status_code


def anchor_signature_message(unsigned: Mapping[str, object]) -> bytes:
    digest = sha256(dumps_json(dict(unsigned), sort_keys=True).encode("utf-8")).hexdigest()
    return f"{ANCHOR_DOMAIN}|{digest}".encode("utf-8")


def build_anchor_envelope(
    *,
    device_id: str,
    sub_chain: str,
    domain_type: str,
    block: Block,
    metadata: Mapping[str, object],
    signing_keypair: KeyPair,
    zk_proof: bytes | None = None,
) -> dict[str, object]:
    unsigned: dict[str, object] = {
        "device_id": device_id,
        "sub_chain": sub_chain,
        "domain_type": domain_type,
        "block_index": block.index,
        "proof_hash": block.hash,
        "merkle_root": block.merkle_root,
        "metadata": dict(metadata),
        "block": {key: value for key, value in block.to_dict().items() if key != "events"},
        "zk_proof_hex": zk_proof.hex() if zk_proof is not None else None,
    }
    return {**unsigned, "signature": signing_keypair.sign(anchor_signature_message(unsigned))}


def _public_key_hex(public_key_pem: bytes) -> str:
    loaded = crypto_serialization.load_pem_public_key(public_key_pem)
    if not isinstance(loaded, Ed25519PublicKey):
        raise ValueError("Trusted public key is not Ed25519")
    return loaded.public_bytes(
        encoding=crypto_serialization.Encoding.Raw,
        format=crypto_serialization.PublicFormat.Raw,
    ).hex()


def verify_anchor_signature(envelope: Mapping[str, object], public_key_pem: bytes) -> bool:
    signature = envelope.get("signature")
    if not isinstance(signature, str) or not signature:
        return False
    unsigned = {key: value for key, value in envelope.items() if key != "signature"}
    try:
        public_key_hex = _public_key_hex(public_key_pem)
    except (TypeError, ValueError):
        return False
    return verify_signature(public_key_hex, anchor_signature_message(unsigned), signature)


def _valid_chain_name(chain_name: str) -> bool:
    return bool(chain_name) and "/" not in chain_name and "\\" not in chain_name and chain_name not in {".", ".."}


def anchor_receipt_path(chain_name: str) -> Path:
    return Path.cwd() / "data" / chain_name / "remote_anchor_receipt.json"


def save_anchor_receipt(chain_name: str, receipt: AnchorReceipt) -> None:
    if not _valid_chain_name(chain_name):
        raise ValueError("Invalid chain name for anchor receipt")
    path = anchor_receipt_path(chain_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(dumps_json(receipt, sort_keys=True).encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise
    dir_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def load_anchor_receipt(chain_name: str) -> AnchorReceipt | None:
    if not _valid_chain_name(chain_name):
        return None
    try:
        payload = require_json_object(loads_json(anchor_receipt_path(chain_name).read_bytes()))
        return AnchorReceipt(
            main_chain_name=require_json_string(payload.get("main_chain_name")),
            sub_chain=require_json_string(payload.get("sub_chain")),
            device_id=require_json_string(payload.get("device_id")),
            block_index=require_json_int(payload.get("block_index")),
            proof_id=require_json_string(payload.get("proof_id")),
            proof_hash=require_json_string(payload.get("proof_hash")),
            status=require_json_string(payload.get("status")),
        )
    except (OSError, TypeError, ValueError):
        return None


def _parse_receipt(response: httpx.Response) -> AnchorReceipt:
    try:
        value: object = response.json()
    except ValueError as exc:
        raise RemoteAnchorError("Malformed remote anchor receipt") from exc
    if not isinstance(value, dict):
        raise RemoteAnchorError("Malformed remote anchor receipt")
    try:
        typed: dict[str, object] = {str(key): item for key, item in value.items()}
        return AnchorReceipt(
            main_chain_name=require_json_string(typed.get("main_chain_name")),
            sub_chain=require_json_string(typed.get("sub_chain")),
            device_id=require_json_string(typed.get("device_id")),
            block_index=require_json_int(typed.get("block_index")),
            proof_id=require_json_string(typed.get("proof_id")),
            proof_hash=require_json_string(typed.get("proof_hash")),
            status=require_json_string(typed.get("status")),
        )
    except (TypeError, ValueError) as exc:
        raise RemoteAnchorError("Malformed remote anchor receipt") from exc


class RemoteMainChainClient:
    def __init__(
        self,
        base_url: str,
        api_key: str | None = None,
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url: str = base_url.rstrip("/")
        self.api_key: str | None = api_key if api_key else None
        self.timeout: float = timeout
        self._transport: httpx.BaseTransport | None = transport

    def _request(
        self, method: str, path: str, payload: dict[str, object] | None
    ) -> httpx.Response:
        headers: dict[str, str] = {}
        if self.api_key is not None:
            headers["X-API-Key"] = self.api_key
        with httpx.Client(
            base_url=self.base_url,
            timeout=self.timeout,
            transport=self._transport,
            headers=headers,
        ) as client:
            return client.request(method, path, json=payload)

    def submit_anchor(self, envelope: Mapping[str, object]) -> AnchorReceipt:
        try:
            response = self._request(
                "POST", "/internal/mainchain/anchors", {str(key): value for key, value in envelope.items()}
            )
        except httpx.RequestError as exc:
            raise RemoteAnchorError(f"Remote main chain unreachable: {exc}") from exc
        if response.status_code != 200:
            raise RemoteAnchorError(_error_detail(response), response.status_code)
        return _parse_receipt(response)

    def fetch_latest(self, sub_chain: str) -> AnchorReceipt | None:
        path = f"/internal/mainchain/anchors/{quote(sub_chain, safe='')}/latest"
        try:
            response = self._request("GET", path, None)
        except httpx.RequestError as exc:
            raise RemoteAnchorError(f"Remote main chain unreachable: {exc}") from exc
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise RemoteAnchorError(_error_detail(response), response.status_code)
        return _parse_receipt(response)


def _error_detail(response: httpx.Response) -> str:
    try:
        payload: object = response.json()
    except ValueError:
        return f"HTTP {response.status_code}"
    if isinstance(payload, dict):
        detail = payload.get("detail")
        if isinstance(detail, str) and detail:
            return detail
    return f"HTTP {response.status_code}"
