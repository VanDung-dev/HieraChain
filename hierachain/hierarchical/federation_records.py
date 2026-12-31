from __future__ import annotations

from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from hierachain.config.serialization import dumps_canonical_json
from hierachain.core.cryptographic import verify_signature

FEDERATION_EVENT = "federation_control"

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Signature = Annotated[str, Field(pattern=r"^[0-9a-f]{128}$")]
Operation = Literal["view", "import"]
ReceiptKind = Literal["received", "revocation_received"]
AccessStatus = Literal["active", "expired", "revoked", "withdrawn"]


class FederationModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PublicationSpec(FederationModel):
    publication_id: UUID
    chain_name: Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")]
    block_index: Annotated[StrictInt, Field(ge=0)]
    artifact_digest: Digest


class GrantSpec(FederationModel):
    grant_id: UUID
    publication_id: UUID
    recipient_org: Annotated[str, Field(min_length=1, max_length=128)]
    recipient_public_key: Digest
    operations: Annotated[tuple[Operation, ...], Field(min_length=1, max_length=2)]
    expires_at: Annotated[StrictInt, Field(gt=0, le=253402300799)]


class Publication(PublicationSpec):
    action: Literal["publish"] = "publish"
    block_hash: Digest


class Grant(GrantSpec):
    action: Literal["grant"] = "grant"


class Revocation(FederationModel):
    action: Literal["revoke"] = "revoke"
    target: Literal["grant", "publication"]
    target_id: UUID


class ReceiptSpec(FederationModel):
    kind: ReceiptKind
    reference: Digest
    signature: Signature


class Receipt(ReceiptSpec):
    action: Literal["receipt"] = "receipt"
    grant_id: UUID


class FederationRecord(FederationModel):
    protocol: Literal["hierachain/federation/v1"] = "hierachain/federation/v1"
    issuer_node: str
    issuer_org: str
    channel_id: str
    index: Annotated[StrictInt, Field(ge=0)]
    previous: Digest | None
    recorded_at: Annotated[StrictInt, Field(ge=0)]
    payload: Annotated[Publication | Grant | Revocation | Receipt, Field(discriminator="action")]


class SignedFederationRecord(FederationModel):
    record: FederationRecord
    signature: Signature

    def digest(self) -> str:
        return sha256(dumps_canonical_json(self.model_dump(mode="json"))).hexdigest()

    def verify(self, issuer_public_key: str) -> bool:
        return verify_signature(
            issuer_public_key, dumps_canonical_json(self.record.model_dump(mode="json")), self.signature,
        )


def receipt_message(
    grant: SignedFederationRecord, kind: ReceiptKind, reference: str,
) -> bytes:
    return dumps_canonical_json({
        "protocol": "hierachain/federation/receipt/v1",
        "grant": grant.digest(),
        "kind": kind,
        "reference": reference,
    })


class FederationStatus(FederationModel):
    status: AccessStatus
    publication: SignedFederationRecord
    grant: SignedFederationRecord
    revocation: SignedFederationRecord | None
    receipts: tuple[SignedFederationRecord, ...]


class UseRequest(FederationModel):
    operation: Operation
    artifact_digest: Digest
    challenge: UUID


class UseDecision(FederationModel):
    protocol: Literal["hierachain/federation/use/v1"] = "hierachain/federation/use/v1"
    grant: Digest
    publication: Digest
    request: UseRequest


class SignedUseDecision(FederationModel):
    decision: UseDecision
    signature: Signature

    def verify(self, issuer_public_key: str) -> bool:
        return verify_signature(
            issuer_public_key, dumps_canonical_json(self.decision.model_dump(mode="json")), self.signature,
        )


class FederatedCopy(FederationModel):
    publication: SignedFederationRecord
    grant: SignedFederationRecord

    def prepare_use(
        self, operation: Operation, encrypted_artifact: bytes, issuer_public_key: str,
    ) -> tuple[UUID, UseRequest]:
        publication, grant = self.publication.record.payload, self.grant.record.payload
        if (
            not isinstance(publication, Publication) or not isinstance(grant, Grant)
            or grant.publication_id != publication.publication_id
            or self.publication.record.issuer_node != self.grant.record.issuer_node
            or self.publication.record.issuer_org != self.grant.record.issuer_org
            or self.publication.record.channel_id != self.grant.record.channel_id
            or not self.publication.verify(issuer_public_key) or not self.grant.verify(issuer_public_key)
        ):
            raise PermissionError("Federated copy does not match the trusted issuer")
        digest = sha256(encrypted_artifact).hexdigest()
        if operation not in grant.operations or digest != publication.artifact_digest:
            raise PermissionError("Operation or artifact is outside the signed grant")
        return grant.grant_id, UseRequest(operation=operation, artifact_digest=digest, challenge=uuid4())

    def verify_use(
        self, signed: SignedUseDecision, request: UseRequest, issuer_public_key: str,
    ) -> None:
        expected = UseDecision(grant=self.grant.digest(), publication=self.publication.digest(), request=request)
        if signed.decision != expected or not signed.verify(issuer_public_key):
            raise PermissionError("Issuer did not authorize this use of the copy")
