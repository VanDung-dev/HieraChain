"""Tests for reading encrypted payloads from IPFS."""

from pathlib import Path

import httpx
import pytest

from hierachain.api.ledger.events import router as events_router
from hierachain.api.storage import endpoint_helpers
from hierachain.api.storage.encryption import AESEncryption, EncryptionError
from hierachain.api.storage.ipfs_client import IPFSClient, IPFSError
from hierachain.config.serialization import dumps_canonical_json
from hierachain.config.settings import settings
from tests.support.api_client import api_session

CID = "QmYwAPJzv5CZsnA625s3Xf2nemtYgPpHdWEz79ojWnPbdG"


def _client(encryption: AESEncryption, store: dict[str, bytes]) -> IPFSClient:
    def respond(request: httpx.Request) -> httpx.Response:
        cid = request.url.params.get("arg", "").removeprefix("/ipfs/")
        if request.url.path == "/api/v0/version":
            return httpx.Response(200, content=b'{"Version": "fake-0.0.0"}')
        if request.url.path == "/api/v0/add":
            assert request.url.params["pin"] == "true"
            store[CID] = request.content.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0]
            return httpx.Response(200, json={"Name": "payload", "Hash": CID})
        if cid not in store:
            return httpx.Response(500)
        return httpx.Response(200, content=store[cid] if request.url.path == "/api/v0/cat" else b"{}")

    client = IPFSClient(encryption_key=encryption.key)
    client._client = httpx.Client(base_url="http://ipfs.test", transport=httpx.MockTransport(respond))
    return client


def test_encryption_round_trip_and_authenticated_metadata() -> None:
    encryption = AESEncryption()
    ciphertext, nonce = encryption.encrypt(b"payload", b"metadata")

    assert ciphertext != b"payload"
    assert encryption.decrypt(ciphertext, nonce, b"metadata") == b"payload"
    with pytest.raises(EncryptionError):
        encryption.decrypt(ciphertext, nonce, b"other metadata")
    with pytest.raises(EncryptionError):
        AESEncryption().decrypt(ciphertext, nonce, b"metadata")


@pytest.mark.parametrize("metadata", [None, {"org": "test-org", "channel": "test-channel"}])
def test_download_decrypts_payload_added_by_another_client(metadata: dict[str, object] | None) -> None:
    encryption = AESEncryption()
    payload = {"event_type": "test_event", "data": {"count": 12345, "nested": [1, 2, 3]}}
    ciphertext, nonce = encryption.encrypt(
        dumps_canonical_json(payload), dumps_canonical_json(metadata) if metadata else None
    )

    with _client(encryption, {CID: ciphertext}) as client:
        assert client.download_json(CID, nonce=nonce.hex(), metadata=metadata) == payload
        assert client.download_bytes(CID, encrypted=False) == ciphertext
        with pytest.raises(EncryptionError):
            client.download_json(CID, nonce=nonce.hex(), metadata={"org": "other"})


def test_download_reports_missing_content_and_invalid_nonce() -> None:
    encryption = AESEncryption()
    ciphertext, _ = encryption.encrypt(b"{}")

    with _client(encryption, {CID: ciphertext}) as client:
        assert client.is_available(CID)
        assert not client.is_available("missing")
        assert client.get_daemon_version() == {"version": "fake-0.0.0"}
        with pytest.raises(IPFSError):
            client.download_bytes("missing", nonce="00" * 12)
        with pytest.raises(IPFSError, match="Nonce is required"):
            client.download_bytes(CID)
        with pytest.raises(IPFSError, match="Invalid nonce length"):
            client.download_bytes(CID, nonce="00")


def test_upload_encrypts_pins_and_reads_back() -> None:
    encryption = AESEncryption()
    store: dict[str, bytes] = {}
    payload = {"batch": "B-7", "readings": [1.5, 2.5]}

    with _client(encryption, store) as client:
        cid, nonce = client.upload_json(payload, {"site": "north"})
        assert cid == CID
        assert b"B-7" not in store[CID]
        assert client.download_json(cid, nonce=nonce, metadata={"site": "north"}) == payload
        with pytest.raises(EncryptionError):
            client.download_json(cid, nonce=nonce)


@pytest.mark.parametrize("reply", [
    httpx.Response(500), httpx.Response(200, content=b"not json"), httpx.Response(200, json={"Name": "payload"}),
])
def test_upload_failure_is_an_ipfs_error(reply: httpx.Response) -> None:
    client = IPFSClient()
    client._client = httpx.Client(base_url="http://ipfs.test", transport=httpx.MockTransport(lambda _request: reply))

    with client, pytest.raises(IPFSError):
        client.upload_json({"batch": "B-7"})


def test_uploaded_payload_can_be_referenced_by_an_event(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(AESEncryption(), {})
    monkeypatch.setattr(endpoint_helpers, "_ipfs_client", client)
    monkeypatch.setattr(settings, "IPFS_ENABLED", True)
    path = "/chains/orders/payloads"
    body = {"details": {"batch": "B-7"}, "metadata": {"site": "north"}}

    with client, api_session(tmp_path, monkeypatch, events_router) as api:
        assert api.manager.register_chain("orders", "generic")
        uploaded = api.call("operator", "POST", path, body)
        assert uploaded.status_code == 201, uploaded.text
        reference = uploaded.json()
        assert reference["details_metadata"] == {"site": "north"}
        event = {"entity_id": "LOT-1", "event_type": "quality_check", **reference}
        assert api.call("operator", "POST", "/chains/orders/events", event).status_code == 200
        assert client.download_json(
            reference["details_cid"], nonce=reference["details_nonce"], metadata=reference["details_metadata"],
        ) == body["details"]

        assert api.call("operator", "POST", "/chains/unknown/payloads", body).status_code == 404
        assert api.call("operator", "POST", path, {"details": {}, "extra": 1}).status_code == 422
        monkeypatch.setattr(client, "_client", httpx.Client(
            base_url="http://ipfs.test", transport=httpx.MockTransport(lambda _request: httpx.Response(500)),
        ))
        assert api.call("operator", "POST", path, body).status_code == 503
        monkeypatch.setattr(settings, "IPFS_ENABLED", False)
        assert api.call("operator", "POST", path, body).status_code == 503
