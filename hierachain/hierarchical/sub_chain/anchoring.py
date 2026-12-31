"""Anchoring of sub-chain blocks on a local or remote Main Chain."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING, TypedDict, cast

from hierachain.adapters.database.contract import LedgerStorage
from hierachain.cluster.cross_level_sync_types import ProofAnchorConflict
from hierachain.consensus import OrderingService
from hierachain.core.block import Block
from hierachain.core.blockchain import Blockchain
from hierachain.core.event_contract import bound_internal_event_id
from hierachain.core.identity_loader import NodeIdentity
from hierachain.core.proof_contract import (
    has_unanchored_events,
    is_proof_acknowledgement,
    proof_acknowledgement_id,
    registration_matches,
)
from hierachain.hierarchical.sub_chain.proof_payload import (
    previous_state_root,
    summary_metadata,
)
from hierachain.network.remote_anchor import (
    RemoteAnchorError,
    RemoteMainChainClient,
    build_anchor_envelope,
    load_anchor_receipt,
    save_anchor_receipt,
)

if TYPE_CHECKING:
    from hierachain.hierarchical.main_chain.base import MainChain

logger = logging.getLogger(__name__)

_RETRY_SECONDS = 5.0


class _ProofAcknowledgementDetails(TypedDict):
    main_chain_name: str
    proof_hash: str
    block_index: int
    submitted_at: float


class ProofAcknowledgement(TypedDict):
    entity_id: str
    event: str
    event_id: str
    details: _ProofAcknowledgementDetails


def _finite_number(value: object) -> float | None:
    """Return numeric metadata as a float, without accepting booleans or overflow."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


class AnchoredChain(Blockchain):
    """A chain whose blocks are proven on a Main Chain and that records each proof locally."""

    __slots__ = (
        '_next_auto_proof_attempt',
        '_next_proof_acknowledgement_attempt',
        '_pending_proof_acknowledgements',
        'auto_proof_submission',
        'completed_operations',
        'domain_type',
        'last_proof_block_index',
        'last_proof_submission',
        'main_chain_connection',
        'ordering_service',
        'proof_submission_interval',
    )
    ordering_service: OrderingService

    def __init__(
        self,
        name: str,
        domain_type: str,
        node_identity: NodeIdentity | None = None,
        trusted_public_keys: dict[str, bytes] | None = None,
    ) -> None:
        super().__init__(name, node_identity=node_identity, trusted_public_keys=trusted_public_keys)
        self.domain_type: str = domain_type
        self.completed_operations: int = 0
        self.main_chain_connection: object = None
        self.auto_proof_submission: bool = False
        self.proof_submission_interval: float = 60.0
        self.last_proof_submission: float = time.time()
        self.last_proof_block_index: int = 0
        self._next_auto_proof_attempt: float = 0.0
        self._next_proof_acknowledgement_attempt: float = 0.0
        self._pending_proof_acknowledgements: dict[str, ProofAcknowledgement] = {}

    def add_event(self, event: Mapping[str, object], *, internal: bool = False) -> str:
        raise NotImplementedError

    def configure_proof_submission(self, interval: int, auto: bool) -> None:
        if interval < 0 or not isinstance(auto, bool):
            raise ValueError("Invalid proof submission configuration")
        self.proof_submission_interval = interval
        self.auto_proof_submission = auto

    def connect_to_main_chain(self, main_chain: MainChain) -> bool:
        """Connect a Sub-Chain to the Main Chain."""
        previous_connection = self.main_chain_connection
        try:
            registration = self._ensure_registered(main_chain)
            if registration is None:
                return False
            self._restore_proof_schedule(main_chain)
            self._restore_proof_acknowledgements(main_chain)
            self.main_chain_connection = main_chain
            if self._record_connection(main_chain.name, registration):
                return True
        except (AttributeError, TypeError, ValueError, RuntimeError, OSError, OverflowError):
            logger.exception("Could not connect %s to its Main Chain", self.name)
        self.main_chain_connection = previous_connection
        return False

    def rollback_main_chain_connection(self, main_chain: object, previous: object) -> None:
        if self.main_chain_connection is main_chain:
            self.main_chain_connection = previous

    def _ensure_registered(self, main_chain: MainChain) -> Mapping[str, object] | None:
        name = self.name
        if not main_chain.is_sub_chain_registered(name):
            # A concurrent registration may win here. The stored one is reused
            # only when its signed domain identity agrees with this child.
            main_chain.register_sub_chain(name, {
                "domain_type": self.domain_type,
                "sub_chain_name": name,
                "connected_at": time.time(),
                "capabilities": ["domain_operations", "proof_submission"],
                "public_key": self.node_identity.signing_public_key,
            })
        registration = main_chain.sub_chain_registration(name)
        return registration if registration_matches(registration, name, self.domain_type) else None

    def _record_connection(self, main_name: str, registration: Mapping[str, object]) -> bool:
        if self._has_connection_event(main_name):
            return True
        registered_at = _finite_number(registration.get("connected_at")) or 0.0
        try:
            self.add_event({
                "entity_id": self.name,
                "event": "main_chain_connection",
                "event_id": bound_internal_event_id(f"main-connection:{self.name}:{main_name}"),
                "timestamp": registered_at,
                "details": {
                    "main_chain_name": main_name,
                    "connected_at": registered_at,
                    "status": "connected",
                },
            }, internal=True)
        except Exception:
            # An append can fail after its journal frame became durable.
            # Treat that exact durable event as accepted; its stable ID
            # makes a later retry content-safe.
            if not self._has_connection_event(main_name):
                logger.exception("Could not record the Main Chain connection of %s", self.name)
                return False
        return True

    def _has_connection_event(self, main_name: str) -> bool:
        """Find a matching connection event across committed and queued tiers."""
        for event in self._known_events():
            if event.get("event") != "main_chain_connection" or event.get("entity_id") != self.name:
                continue
            details = event.get("details")
            if not isinstance(details, dict) or details.get("main_chain_name", main_name) == main_name:
                return True
        return False

    def _known_events(self) -> Iterator[Mapping[str, object]]:
        for block in self.chain:
            yield from block.to_event_list()
        yield from list(self.pending_events)
        yield from self.ordering_service.recorded_events(self.name)

    def _restore_proof_schedule(self, main_chain: MainChain) -> None:
        """Restore a conservative due/not-due schedule from the durable proof index."""
        receipt = main_chain.latest_proof_receipt(self.name) or {}
        timestamp = _finite_number(receipt.get("timestamp"))
        block_index = receipt.get("latest_block_index")
        if (
            timestamp is not None
            and 0 < timestamp <= time.time()
            and type(block_index) is int
            and 0 <= block_index < len(self.chain)
            and receipt.get("proof_hash") == self.chain[block_index].hash
        ):
            self.last_proof_submission = timestamp
            self.last_proof_block_index = block_index
            return
        # Missing or malformed proof metadata must make the child immediately
        # eligible for a fresh anchor instead of resetting the interval clock.
        self.last_proof_submission = 0.0
        self.last_proof_block_index = -1

    def should_submit_proof(self) -> bool:
        return (
            time.time() - self.last_proof_submission >= self.proof_submission_interval
            and self.get_latest_block().index > self.last_proof_block_index
        )

    def auto_submit_proof_if_needed(self) -> bool:
        with self.lock:
            self._reconcile_proof_acknowledgements(force=False)
            if (
                not self.auto_proof_submission
                or self.main_chain_connection is None
                or not self.should_submit_proof()
            ):
                return False
            main_chain = cast("MainChain", self.main_chain_connection)
            if self._settle_queued_proof(main_chain):
                return True
            now = time.monotonic()
            if now < self._next_auto_proof_attempt or not has_unanchored_events(self, self.last_proof_block_index):
                return False
            submitted: bool = False
            try:
                if main_chain.has_queued_proof(self.name):
                    return False
                submitted = self.submit_proof_to_main(main_chain)
                return submitted
            except ProofAnchorConflict as exc:
                logger.warning("Could not automatically anchor %s: %s", self.name, exc)
                return False
            finally:
                self._next_auto_proof_attempt = 0.0 if submitted else time.monotonic() + _RETRY_SECONDS

    def submit_proof_to_main(
        self, main_chain: MainChain, *, allow_replacement: bool = False,
    ) -> bool:
        """Submit a cryptographic proof to the Main Chain."""
        # The tip check, duplicate check, MainChain append, and durable
        # read-back form one per-SubChain operation. The inherited lock is an
        # RLock because proof submission re-enters normal chain operations.
        with self.lock:
            storage = main_chain.durable_proof_storage()
            if not isinstance(storage, LedgerStorage):
                logger.error("Cannot submit proof without durable MainChain storage")
                return False
            tip = self._anchorable_tip()
            if tip is None:
                return False
            metadata = self._proof_metadata(tip)
            if not main_chain.add_proof(
                sub_chain_name=self.name, proof_hash=tip.hash,
                metadata=metadata, allow_replacement=allow_replacement,
            ):
                return False
            try:
                if not main_chain.persist_proof_anchor(
                    storage, self.name, cast(str, metadata["latest_merkle_root"]), tip.hash
                ):
                    return False
            except Exception:
                logger.exception("Could not verify durable proof for %s", self.name)
                return False
            self._note_anchored(main_chain, tip)
            return True

    def submit_proof_to_remote_mainchain(self, client: RemoteMainChainClient) -> bool:
        """Anchor the latest block proof on a remote Main Chain over HTTP."""
        with self.lock:
            latest_block = self.get_latest_block()
            existing = load_anchor_receipt(self.name)
            if (
                existing is not None
                and existing["block_index"] == latest_block.index
                and existing["proof_hash"] == latest_block.hash
            ):
                self._queue_proof_acknowledgement(existing["main_chain_name"], latest_block)
                self._reconcile_proof_acknowledgements()
                return True

            envelope = self._remote_anchor_envelope()
            if envelope is None:
                return False
            try:
                receipt = client.submit_anchor(envelope)
            except RemoteAnchorError as exc:
                logger.warning(
                    "Remote anchor for %s block %d failed: %s", self.name, latest_block.index, exc,
                )
                return False
            try:
                save_anchor_receipt(self.name, receipt)
            except OSError:
                logger.exception("Could not persist remote anchor receipt for %s", self.name)
                return False

            self.last_proof_submission = time.time()
            self.last_proof_block_index = latest_block.index
            self._queue_proof_acknowledgement(receipt["main_chain_name"], latest_block)
            self._reconcile_proof_acknowledgements()
            return True

    def anchor_to_witness(self, client: RemoteMainChainClient) -> bool:
        with self.lock:
            envelope = self._remote_anchor_envelope()
        if envelope is None:
            return False
        save_anchor_receipt(self.name, client.submit_anchor(envelope))
        return True

    def acknowledge_durable_proof(self, main_chain: MainChain, block: Block) -> None:
        with self.lock:
            self._note_anchored(main_chain, block)

    def _settle_queued_proof(self, main_chain: MainChain) -> bool:
        receipt = main_chain.latest_proof_receipt(self.name) or {}
        index = receipt.get("latest_block_index")
        if (
            type(index) is not int
            or not self.last_proof_block_index < index < len(self.chain)
            or self.chain[index].hash != receipt.get("proof_hash")
        ):
            return False
        self._note_anchored(main_chain, self.chain[index])
        return True

    def _anchorable_tip(self) -> Block | None:
        if len(self.chain) <= 1:
            logger.debug("SubChain %s has only a genesis block; nothing to anchor", self.name)
            return None
        tip = self.get_latest_block()
        if not tip.hash or tip.hash == "0" * 64 or tip.index < 0:
            logger.warning(
                "SubChain %s: cannot anchor block %d, it is not finalized (hash=%s)",
                self.name, tip.index, tip.hash,
            )
            return None
        return tip

    def _proof_metadata(self, tip: Block) -> dict[str, object]:
        return {
            **summary_metadata(self.chain, self.domain_type, tip.index, self.completed_operations),
            "previous_merkle_root": previous_state_root(self.chain),
            "latest_merkle_root": tip.merkle_root or tip.hash,
            "latest_block_index": tip.index,
        }

    def _remote_anchor_envelope(self) -> dict[str, object] | None:
        tip = self._anchorable_tip()
        if tip is None:
            return None
        if not tip.creator_id:
            logger.warning(
                "SubChain %s: Cannot anchor remotely - latest block has no creator identity", self.name,
            )
            return None
        return build_anchor_envelope(
            device_id=tip.creator_id,
            sub_chain=self.name,
            domain_type=self.domain_type,
            block=tip,
            metadata=self._proof_metadata(tip),
            signing_keypair=self.node_identity.block_signing_keypair,
        )

    def _note_anchored(self, main_chain: MainChain, block: Block) -> None:
        """Update local state after successful proof submission."""
        latest = main_chain.latest_proof_receipt(self.name) or {}
        receipt = latest if latest.get("proof_hash") == block.hash else {}
        if block.index > self.last_proof_block_index:
            timestamp = receipt.get("timestamp")
            self.last_proof_submission = timestamp if isinstance(timestamp, (int, float)) else time.time()
            self.last_proof_block_index = block.index
        self._queue_proof_acknowledgement(main_chain.name, block)
        self._reconcile_proof_acknowledgements()

    def _queue_proof_acknowledgement(self, main_chain_name: str, block: Block) -> None:
        event_id = proof_acknowledgement_id(self.name, block.index, block.hash)
        self._pending_proof_acknowledgements.setdefault(event_id, {
            "entity_id": self.name,
            "event": "proof_submitted",
            "event_id": event_id,
            "details": {
                "main_chain_name": main_chain_name,
                "proof_hash": block.hash,
                "block_index": block.index,
                "submitted_at": block.timestamp,
            },
        })

    def _reconcile_proof_acknowledgements(self, *, force: bool = True) -> None:
        pending = self._pending_proof_acknowledgements
        if not pending or (not force and time.monotonic() < self._next_proof_acknowledgement_attempt):
            return
        event_time = time.time()
        retry: bool = False
        for original_id, proof_event in list(pending.items()):
            try:
                status = self.ordering_service.get_event_status(original_id, require_durable_rejection=True)
                if status is not None and status["status"] == "ordered":
                    del pending[original_id]
                    continue
                event_id: object = original_id
                if status is not None and status["status"] == "rejected":
                    details = proof_event["details"]
                    event_id = proof_acknowledgement_id(
                        self.name, details["block_index"], details["proof_hash"], replacement=True,
                    )
                self.add_event(
                    {**proof_event, "event_id": event_id, "timestamp": event_time}, internal=True
                )
            except Exception:
                logger.exception("Could not acknowledge durable MainChain proof %s on %s", original_id, self.name)
                retry = True
                continue
            del pending[original_id]
        self._next_proof_acknowledgement_attempt = time.monotonic() + _RETRY_SECONDS if retry else 0.0

    def _restore_proof_acknowledgements(self, main_chain: MainChain) -> None:
        completed: set[tuple[object, object]] = set()
        for block in self.chain:
            for event in block.to_event_list():
                details = event.get("details")
                if (
                    isinstance(details, dict)
                    and event.get("entity_id") == self.name
                    and is_proof_acknowledgement(event)
                ):
                    completed.add((details["block_index"], details["proof_hash"]))
        for proof in main_chain.get_proofs_by_sub_chain(self.name):
            index = cast(Mapping[str, object], proof["metadata"]).get("latest_block_index")
            proof_hash = cast(Mapping[str, object], proof["details"]).get("proof_hash")
            if (
                type(index) is int and 0 <= index < len(self.chain)
                and self.chain[index].hash == proof_hash and (index, proof_hash) not in completed
            ):
                self._queue_proof_acknowledgement(main_chain.name, self.chain[index])
