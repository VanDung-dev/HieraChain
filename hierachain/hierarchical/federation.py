from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol
from uuid import UUID

from hierachain.config.serialization import dumps_canonical_json
from hierachain.consensus.proof_of_authority import ProofOfAuthority
from hierachain.core.block_verifier import get_block_verifier
from hierachain.core.cryptographic import verify_signature
from hierachain.hierarchical.federation_records import (
    FEDERATION_EVENT,
    AccessStatus,
    FederationRecord,
    FederationStatus,
    Grant,
    GrantSpec,
    Publication,
    PublicationSpec,
    Receipt,
    ReceiptSpec,
    Revocation,
    SignedFederationRecord,
    SignedUseDecision,
    UseDecision,
    UseRequest,
    receipt_message,
)
from hierachain.hierarchical.multi_org import _organization_member_role

if TYPE_CHECKING:
    from hierachain.hierarchical.channel import Channel
    from hierachain.hierarchical.channel.ledger import ChannelLedger


class _HierarchyManagerView(Protocol):
    federation_channel: str
    storage: object | None
    _closed: bool
    organizations: dict[str, object]
    chain_access: dict[str, dict[str, list[str]]]
    _registry_lock: object

    def get_channel(self, channel_id: str) -> Channel | None:
        ...

    def get_sub_chain(self, name: str) -> object | None:
        ...


class FederationConflict(ValueError):
    pass


class FederationUnavailable(RuntimeError):
    pass


class _FederationState:
    def __init__(self) -> None:
        self.publications: dict[UUID, SignedFederationRecord] = {}
        self.artifacts: set[tuple[str, str, str]] = set()
        self.grants: dict[UUID, SignedFederationRecord] = {}
        self.revocations: dict[tuple[str, UUID], SignedFederationRecord] = {}
        self.receipts: dict[UUID, dict[tuple[str, str], SignedFederationRecord]] = {}
        self.index: int = 0
        self.head: str | None = None
        self.last_recorded_at: int = 0

    @staticmethod
    def artifact(publication: Publication) -> tuple[str, str, str]:
        return publication.chain_name, publication.block_hash, publication.artifact_digest

    def status(self, grant_id: UUID, now: float) -> FederationStatus:
        grant = self.grants[grant_id]
        details = grant.record.payload
        assert isinstance(details, Grant)
        withdrawal = self.revocations.get(("publication", details.publication_id))
        revocation = self.revocations.get(("grant", grant_id))
        status: AccessStatus = "active"
        if withdrawal is not None:
            status = "withdrawn"
        elif revocation is not None:
            status = "revoked"
        elif now >= details.expires_at:
            status = "expired"
        elif now < self.last_recorded_at:
            raise FederationUnavailable("Issuer clock is behind federation history")
        return FederationStatus(
            status=status, publication=self.publications[details.publication_id], grant=grant,
            revocation=withdrawal or revocation, receipts=tuple(self.receipts.get(grant_id, {}).values()),
        )

    def check_receipt(self, receipt: Receipt) -> None:
        grant = self.grants[receipt.grant_id]
        details = grant.record.payload
        assert isinstance(details, Grant)
        if receipt.kind == "received":
            if "import" not in details.operations or receipt.reference != grant.digest():
                raise FederationConflict("Receipt does not identify an import grant")
        else:
            revocations = (
                self.revocations.get(("grant", receipt.grant_id)),
                self.revocations.get(("publication", details.publication_id)),
            )
            if not any(record is not None and record.digest() == receipt.reference for record in revocations):
                raise FederationConflict("Receipt does not identify a revocation for this grant")
        if not verify_signature(
            details.recipient_public_key, receipt_message(grant, receipt.kind, receipt.reference), receipt.signature,
        ):
            raise PermissionError("Invalid recipient receipt signature")

    def add(self, signed: SignedFederationRecord) -> None:
        record = signed.record
        if record.index != self.index or record.previous != self.head or record.recorded_at < self.last_recorded_at:
            raise FederationUnavailable("Discontinuous federation history")
        payload = record.payload
        if isinstance(payload, Publication):
            artifact = self.artifact(payload)
            if payload.publication_id in self.publications or artifact in self.artifacts:
                raise FederationConflict("Duplicate federation publication")
            self.publications[payload.publication_id] = signed
            self.artifacts.add(artifact)
        elif isinstance(payload, Grant):
            if (
                payload.grant_id in self.grants or payload.publication_id not in self.publications
                or ("publication", payload.publication_id) in self.revocations
                or payload.recipient_org == record.issuer_org
                or payload.expires_at <= record.recorded_at
                or tuple(sorted(set(payload.operations))) != payload.operations
            ):
                raise FederationConflict("Invalid federation grant")
            self.grants[payload.grant_id] = signed
        elif isinstance(payload, Revocation):
            records = self.grants if payload.target == "grant" else self.publications
            key = (payload.target, payload.target_id)
            if payload.target_id not in records or key in self.revocations:
                raise FederationConflict("Invalid federation revocation")
            self.revocations[key] = signed
        else:
            self.check_receipt(payload)
            receipts = self.receipts.setdefault(payload.grant_id, {})
            receipt_key = (payload.kind, payload.reference)
            if receipt_key in receipts:
                raise FederationConflict("Duplicate federation receipt")
            receipts[receipt_key] = signed
        self.index += 1
        self.head = signed.digest()
        self.last_recorded_at = record.recorded_at


@dataclass(frozen=True)
class _FederationCache:
    ledger: ChannelLedger
    issuer_org: str
    sequence: int
    blocks: int
    pending: int
    state: _FederationState


class Federation:
    def __init__(self, manager: _HierarchyManagerView, clock: Callable[[], float] = time.time) -> None:
        self._manager: _HierarchyManagerView = manager
        self._clock: Callable[[], float] = clock
        self._cache: _FederationCache | None = None

    def _load(self) -> tuple[Channel, str, _FederationState]:
        manager = self._manager
        if not manager.federation_channel or manager.storage is None or manager._closed:
            raise FederationUnavailable("Federation requires a configured durable issuer channel")
        try:
            channel = manager.get_channel(manager.federation_channel)
            issuer_org = channel.sole_organization_id() if channel is not None else None
            if channel is None or issuer_org is None:
                raise FederationUnavailable("Federation channel must have exactly one issuer organization")
            ledger = channel.federated_ledger()
            with channel.ledger_lock():
                if ledger.storage_identity() is not manager.storage:
                    raise FederationUnavailable("Federation issuer channel has no durable ledger")
                sequence = ledger.federation_sequence()
                cache = self._cache
                if cache is not None and cache.ledger is ledger and cache.issuer_org == issuer_org:
                    if cache.sequence == sequence:
                        return channel, issuer_org, cache.state
                    if cache.sequence > sequence:
                        raise FederationUnavailable("Federation ledger sequence moved backwards")
                    state, start, skip = cache.state, cache.blocks, cache.pending
                else:
                    state, start, skip = _FederationState(), 0, 0
                self._cache = None
                for events in ledger.federation_block_events(start, skip):
                    self._replay(state, channel, issuer_org, events)
                self._replay(state, channel, issuer_org, ledger.federation_pending_events(skip))
                self._remember(ledger, issuer_org, state)
                return channel, issuer_org, state
        except FederationUnavailable:
            raise
        except Exception as exc:
            raise FederationUnavailable("Issuer federation state is unavailable") from exc

    def _remember(self, ledger: ChannelLedger, issuer_org: str, state: _FederationState) -> None:
        self._cache = _FederationCache(
            ledger, issuer_org, ledger.federation_sequence(), ledger.block_count(),
            ledger.pending_event_count(), state,
        )

    @staticmethod
    def _replay(state: _FederationState, channel: Channel, issuer_org: str, events: list[dict[str, object]]) -> None:
        identity = channel.federated_ledger().node_identity
        for event in events:
            if event.get("event") != FEDERATION_EVENT:
                continue
            signed = SignedFederationRecord.model_validate(event.get("details"))
            record = signed.record
            if (
                record.issuer_node != identity.node_id or record.issuer_org != issuer_org
                or record.channel_id != channel.channel_id or not signed.verify(identity.signing_public_key)
            ):
                raise FederationUnavailable("Federation history contains an untrusted record")
            state.add(signed)

    def _append(
        self, state: _FederationState, channel: Channel, issuer_org: str,
        payload: Publication | Grant | Revocation | Receipt, now: int,
    ) -> SignedFederationRecord:
        if now < state.last_recorded_at:
            raise FederationUnavailable("Issuer clock is behind federation history")
        identity = channel.federated_ledger().node_identity
        record = FederationRecord(
            issuer_node=identity.node_id, issuer_org=issuer_org, channel_id=channel.channel_id,
            index=state.index, previous=state.head, recorded_at=now, payload=payload,
        )
        signed = SignedFederationRecord(
            record=record,
            signature=identity.signing_keypair.sign(dumps_canonical_json(record.model_dump(mode="json"))),
        )
        try:
            if not channel.append_federation_event({
                "entity_id": signed.digest(), "event": FEDERATION_EVENT, "timestamp": float(now),
                "details": signed.model_dump(mode="json"),
            }):
                raise FederationUnavailable("Federation record was not accepted")
            state.add(signed)
        except Exception as exc:
            self._cache = None
            raise FederationUnavailable("Federation record could not be persisted") from exc
        self._remember(channel.federated_ledger(), issuer_org, state)
        return signed

    def _require_issuer(self, issuer_org: str, user_id: str) -> None:
        if _organization_member_role(self._manager.organizations.get(issuer_org), user_id) != "admin":
            raise PermissionError("Federation operation requires an issuer administrator")

    def _require_recipient(self, state: _FederationState, grant_id: UUID, user_id: str) -> None:
        details = state.grants[grant_id].record.payload
        assert isinstance(details, Grant)
        if _organization_member_role(self._manager.organizations.get(details.recipient_org), user_id) is None:
            raise KeyError(grant_id)

    def publish(self, spec: PublicationSpec, user_id: str) -> SignedFederationRecord:
        manager = self._manager
        with manager._registry_lock:
            channel, issuer_org, state = self._load()
            self._require_issuer(issuer_org, user_id)
            permissions = manager.chain_access.get(spec.chain_name, {}).get(issuer_org, [])
            if "write" not in permissions:
                raise PermissionError("Issuer needs an explicit write assignment for the source chain")
            chain = manager.get_sub_chain(spec.chain_name)
            if chain is None or not isinstance(chain.consensus, ProofOfAuthority):
                raise FederationConflict("Publication requires a PoA source SubChain")
            with chain.lock:
                if spec.block_index >= len(chain.chain):
                    raise KeyError(spec.block_index)
                block = chain.chain[spec.block_index]
                previous = chain.chain[spec.block_index - 1] if spec.block_index else None
                public_key = chain.trusted_public_keys.get(block.creator_id)
                if block.index != spec.block_index or public_key is None or not get_block_verifier().verify_block(
                    block, previous, public_key,
                ).is_valid:
                    raise FederationConflict("Source block cannot be verified")
                publication = Publication(**spec.model_dump(), block_hash=block.hash)
            previous_record = state.publications.get(spec.publication_id)
            if previous_record is not None and previous_record.record.payload == publication:
                return previous_record
            if previous_record is not None or state.artifact(publication) in state.artifacts:
                raise FederationConflict("Publication already identifies an immutable version")
            return self._append(state, channel, issuer_org, publication, int(self._clock()))

    def grant(self, spec: GrantSpec, user_id: str) -> SignedFederationRecord:
        with self._manager._registry_lock:
            channel, issuer_org, state = self._load()
            self._require_issuer(issuer_org, user_id)
            if spec.publication_id not in state.publications or spec.recipient_org not in self._manager.organizations:
                raise KeyError(spec.publication_id)
            grant = Grant(**(spec.model_dump() | {"operations": tuple(sorted(set(spec.operations)))}))
            previous = state.grants.get(spec.grant_id)
            if previous is not None and previous.record.payload == grant:
                return previous
            now = int(self._clock())
            if (
                previous is not None or spec.recipient_org == issuer_org or now >= spec.expires_at
                or ("publication", spec.publication_id) in state.revocations
            ):
                raise FederationConflict("Cannot issue this grant")
            return self._append(state, channel, issuer_org, grant, now)

    def revoke(self, revocation: Revocation, user_id: str) -> SignedFederationRecord:
        with self._manager._registry_lock:
            channel, issuer_org, state = self._load()
            self._require_issuer(issuer_org, user_id)
            records = state.grants if revocation.target == "grant" else state.publications
            if revocation.target_id not in records:
                raise KeyError(revocation.target_id)
            previous = state.revocations.get((revocation.target, revocation.target_id))
            return previous or self._append(state, channel, issuer_org, revocation, int(self._clock()))

    def status(self, grant_id: UUID, user_id: str, *, as_issuer: bool = False) -> FederationStatus:
        with self._manager._registry_lock:
            _, issuer_org, state = self._load()
            if as_issuer:
                self._require_issuer(issuer_org, user_id)
            else:
                self._require_recipient(state, grant_id, user_id)
            return state.status(grant_id, self._clock())

    def authorize(self, grant_id: UUID, request: UseRequest, user_id: str) -> SignedUseDecision:
        with self._manager._registry_lock:
            channel, _, state = self._load()
            self._require_recipient(state, grant_id, user_id)
            outcome = state.status(grant_id, self._clock())
            grant = outcome.grant.record.payload
            publication = outcome.publication.record.payload
            assert isinstance(grant, Grant) and isinstance(publication, Publication)
            if outcome.status != "active":
                raise FederationConflict(outcome.status)
            if request.operation not in grant.operations or request.artifact_digest != publication.artifact_digest:
                raise PermissionError("Operation or artifact is outside the signed grant")
            decision = UseDecision(
                grant=outcome.grant.digest(),
                publication=outcome.publication.digest(),
                request=request,
            )
            signature = channel.ledger.node_identity.signing_keypair.sign(
                dumps_canonical_json(decision.model_dump(mode="json")),
            )
            return SignedUseDecision(decision=decision, signature=signature)

    def acknowledge(self, grant_id: UUID, spec: ReceiptSpec, user_id: str) -> SignedFederationRecord:
        with self._manager._registry_lock:
            channel, issuer_org, state = self._load()
            self._require_recipient(state, grant_id, user_id)
            receipt = Receipt(**spec.model_dump(), grant_id=grant_id)
            state.check_receipt(receipt)
            previous = state.receipts.get(grant_id, {}).get((receipt.kind, receipt.reference))
            return previous or self._append(state, channel, issuer_org, receipt, int(self._clock()))
