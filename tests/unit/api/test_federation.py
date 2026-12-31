import threading
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response

from hierachain.api.business.router import business_router
from hierachain.api.ledger.depds import get_hierarchy_manager
from hierachain.api.ledger.router import ledger_router
from hierachain.config.settings import settings
from hierachain.core.cryptographic import KeyPair
from hierachain.hierarchical.federation import Federation
from hierachain.hierarchical.federation_records import Grant, Publication, SignedFederationRecord, receipt_message
from hierachain.hierarchical.hierarchy_manager import HierarchyManager
from hierachain.sdk import FederatedCopy, HieraChainAPIError, HieraChainClient, ServiceUnavailableError
from hierachain.security.key_manager import KeyManager
from hierachain.security.verify.api_key_verifier import APIKeyVerifier

ROOT = "/api/business/federation"
_FIXED_SNAPSHOT_TIME = 1_700_000_000
ARTIFACT = b"encrypted test artifact"
DIGEST = sha256(ARTIFACT).hexdigest()


@dataclass
class Harness:
    manager: HierarchyManager
    client: TestClient
    org_keys: dict[str, dict[str, str]]
    b_signing_key: KeyPair
    now: int
    publication: SignedFederationRecord

    def grant(
        self, org: str = "hospital-b", operations: tuple[str, ...] = ("view", "import"),
        expires_at: int | None = None,
    ) -> tuple[UUID, SignedFederationRecord]:
        grant_id = uuid4()
        publication = self.publication.record.payload
        assert isinstance(publication, Publication)
        result = self.client.post(f"{ROOT}/grants", headers=self.org_keys["issuer"], json={
            "grant_id": str(grant_id),
            "publication_id": str(publication.publication_id),
            "recipient_org": org,
            "recipient_public_key": self.b_signing_key.public_key,
            "operations": operations,
            "expires_at": self.now + 3600 if expires_at is None else expires_at,
        })
        assert result.status_code == 200, result.text
        return grant_id, SignedFederationRecord.model_validate(result.json())

    def authorize(self, grant_id: UUID, who: str = "b", operation: str = "view", digest: str = DIGEST) -> Response:
        return self.client.post(f"{ROOT}/grants/{grant_id}/authorize", headers=self.org_keys[who], json={
            "operation": operation, "artifact_digest": digest, "challenge": str(uuid4()),
        })


@pytest.fixture
def harness(isolated_chain_storage: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[Harness]:
    monkeypatch.setattr(settings, "FEDERATION_CHANNEL", "issuer-federation")
    manager = HierarchyManager()
    try:
        for org, admin in (("hospital-a", "issuer"), ("hospital-b", "b"), ("hospital-c", "c")):
            manager.create_organization(org, org, [admin])
        manager.create_channel("issuer-federation", ["hospital-a"], {"block_size": 1})
        assert manager.create_sub_chain("clinical", "generic")
        assert manager.assign_organization_to_chain("hospital-a", "clinical", permissions=["write"])
        key_manager = KeyManager()
        org_keys = {
            user_id: {"X-API-Key": key_manager.create_key(user_id, permissions=[permission])}
            for user_id, permission in (("issuer", "federation:manage"), ("b", "federation:access"),
                                        ("c", "federation:access"), ("outsider", "federation:manage"))
        }
        verifier = APIKeyVerifier({"enabled": True, "key_location": "header", "key_name": "x-api-key"})
        verifier.key_manager = key_manager
        app = FastAPI()
        app.state.auth_verifier = verifier
        app.include_router(business_router)
        app.include_router(ledger_router)
        app.dependency_overrides[get_hierarchy_manager] = lambda: manager
        snapshot_time = [_FIXED_SNAPSHOT_TIME]
        manager.federation = Federation(manager, lambda: snapshot_time[0])
        with TestClient(app) as client:
            response = client.post(f"{ROOT}/publications", headers=org_keys["issuer"], json={
                "publication_id": str(uuid4()), "chain_name": "clinical", "block_index": 0,
                "artifact_digest": DIGEST,
            })
            assert response.status_code == 200, response.text
            yield Harness(
                manager, client, org_keys, KeyPair.generate(), snapshot_time[0],
                SignedFederationRecord.model_validate(response.json()),
            )
    finally:
        manager.close()


def test_copies_keep_original_issuer_scope_and_expiry(harness: Harness) -> None:
    grant_id, grant = harness.grant(operations=("view",), expires_at=harness.now + 1)
    public_key = harness.manager.node_identity.signing_public_key
    original = FederatedCopy(publication=harness.publication, grant=grant)
    copied = FederatedCopy.model_validate_json(original.model_dump_json())
    assert copied.prepare_use("view", ARTIFACT, public_key)[0] == grant_id
    with pytest.raises(PermissionError, match="trusted issuer"):
        copied.prepare_use("view", ARTIFACT, KeyPair.generate().public_key)
    with pytest.raises(PermissionError, match="signed grant"):
        copied.prepare_use("view", b"changed artifact", public_key)
    assert harness.authorize(grant_id).status_code == 200
    assert harness.authorize(grant_id, "c").status_code == 404
    assert harness.authorize(grant_id, operation="import").status_code == 403
    assert harness.authorize(grant_id, digest="0" * 64).status_code == 403
    assert harness.client.get(
        "/api/ledger/chains/clinical/blocks", headers=harness.org_keys["b"],
    ).status_code == 403
    harness.manager.federation = Federation(harness.manager, lambda: harness.now + 1)
    expired = harness.client.get(f"{ROOT}/grants/{grant_id}", headers=harness.org_keys["b"])
    assert expired.json()["status"] == "expired"
    assert harness.authorize(grant_id).status_code == 409


def test_offline_copy_revocation_and_late_receipts(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    grant_id, grant = harness.grant()
    peer_grant_id, _ = harness.grant(org="hospital-c")
    copy = FederatedCopy(publication=harness.publication, grant=grant)
    public_key = harness.manager.node_identity.signing_public_key
    sdk = HieraChainClient()
    online: bool = True
    replay_response: bool = False
    earlier_response: dict[str, object] = {}

    def request(method: str, path: str, *, data: dict[str, object]) -> dict[str, object]:
        if not online:
            raise ServiceUnavailableError("issuer offline", status_code=503)
        if replay_response:
            return earlier_response
        result = harness.client.request(method, path, json=data, headers=harness.org_keys["b"])
        if result.status_code != 200:
            raise HieraChainAPIError("authorization denied", status_code=result.status_code)
        earlier_response.update(result.json())
        return result.json()

    monkeypatch.setattr(sdk, "_request", request)
    sdk.authorize_federated_copy(copy, "import", ARTIFACT, public_key)
    replay_response = True
    with pytest.raises(PermissionError, match="this use"):
        sdk.authorize_federated_copy(copy, "import", ARTIFACT, public_key)
    replay_response = False
    online = False
    local_copy = bytes(bytearray(ARTIFACT))
    with pytest.raises(ServiceUnavailableError):
        sdk.authorize_federated_copy(copy, "import", local_copy, public_key)

    granted = grant.record.payload
    assert isinstance(granted, Grant)
    withdrawal_spec = {"target": "publication", "target_id": str(granted.publication_id)}
    withdrawal = harness.client.post(f"{ROOT}/revocations", json=withdrawal_spec, headers=harness.org_keys["issuer"])
    assert withdrawal.status_code == 200, withdrawal.text
    signed_withdrawal = SignedFederationRecord.model_validate(withdrawal.json())
    online = True
    with pytest.raises(HieraChainAPIError) as denied:
        sdk.authorize_federated_copy(copy, "import", local_copy, public_key)
    assert denied.value.status_code == 409
    assert harness.authorize(peer_grant_id, "c").status_code == 409
    assert sha256(local_copy).hexdigest() == DIGEST
    new_grant = {
        **granted.model_dump(mode="json", exclude={"action"}),
        "grant_id": str(uuid4()),
    }
    assert harness.client.post(
        f"{ROOT}/grants", json=new_grant, headers=harness.org_keys["issuer"],
    ).status_code == 409

    for kind, reference in (("received", grant.digest()), ("revocation_received", signed_withdrawal.digest())):
        receipt = {
            "kind": kind, "reference": reference,
            "signature": harness.b_signing_key.sign(receipt_message(grant, kind, reference)),
        }
        path = f"{ROOT}/grants/{grant_id}/receipts"
        accepted = harness.client.post(path, json=receipt, headers=harness.org_keys["b"])
        assert accepted.status_code == 200, accepted.text
        retried = harness.client.post(path, json=receipt, headers=harness.org_keys["b"])
        assert retried.json() == accepted.json()

    status = harness.client.get(f"{ROOT}/grants/{grant_id}", headers=harness.org_keys["b"])
    assert status.headers["cache-control"] == "no-store"
    assert status.json()["status"] == "withdrawn"
    assert len(status.json()["receipts"]) == 2
    assert harness.authorize(grant_id).status_code == 409
    sdk.close()


def test_grant_revocation_is_issuer_owned_and_durable(harness: Harness) -> None:
    grant_id, grant = harness.grant()
    other_id, _ = harness.grant(org="hospital-c")
    spec = {"target": "grant", "target_id": str(grant_id)}
    assert harness.client.post(f"{ROOT}/revocations", json=spec, headers=harness.org_keys["b"]).status_code == 403
    assert harness.client.post(
        f"{ROOT}/revocations", json=spec, headers=harness.org_keys["outsider"],
    ).status_code == 403
    channel = harness.manager.get_channel("issuer-federation")
    assert channel is not None
    channel.configuration.update(block_size=100, batch_timeout=threading.TIMEOUT_MAX)
    result = harness.client.post(f"{ROOT}/revocations", json=spec, headers=harness.org_keys["issuer"])
    assert result.status_code == 200
    assert len(channel.ledger.current_block_events) == 1
    assert harness.authorize(grant_id).status_code == 409
    assert harness.authorize(other_id, "c").status_code == 200
    assert not channel.submit_event(
        {"entity_id": "forged", "event": "federation_control"}, "hospital-a", submitter_user_id="issuer",
    )

    receipt = {"kind": "received", "reference": grant.digest(), "signature": "0" * 128}
    assert harness.client.post(
        f"{ROOT}/grants/{grant_id}/receipts", json=receipt, headers=harness.org_keys["b"],
    ).status_code == 403
    harness.manager.close()
    restored = HierarchyManager()
    try:
        assert restored.federation.status(grant_id, "b").status == "revoked"
    finally:
        restored.close()
