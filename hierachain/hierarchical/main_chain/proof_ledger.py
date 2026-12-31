"""Durable proof history of the Main Chain and the indexes built from it."""

from __future__ import annotations

import logging
import threading
import time
from _thread import RLock
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, TypedDict, cast

from hierachain.adapters.database.contract import LedgerStorage
from hierachain.cluster.cross_level_sync_types import ProofAnchorConflict
from hierachain.consensus.ordering.storage import _block_from_dict
from hierachain.core.block import Block
from hierachain.core.blockchain import Blockchain
from hierachain.core.event_contract import event_timestamp
from hierachain.core.identity_loader import NodeIdentity
from hierachain.core.proof_contract import ProofMetadata, find_proof_at_index
from hierachain.hierarchical.main_chain.proof_lookup import ProofLookup

if TYPE_CHECKING:
    from hierachain.cluster.cross_level_sync import SyncStorage

logger = logging.getLogger(__name__)


class ProofReceipt(TypedDict):
    proof_id: str | None
    proof_hash: str
    timestamp: float
    block_index: int
    latest_block_index: int | None


class RecentProof(TypedDict):
    block_index: int
    sub_chain: str
    proof_hash: str
    metadata: Mapping[str, object]
    timestamp: float


def _find_proof_in_events(
    events: Iterable[Mapping[str, object]], proof_hash: str, sub_chain_name: str
) -> bool:
    """Check if a proof exists in a list of events."""
    for event in events:
        details = event.get("details")
        if (
            event.get("event") == "proof_submission"
            and isinstance(details, dict)
            and details.get("proof_hash") == proof_hash
            and details.get("sub_chain_name") == sub_chain_name
        ):
            return True
    return False


def _filter_proofs_by_sub_chain(
    events: list[dict[str, object]], sub_chain_name: str
) -> list[dict[str, object]]:
    """Filter events list for proof submissions from a specific sub-chain."""
    return [
        event
        for event in events
        if (
            event.get("event") == "proof_submission"
            and isinstance(details := event.get("details"), dict)
            and details.get("sub_chain_name") == sub_chain_name
        )
    ]


class ProofLedger(Blockchain):
    """A chain that records sub-chain proofs and confirms them against durable storage."""

    __slots__ = (
        '_finalization_lock',
        '_proof_lookup',
        '_verified_proof_tip',
        'latest_proofs',
        'proof_count',
        'proof_index',
        'proof_sequence',
        'proof_storage',
        'recent_proofs',
    )

    def __init__(
        self,
        name: str,
        node_identity: NodeIdentity | None = None,
        trusted_public_keys: dict[str, bytes] | None = None,
    ) -> None:
        super().__init__(name, node_identity, trusted_public_keys)
        self.proof_count: int = 0
        self.proof_sequence: int = 0
        self.latest_proofs: dict[str, ProofReceipt] = {}
        self.recent_proofs: list[RecentProof] = []
        self.proof_index: dict[str, list[int]] = {}  # sub_chain_name -> block_indices
        self._proof_lookup: ProofLookup = ProofLookup()
        self.proof_storage: SyncStorage | None = None
        self._verified_proof_tip: tuple[SyncStorage | None, int, str] | None = None
        self._finalization_lock: RLock = threading.RLock()

    def verify_proof(self, proof_hash: str, sub_chain_name: str) -> bool:
        """
        Verify a proof exists in the Main Chain.

        Args:
            proof_hash: Hash of the proof to verify
            sub_chain_name: Name of the Sub-Chain that submitted the proof

        Returns:
            True if proof exists and is valid, False otherwise
        """
        with self.lock:
            blocks = self._proof_lookup.with_hash(self.chain, sub_chain_name, proof_hash)
        return any(
            _find_proof_in_events(self._durable_block_events(block), proof_hash, sub_chain_name)
            for block in blocks
        )

    def get_proofs_by_sub_chain(self, sub_chain_name: str) -> list[dict[str, object]]:
        """
        Get all proofs submitted by a specific Sub-Chain.

        Args:
            sub_chain_name: Name of the Sub-Chain

        Returns:
            List of proof events from the specified Sub-Chain
        """
        return [
            proof
            for index in self.proof_index.get(sub_chain_name, [])
            if index < len(self.chain)
            for proof in _filter_proofs_by_sub_chain(
                self._durable_block_events(self.chain[index]), sub_chain_name
            )
        ]

    def anchored_hashes(self, sub_chain_name: str, start_index: int = 0) -> dict[int, str]:
        anchored: dict[int, str] = {}
        for index in self.proof_index.get(sub_chain_name, []):
            if index < start_index:
                continue
            for proof in _filter_proofs_by_sub_chain(self.chain[index].to_event_list(), sub_chain_name):
                details = cast(Mapping[str, object], proof["details"])
                metadata = cast(Mapping[str, object], proof["metadata"])
                block_index = metadata.get("latest_block_index")
                if type(block_index) is int:
                    anchored[block_index] = cast(str, details["proof_hash"])
        return anchored

    def _proof_already_recorded(
        self, sub_chain_name: str, proof_hash: str
    ) -> bool:
        """Find an existing pending or recorded proof while the MainChain is locked."""
        if _find_proof_in_events(self.pending_events, proof_hash, sub_chain_name):
            return True
        return any(
            _find_proof_in_events(block.to_event_list(), proof_hash, sub_chain_name)
            for block in self._proof_lookup.with_hash(self.chain, sub_chain_name, proof_hash)
        )

    def _record_proof(
        self,
        sub_chain_name: str,
        proof_hash: str,
        sanitized_metadata: ProofMetadata,
        *,
        allow_replacement: bool = False,
    ) -> bool:
        """Record a proof on the Main Chain."""
        with self.lock:
            anchored_index = sanitized_metadata.get("latest_block_index")
            existing = (
                find_proof_at_index(self, sub_chain_name, anchored_index) if type(anchored_index) is int else None
            )
            if existing is not None:
                details = cast(Mapping[str, object], existing["details"])
                metadata = cast(Mapping[str, object], existing["metadata"])
                if (
                    details.get("proof_hash") == proof_hash
                    and metadata.get("latest_merkle_root") == sanitized_metadata.get("latest_merkle_root")
                ):
                    return True
                if not allow_replacement:
                    raise ProofAnchorConflict(
                        f"MainChain already anchors a different block at SubChain index {anchored_index}"
                    )
            elif self._proof_already_recorded(sub_chain_name, proof_hash):
                return True
            proof_id = f"PROOF-{self.proof_sequence + 1}"
            current_time = time.time()
            event: dict[str, object] = {
                "entity_id": sub_chain_name,
                "event": "proof_submission",
                "timestamp": current_time,
                "type": "sub_chain_proof",
                "sub_chain": sub_chain_name,
                "proof_hash": proof_hash,
                "metadata": sanitized_metadata,
                "details": {
                    "sub_chain_name": sub_chain_name,
                    "proof_hash": proof_hash,
                    "proof_id": proof_id,
                    "submitted_at": current_time,
                },
            }

            try:
                self.add_event(event)
            except Exception:
                logger.exception("Could not durably record proof for %s", sub_chain_name)
                return False
            self.proof_sequence += 1
            return True

    def finalized_proof_block(self, sub_chain_name: str, block_index: int) -> Block | None:
        with self.lock:
            return self._proof_lookup.newest_at_index(self.chain, sub_chain_name, block_index)

    def _find_proof_anchor_block(self, subchain_id: str, state_root: str, proof_hash: str) -> Block | None:
        with self.lock:
            blocks = self._proof_lookup.with_hash(self.chain, subchain_id, proof_hash)
        for block in blocks:
            for event in _filter_proofs_by_sub_chain(block.to_event_list(), subchain_id):
                details = cast(Mapping[str, object], event["details"])
                metadata = event.get("metadata")
                if (
                    details.get("proof_hash") == proof_hash
                    and isinstance(metadata, dict)
                    and metadata.get("latest_merkle_root") == state_root
                ):
                    return block
        return None

    def has_durable_proof_anchor(self, subchain_id: str, state_root: str, proof_hash: str) -> bool:
        block = self._find_proof_anchor_block(subchain_id, state_root, proof_hash)
        load_block = getattr(self.proof_storage, "get_block_by_index", None)
        if block is None or not callable(load_block):
            return False
        try:
            stored = load_block(block.index, self.name)
            if not isinstance(stored, dict) or stored.get("hash") != block.hash:
                return False
            _block_from_dict(stored, self.trusted_public_keys)
            return True
        except Exception:
            logger.exception("Could not verify durable proof anchor for %s", subchain_id)
            return False

    def persist_proof_anchor(
        self, storage: object, subchain_id: str, state_root: str, proof_hash: str
    ) -> bool:
        if storage is None or storage is not self.proof_storage:
            return False
        load_block = getattr(storage, "get_block_by_index", None)
        save_block = getattr(storage, "save_block", None)
        if not callable(load_block) or not callable(save_block):
            return False
        with self._finalization_lock:
            anchor = self._find_proof_anchor_block(subchain_id, state_root, proof_hash)
            if anchor is None:
                if self.finalize_block() is None:
                    return False
                return self._find_proof_anchor_block(subchain_id, state_root, proof_hash) is not None
            with self.lock:
                checkpoint = self._verified_proof_tip
                if not self.persist_main_chain_blocks():
                    return False
                if checkpoint is not None and checkpoint[0] is storage and anchor.index < checkpoint[1]:
                    return self.has_durable_proof_anchor(subchain_id, state_root, proof_hash)
                return True

    def persist_main_chain_blocks(self, candidate: Block | None = None) -> bool:
        storage = self.proof_storage
        if storage is None:
            return False
        checkpoint = self._verified_proof_tip
        start_index: int = 0
        previous_hash: str = "0"
        if checkpoint is not None and checkpoint[0] is storage:
            _, tip_index, tip_hash = checkpoint
            if tip_index >= len(self.chain) or self.chain[tip_index].hash != tip_hash:
                return False
            tip = storage.get_block_by_index(tip_index, self.name)
            if not isinstance(tip, dict) or tip.get("hash") != tip_hash:
                return False
            _block_from_dict(tip, self.trusted_public_keys)
            start_index = tip_index + 1
            previous_hash = tip_hash

        blocks = self.chain[start_index:]
        if candidate is not None:
            blocks.append(candidate)
        confirmed = []
        for index, block in enumerate(blocks, start=start_index):
            if block.index != index or block.previous_hash != previous_hash:
                return False
            stored: Mapping[str, object] | None = storage.get_block_by_index(block.index, self.name)
            if stored is None:
                data = dict(block.to_dict())
                data["chain_name"] = self.name
                data["metadata"] = {
                    "merkle_root": block.merkle_root,
                    "creator_id": block.creator_id,
                    "signature": block.signature,
                }
                if storage.save_block(data) is not True:
                    return False
                stored = storage.get_block_by_index(block.index, self.name)
            if not isinstance(stored, dict) or stored.get("hash") != block.hash:
                return False
            confirmed.append(_block_from_dict(stored, self.trusted_public_keys))
            previous_hash = block.hash

        if confirmed:
            self._index_verified_proofs(confirmed, reset=start_index == 0)
            confirmed_tip = confirmed[-1]
            self._verified_proof_tip = (storage, confirmed_tip.index, confirmed_tip.hash)
        return True

    def refresh_durable_proofs(self) -> None:
        """Build public proof counters and indexes from verified stored blocks."""
        self._index_verified_proofs(self.chain, reset=True)
        self._proof_lookup.refresh(self.chain)
        tip = self.chain[-1]
        self._verified_proof_tip = (self.proof_storage, tip.index, tip.hash)

    def _index_verified_proofs(self, blocks: Iterable[Block], *, reset: bool = False) -> None:
        index: dict[str, list[int]] = {}
        latest: dict[str, ProofReceipt] = {}
        recent: list[RecentProof] = []
        for block in blocks:
            for event in block.to_event_list():
                if event.get("event") != "proof_submission":
                    continue
                details = event.get("details")
                sub_name = details.get("sub_chain_name") if isinstance(details, dict) else None
                proof_hash = details.get("proof_hash") if isinstance(details, dict) else None
                if not isinstance(sub_name, str) or not isinstance(proof_hash, str):
                    raise ValueError("Invalid durable MainChain proof")
                block_indices = index.setdefault(sub_name, [])
                if not block_indices or block_indices[-1] != block.index:
                    block_indices.append(block.index)
                proof_id = details.get("proof_id") if isinstance(details, dict) else None
                metadata = event.get("metadata", {})
                anchored_index = metadata.get("latest_block_index") if isinstance(metadata, dict) else None
                timestamp = event_timestamp(event)
                latest[sub_name] = {
                    "proof_id": proof_id if isinstance(proof_id, str) else None,
                    "proof_hash": proof_hash,
                    "timestamp": timestamp,
                    "block_index": block.index,
                    "latest_block_index": anchored_index if type(anchored_index) is int else None,
                }
                recent.append({
                    "block_index": block.index,
                    "sub_chain": sub_name,
                    "proof_hash": proof_hash,
                    "metadata": cast(Mapping[str, object], metadata),
                    "timestamp": timestamp,
                })
        if reset:
            self.proof_count = 0
            self.proof_index = {}
            self.latest_proofs = {}
            self.recent_proofs = []
        for sub_name, indices in index.items():
            current = self.proof_index.setdefault(sub_name, [])
            current.extend(indices)
        self.proof_count += len(recent)
        self.latest_proofs.update(latest)
        self.recent_proofs = (self.recent_proofs + recent)[-10:]

    def _durable_block_events(
        self, block: Block, *, strict: bool = False
    ) -> list[dict[str, object]]:
        """Read only signed block events confirmed in durable storage."""
        storage = self.proof_storage
        if storage is None or not isinstance(storage, LedgerStorage):
            if strict:
                raise RuntimeError("Durable MainChain storage is unavailable")
            return []
        try:
            saved = storage.get_block_by_index(block.index, self.name)
            if not isinstance(saved, dict) or saved.get("hash") != block.hash:
                if strict:
                    raise RuntimeError(f"MainChain block {block.index} is missing or inconsistent")
                return []
            verified = _block_from_dict(saved, self.trusted_public_keys)
            return verified.to_event_list()
        except Exception:
            if strict:
                raise
            logger.exception("Could not read durable MainChain block %s", block.index)
            return []

    def durable_proof_storage(self) -> object | None:
        return self.proof_storage

    def latest_proof_receipt(self, sub_chain_name: str) -> dict[str, object] | None:
        with self.lock:
            receipt = self.latest_proofs.get(sub_chain_name)
            return dict(receipt) if isinstance(receipt, Mapping) else None

    def _proof_record_finalized(self, record: dict[str, object]) -> bool:
        details = record.get("details")
        metadata = record.get("metadata")
        sub_chain_name = details.get("sub_chain_name") if isinstance(details, dict) else None
        proof_hash = details.get("proof_hash") if isinstance(details, dict) else None
        if not isinstance(sub_chain_name, str) or not isinstance(proof_hash, str):
            raise RuntimeError("Invalid MainChain journal proof record")
        anchored_index = metadata.get("latest_block_index") if isinstance(metadata, dict) else None
        if type(anchored_index) is int:
            existing = find_proof_at_index(self, sub_chain_name, anchored_index)
            if existing is not None:
                existing_details = existing.get("details")
                return isinstance(existing_details, dict) and existing_details.get("proof_hash") == proof_hash
        return self._proof_already_recorded(sub_chain_name, proof_hash)

    def _note_restored_proof_sequence(self, record: dict[str, object]) -> None:
        details = record.get("details")
        proof_id = details.get("proof_id") if isinstance(details, dict) else None
        if isinstance(proof_id, str) and proof_id.startswith("PROOF-"):
            try:
                self.proof_sequence = max(self.proof_sequence, int(proof_id.removeprefix("PROOF-")))
            except ValueError:
                pass

    def sync_proof_sequence(self) -> None:
        count = self.proof_count
        if type(count) is not int or count < 0:
            raise RuntimeError("Invalid MainChain proof counter")
        self.proof_sequence = count
