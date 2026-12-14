"""
Proof helper functions for Main Chain.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, TypedDict, cast

from hierachain.adapters.database.contract import LedgerStorage
from hierachain.cluster.cross_level_sync_types import ProofAnchorConflict
from hierachain.config.settings import settings
from hierachain.consensus.ordering.storage import _block_from_dict
from hierachain.core.block import Block
from hierachain.core.event_contract import event_timestamp
from hierachain.core.proof_contract import ProofMetadata, find_proof_at_index, iter_proof_events
from hierachain.security.verify.zk_verifier import ZKVerificationError, ZKVerifier

if TYPE_CHECKING:
    from hierachain.hierarchical.main_chain.base import MainChain

logger = logging.getLogger(__name__)


class ProofReceipt(TypedDict):
    proof_id: str | None
    proof_hash: str
    timestamp: float
    block_index: int
    latest_block_index: int | None
    zk_proof_included: bool


class RecentProof(TypedDict):
    block_index: int
    sub_chain: str
    proof_hash: str
    metadata: Mapping[str, object]
    timestamp: float


def _is_valid_hash_format(hash_str: str) -> bool:
    """Validate that a string is a proper SHA-256 hex digest (64 hex chars)."""
    if not isinstance(hash_str, str) or len(hash_str) != 64:
        return False
    try:
        int(hash_str, 16)
        return True
    except (ValueError, TypeError):
        return False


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


def _proof_already_recorded(
    chain: MainChain, sub_chain_name: str, proof_hash: str
) -> bool:
    """Find an existing pending or recorded proof while the MainChain is locked."""
    return _find_proof_in_events(iter_proof_events(chain, sub_chain_name), proof_hash, sub_chain_name)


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


def _record_proof_on_main_chain(
    chain: MainChain,
    sub_chain_name: str,
    proof_hash: str,
    sanitized_metadata: ProofMetadata,
    zk_verified: bool,
    zk_proof: bytes | None,
    *,
    allow_replacement: bool = False,
) -> bool:
    """Record a proof on the Main Chain."""
    with chain.lock:
        anchored_index = sanitized_metadata.get("latest_block_index")
        existing = find_proof_at_index(chain, sub_chain_name, anchored_index) if type(anchored_index) is int else None
        if existing is not None:
            details = cast(Mapping[str, object], existing["details"])
            metadata = cast(Mapping[str, object], existing["metadata"])
            if (
                details.get("proof_hash") == proof_hash
                and metadata.get("latest_merkle_root") == sanitized_metadata.get("latest_merkle_root")
            ):
                return True
            if not allow_replacement:
                raise ProofAnchorConflict(f"MainChain already anchors a different block at SubChain index {anchored_index}")
        elif _proof_already_recorded(chain, sub_chain_name, proof_hash):
            return True
        proof_id = f"PROOF-{chain.proof_sequence + 1}"
        current_time = time.time()
        event: dict[str, object] = {
            "entity_id": sub_chain_name,
            "event": "proof_submission",
            "timestamp": current_time,
            "type": "sub_chain_proof",
            "sub_chain": sub_chain_name,
            "proof_hash": proof_hash,
            "metadata": sanitized_metadata,
            "zk_verified": zk_verified,
            "zk_proof": zk_proof.hex() if zk_proof is not None else None,
            "details": {
                "sub_chain_name": sub_chain_name,
                "proof_hash": proof_hash,
                "proof_id": proof_id,
                "submitted_at": current_time,
                "zk_verified": zk_verified,
            },
        }

        try:
            chain.add_event(event)
        except Exception:
            logger.exception("Could not durably record proof for %s", sub_chain_name)
            return False
        chain.proof_sequence += 1
        return True


def _persist_main_chain_blocks(chain: MainChain, candidate: Block | None = None) -> bool:
    storage = chain.proof_storage
    if storage is None:
        return False
    checkpoint = chain._verified_proof_tip
    start_index: int = 0
    previous_hash: str = "0"
    if checkpoint is not None and checkpoint[0] is storage:
        _, tip_index, tip_hash = checkpoint
        if tip_index >= len(chain.chain) or chain.chain[tip_index].hash != tip_hash:
            return False
        tip = storage.get_block_by_index(tip_index, chain.name)
        if not isinstance(tip, dict) or tip.get("hash") != tip_hash:
            return False
        _block_from_dict(tip, chain.trusted_public_keys)
        start_index = tip_index + 1
        previous_hash = tip_hash

    blocks = chain.chain[start_index:]
    if candidate is not None:
        blocks.append(candidate)
    confirmed = []
    for index, block in enumerate(blocks, start=start_index):
        if block.index != index or block.previous_hash != previous_hash:
            return False
        stored: Mapping[str, object] | None = storage.get_block_by_index(block.index, chain.name)
        if stored is None:
            data = dict(block.to_dict())
            data["chain_name"] = chain.name
            data["metadata"] = {
                "merkle_root": block.merkle_root,
                "creator_id": block.creator_id,
                "signature": block.signature,
            }
            if storage.save_block(data) is not True:
                return False
            stored = storage.get_block_by_index(block.index, chain.name)
        if not isinstance(stored, dict) or stored.get("hash") != block.hash:
            return False
        confirmed.append(_block_from_dict(stored, chain.trusted_public_keys))
        previous_hash = block.hash

    if confirmed:
        _index_verified_proofs(chain, confirmed, reset=start_index == 0)
        confirmed_tip = confirmed[-1]
        chain._verified_proof_tip = (storage, confirmed_tip.index, confirmed_tip.hash)
    return True


def _refresh_durable_proofs(chain: MainChain) -> None:
    """Build public proof counters and indexes from verified stored blocks."""
    _index_verified_proofs(chain, chain.chain, reset=True)
    tip = chain.chain[-1]
    chain._verified_proof_tip = (chain.proof_storage, tip.index, tip.hash)


def _index_verified_proofs(chain: MainChain, blocks: Iterable[Block], *, reset: bool = False) -> None:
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
                "zk_proof_included": event.get("zk_proof") is not None,
            }
            recent.append({
                "block_index": block.index,
                "sub_chain": sub_name,
                "proof_hash": proof_hash,
                "metadata": cast(Mapping[str, object], metadata),
                "timestamp": timestamp,
            })
    if reset:
        chain.proof_count = 0
        chain.proof_index = {}
        chain.latest_proofs = {}
        chain.recent_proofs = []
    for sub_name, indices in index.items():
        current = chain.proof_index.setdefault(sub_name, [])
        current.extend(indices)
    chain.proof_count += len(recent)
    chain.latest_proofs.update(latest)
    chain.recent_proofs = (chain.recent_proofs + recent)[-10:]


def _verify_proof_in_main_chain(
    chain: MainChain, proof_hash: str, sub_chain_name: str
) -> bool:
    """Verify a proof exists in the Main Chain using the proof index."""
    # Use index to avoid full chain scan
    block_indices = chain.proof_index.get(sub_chain_name, [])
    for idx in block_indices:
        if idx < len(chain.chain):
            events: list[dict[str, object]] = _durable_block_events(chain, chain.chain[idx])
            if _find_proof_in_events(events, proof_hash, sub_chain_name):
                return True

    # Fallback to chain scan in case proof was minted into an unindexed block
    for block in chain.chain:
        events = _durable_block_events(chain, block)
        if _find_proof_in_events(events, proof_hash, sub_chain_name):
            return True

    return False


def _get_proofs_by_sub_chain_from_main_chain(
    chain: MainChain, sub_chain_name: str
) -> list[dict[str, object]]:
    """Get all proofs submitted by a specific Sub-Chain using the proof index."""
    proofs: list[dict[str, object]] = []
    
    # Use index to avoid full chain scan
    block_indices = chain.proof_index.get(sub_chain_name, [])
    for idx in block_indices:
        if idx < len(chain.chain):
            events = _durable_block_events(chain, chain.chain[idx])
            proofs.extend(_filter_proofs_by_sub_chain(events, sub_chain_name))

    return proofs


def _durable_block_events(
    chain: MainChain, block: Block, *, strict: bool = False
) -> list[dict[str, object]]:
    """Read only signed block events confirmed in durable storage."""
    storage = chain.proof_storage
    if storage is None or not isinstance(storage, LedgerStorage):
        if strict:
            raise RuntimeError("Durable MainChain storage is unavailable")
        return []
    try:
        saved = storage.get_block_by_index(block.index, chain.name)
        if not isinstance(saved, dict) or saved.get("hash") != block.hash:
            if strict:
                raise RuntimeError(f"MainChain block {block.index} is missing or inconsistent")
            return []
        verified = _block_from_dict(saved, chain.trusted_public_keys)
        return verified.to_event_list()
    except Exception:
        if strict:
            raise
        logger.exception("Could not read durable MainChain block %s", block.index)
        return []


def _verify_required_zk_submissions(zk_verifier: ZKVerifier | None, block: Block) -> bool:
    for event in block.to_event_list():
        if event.get("event") != "proof_submission":
            continue
        sub_chain_name = event.get("sub_chain")
        proof_hash = event.get("proof_hash", "")
        metadata = event.get("metadata")
        encoded = event.get("zk_proof")
        if (
            not isinstance(sub_chain_name, str)
            or not isinstance(proof_hash, str)
            or not isinstance(metadata, Mapping)
            or not isinstance(encoded, str)
        ):
            return False
        try:
            proof = bytes.fromhex(encoded)
        except ValueError:
            return False
        if not _verify_zk_proof_helper(zk_verifier, sub_chain_name, proof_hash, metadata, proof):
            return False
    return True


def _verify_zk_proof_helper(
    zk_verifier: ZKVerifier | None,
    sub_chain_name: str,
    proof_hash: str,
    metadata: Mapping[str, object],
    zk_proof: bytes | None
) -> bool:
    """Verify ZK proof if enabled and provided."""
    if not settings.ENABLE_ZK_PROOFS:
        return False

    if not settings.ZK_PROOF_REQUIRED_FOR_MAINCHAIN:
        logger.warning(
            "ZK Proofs are ENABLED but NOT REQUIRED for MainChain. "
            "SubChain '%s' proof will be accepted without ZK verification. "
            "This may pose a security risk if misconfigured.",
            sub_chain_name
        )

    if zk_verifier is None:
        logger.error("ZK Proofs enabled but ZKVerifier not initialized")
        return False

    # Check if ZK proof is required
    if settings.ZK_PROOF_REQUIRED_FOR_MAINCHAIN and zk_proof is None:
        logger.critical("CRITICAL: Rejected proof from '%s'. ZK proof is REQUIRED but missing.", sub_chain_name)
        return False

    if zk_proof is None:
        return False

    public_inputs = {
        "old_state_root": metadata.get("previous_merkle_root", ""),
        "new_state_root": metadata.get("latest_merkle_root", proof_hash),
        "block_index": metadata.get("latest_block_index", 0),
        "sub_chain_name": sub_chain_name
    }

    try:
        is_valid = zk_verifier.verify(zk_proof, public_inputs)
        if not is_valid:
            logger.error(
                "ZK Proof FAILED for '%s' "
                "block %s",
                sub_chain_name,
                public_inputs["block_index"],
            )
            return False
        logger.info(
            "ZK Proof VERIFIED for '%s' "
            "block %s",
            sub_chain_name,
            public_inputs["block_index"],
        )
        return True
    except ZKVerificationError as e:
        logger.error(
            "ZK Verification error for '%s' "
            "block %s: %s",
            sub_chain_name,
            public_inputs["block_index"],
            e,
        )
        return False
