"""
Proof submission and ZK proof functions for Sub-Chain.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, TypedDict, cast

from hierachain.adapters.database.contract import LedgerStorage
from hierachain.config.settings import settings
from hierachain.core.event_contract import bound_internal_event_id
from hierachain.core.proof_contract import is_proof_acknowledgement, proof_acknowledgement_id, registration_matches
from hierachain.core.utils import sanitize_metadata_for_main_chain
from hierachain.network.remote_anchor import (
    RemoteAnchorError,
    RemoteMainChainClient,
    build_anchor_envelope,
    load_anchor_receipt,
    save_anchor_receipt,
)
from hierachain.security.zk_prover import ZKProver

if TYPE_CHECKING:
    from hierachain.consensus.ordering.service import OrderingService
    from hierachain.core.block import Block
    from hierachain.hierarchical.main_chain.base import MainChain
    from hierachain.hierarchical.sub_chain.base import SubChain

logger = logging.getLogger(__name__)


class _ProofAcknowledgementDetails(TypedDict):
    main_chain_name: str
    proof_hash: str
    block_index: int
    submitted_at: float
    zk_proof_included: bool


class ProofAcknowledgement(TypedDict):
    entity_id: str
    event: str
    event_id: str
    details: _ProofAcknowledgementDetails


def _generate_zk_proof(name: str, chain: Sequence[Block], latest_block: Block) -> bytes | None:
    """Generate ZK proof for the latest block transition with retries."""
    if not settings.ENABLE_ZK_PROOFS:
        return None

    old_state_root = _get_old_state_root(chain)
    new_state_root = latest_block.merkle_root or latest_block.hash

    max_attempts = 3
    for attempt in range(max_attempts):
        result = _try_generate_proof(
            name, old_state_root, new_state_root, latest_block, attempt, max_attempts
        )

        if result is not None:
            return result

        _sleep_with_backoff(attempt, max_attempts)

    logger.error(
        "Failed to generate ZK proof for block %d after %d attempts",
        latest_block.index, max_attempts
    )
    return None


def _get_old_state_root(chain: Sequence[Block]) -> str:
    """Get the state root from the previous block."""
    previous_block = chain[-2] if len(chain) > 1 else None
    if previous_block is not None:
        return previous_block.merkle_root
    return "genesis"


def _try_generate_proof(
    name: str,
    old_state_root: str,
    new_state_root: str,
    latest_block: Block,
    attempt: int,
    max_attempts: int
) -> bytes | None:
    """Attempt to generate a ZK proof once."""
    try:
        prover = ZKProver(mode=settings.ZK_MODE)
        events = (
            latest_block.to_event_list()
            if hasattr(latest_block, "to_event_list")
            else []
        )
        result = prover.generate_proof(
            old_state_root=old_state_root,
            new_state_root=new_state_root,
            block_index=latest_block.index,
            events=events,
            sub_chain_name=name,
        )

        if result.success:
            logger.info(
                "Generated ZK proof for block %d in %.2fms (Attempt %d/%d)",
                latest_block.index, result.generation_time_ms, attempt + 1, max_attempts
            )
            return result.proof

        logger.warning(
            "ZK proof generation failed for block %d on attempt %d/%d: %s",
            latest_block.index, attempt + 1, max_attempts, result.error,
        )
        return None

    except Exception as e:
        logger.error(
            "ZK proof generation error for block %d on attempt %d/%d: %s",
            latest_block.index, attempt + 1, max_attempts, e,
        )
        return None


def _sleep_with_backoff(attempt: int, max_attempts: int) -> None:
    """Sleep with exponential backoff between retry attempts."""
    if attempt < max_attempts - 1:
        time.sleep(1.0 * (attempt + 1))


def _generate_default_proof_metadata(
    chain: Sequence[Block],
    domain_type: str,
    latest_block_index: int,
    completed_ops: int
) -> dict[str, object]:
    """Generate default proof metadata for Main Chain submission."""
    recent_events: list[dict[str, object]] = []
    for block in chain[-5:]:
        events = (
            block.to_event_list()
            if hasattr(block, "to_event_list")
            else block.events
        )
        recent_events.extend(events)

    event_counts: dict[str, int] = {}
    entity_count = set()

    for event in recent_events:
        event_type = event.get("event", "unknown")
        if not isinstance(event_type, str):
            raise TypeError("Proof event type must be a string")
        event_counts[event_type] = event_counts.get(event_type, 0) + 1

        if event.get("entity_id") is not None:
            entity_count.add(event["entity_id"])

    metadata = {
        "domain_type": domain_type,
        "latest_block_index": latest_block_index,
        "total_blocks": len(chain),
        "recent_events": len(recent_events),
        "unique_entities": len(entity_count),
        "completed_operations": completed_ops,
        "event_types": list(event_counts.keys()),
        "proof_timestamp": time.time(),
    }

    return sanitize_metadata_for_main_chain(metadata)


def _submit_proof_for_sub_chain(
    sub_chain: SubChain,
    main_chain: MainChain,
    metadata_filter: Callable[[SubChain], Mapping[str, object]] | None,
    zk_proof: bytes | None = None,
    *,
    allow_replacement: bool = False,
) -> bool:
    """Submit a cryptographic proof to the Main Chain."""
    from hierachain.cluster.cross_level_sync import (
        _persist_proof_anchor,
    )

    storage: object = main_chain.proof_storage
    if not isinstance(storage, LedgerStorage):
        logger.error("Cannot submit proof without durable MainChain storage")
        return False
    if not sub_chain.chain or len(sub_chain.chain) <= 1:
        logger.debug("SubChain has only genesis block. Aborting proof.")
        return False

    latest_block = sub_chain.get_latest_block()
    logger.debug(
        "SubChain %s submitting proof. "
        "Chain length: %d. Block index: %d",
        sub_chain.name, len(sub_chain.chain), latest_block.index,
    )

    if not latest_block.hash or latest_block.hash == "0" * 64:
        logger.warning(
            "SubChain %s: Cannot submit proof - latest block %d not finalized (hash=%s)",
            sub_chain.name, latest_block.index, latest_block.hash
        )
        return False

    if latest_block.index < 0:
        logger.warning(
            "SubChain %s: Cannot submit proof - latest block has invalid index %d",
            sub_chain.name, latest_block.index
        )
        return False

    metadata: object = (
        metadata_filter(sub_chain)
        if metadata_filter
        else _generate_default_proof_metadata(
            sub_chain.chain,
            sub_chain.domain_type,
            latest_block.index,
            sub_chain.completed_operations,
        )
    )
    if not isinstance(metadata, dict):
        return False
    state_root = latest_block.merkle_root or latest_block.hash
    metadata = {
        **metadata,
        "previous_merkle_root": _get_old_state_root(sub_chain.chain),
        "latest_merkle_root": state_root,
        "latest_block_index": latest_block.index,
    }

    if zk_proof is None:
        zk_proof = _generate_zk_proof(
            sub_chain.name, sub_chain.chain, latest_block
        )
    if zk_proof is None and settings.ZK_PROOF_REQUIRED_FOR_MAINCHAIN:
        return False

    options = {"allow_replacement": True} if allow_replacement else {}
    if not main_chain.add_proof(
        sub_chain_name=sub_chain.name, proof_hash=latest_block.hash,
        metadata=metadata, zk_proof=zk_proof, **options,
    ):
        return False

    try:
        durable = _persist_proof_anchor(
            main_chain, storage, sub_chain.name, state_root, latest_block.hash
        )
    except Exception:
        logger.exception("Could not verify durable proof for %s", sub_chain.name)
        return False
    if not durable:
        return False
    _update_local_state_after_proof(sub_chain, main_chain, latest_block, zk_proof)
    return True


def _queue_remote_acknowledgement(
    sub_chain: SubChain, main_chain_name: str, block: Block, zk_proof_included: bool,
) -> None:
    """Queue the local proof-submitted acknowledgement for a remote anchor."""
    event_id = proof_acknowledgement_id(sub_chain.name, block.index, block.hash)
    sub_chain._pending_proof_acknowledgements.setdefault(event_id, {
        "entity_id": sub_chain.name,
        "event": "proof_submitted",
        "event_id": event_id,
        "details": {
            "main_chain_name": main_chain_name,
            "proof_hash": block.hash,
            "block_index": block.index,
            "submitted_at": block.timestamp,
            "zk_proof_included": zk_proof_included,
        },
    })
    _reconcile_proof_acknowledgements(sub_chain)


def _submit_proof_to_remote_main(
    sub_chain: SubChain,
    client: RemoteMainChainClient,
    metadata_filter: Callable[[SubChain], Mapping[str, object]] | None = None,
    zk_proof: bytes | None = None,
) -> bool:
    """Anchor the latest block proof on a remote Main Chain over HTTP."""
    if not sub_chain.chain or len(sub_chain.chain) <= 1:
        logger.debug("SubChain has only genesis block. Aborting remote anchor.")
        return False

    latest_block = sub_chain.get_latest_block()
    if not latest_block.hash or latest_block.hash == "0" * 64:
        logger.warning(
            "SubChain %s: Cannot anchor remotely - latest block %d not finalized (hash=%s)",
            sub_chain.name, latest_block.index, latest_block.hash,
        )
        return False
    if latest_block.index < 0:
        logger.warning(
            "SubChain %s: Cannot anchor remotely - latest block has invalid index %d",
            sub_chain.name, latest_block.index,
        )
        return False

    device_id = latest_block.creator_id
    if not isinstance(device_id, str) or not device_id:
        logger.warning(
            "SubChain %s: Cannot anchor remotely - latest block has no creator identity",
            sub_chain.name,
        )
        return False

    existing_receipt = load_anchor_receipt(sub_chain.name)
    if (
        existing_receipt is not None
        and existing_receipt["block_index"] == latest_block.index
        and existing_receipt["proof_hash"] == latest_block.hash
    ):
        _queue_remote_acknowledgement(
            sub_chain, existing_receipt["main_chain_name"], latest_block, zk_proof is not None,
        )
        return True

    metadata: object = (
        metadata_filter(sub_chain)
        if metadata_filter
        else _generate_default_proof_metadata(
            sub_chain.chain,
            sub_chain.domain_type,
            latest_block.index,
            sub_chain.completed_operations,
        )
    )
    if not isinstance(metadata, dict):
        return False
    state_root = latest_block.merkle_root or latest_block.hash
    metadata = {
        **metadata,
        "previous_merkle_root": _get_old_state_root(sub_chain.chain),
        "latest_merkle_root": state_root,
        "latest_block_index": latest_block.index,
    }

    if zk_proof is None:
        zk_proof = _generate_zk_proof(sub_chain.name, sub_chain.chain, latest_block)
    if zk_proof is None and settings.ZK_PROOF_REQUIRED_FOR_MAINCHAIN:
        return False

    envelope = build_anchor_envelope(
        device_id=device_id,
        sub_chain=sub_chain.name,
        domain_type=sub_chain.domain_type,
        block=latest_block,
        metadata=metadata,
        signing_keypair=sub_chain.node_identity.block_signing_keypair,
        zk_proof=zk_proof,
    )
    try:
        receipt = client.submit_anchor(envelope)
    except RemoteAnchorError as exc:
        logger.warning(
            "Remote anchor for %s block %d failed: %s",
            sub_chain.name, latest_block.index, exc,
        )
        return False

    try:
        save_anchor_receipt(sub_chain.name, receipt)
    except OSError:
        logger.exception("Could not persist remote anchor receipt for %s", sub_chain.name)

    sub_chain.last_proof_submission = time.time()
    sub_chain.last_proof_block_index = latest_block.index
    _queue_remote_acknowledgement(
        sub_chain, receipt["main_chain_name"], latest_block, zk_proof is not None,
    )
    return True


def _update_local_state_after_proof(
    sub_chain: SubChain,
    main_chain: MainChain,
    latest_block: Block,
    zk_proof: bytes | None
) -> None:
    """Update local state after successful proof submission."""
    receipts: Mapping[str, Mapping[str, object]] = main_chain.latest_proofs
    receipt = receipts.get(sub_chain.name, {})
    matches = receipt.get("proof_hash") == latest_block.hash
    if latest_block.index > sub_chain.last_proof_block_index:
        timestamp = receipt.get("timestamp") if matches else None
        sub_chain.last_proof_submission = timestamp if isinstance(timestamp, (int, float)) else time.time()
        sub_chain.last_proof_block_index = latest_block.index
    _queue_proof_acknowledgement(
        sub_chain, main_chain, latest_block,
        bool(receipt.get("zk_proof_included", zk_proof is not None)) if matches else zk_proof is not None,
    )
    _reconcile_proof_acknowledgements(sub_chain)


def _queue_proof_acknowledgement(
    sub_chain: SubChain, main_chain: MainChain, block: Block, zk_proof_included: bool,
) -> None:
    event_id = proof_acknowledgement_id(sub_chain.name, block.index, block.hash)
    sub_chain._pending_proof_acknowledgements.setdefault(event_id, {
        "entity_id": sub_chain.name,
        "event": "proof_submitted",
        "event_id": event_id,
        "details": {
            "main_chain_name": main_chain.name,
            "proof_hash": block.hash,
            "block_index": block.index,
            "submitted_at": block.timestamp,
            "zk_proof_included": zk_proof_included,
        },
    })


def _reconcile_proof_acknowledgements(sub_chain: SubChain, *, force: bool = True) -> None:
    pending = sub_chain._pending_proof_acknowledgements
    if not pending or (not force and time.monotonic() < sub_chain._next_proof_acknowledgement_attempt):
        return
    retry: bool = False
    for original_id, proof_event in list(pending.items()):
        try:
            status = sub_chain.ordering_service.get_event_status(original_id, require_durable_rejection=True)
            if status is not None and status["status"] == "ordered":
                del pending[original_id]
                continue
            event_id: object = original_id
            if status is not None and status["status"] == "rejected":
                details = proof_event["details"]
                event_id = proof_acknowledgement_id(
                    sub_chain.name, details["block_index"], details["proof_hash"], replacement=True,
                )
            sub_chain.add_event(
                {**proof_event, "event_id": event_id, "timestamp": time.time()}, internal=True
            )
        except Exception:
            logger.exception("Could not acknowledge durable MainChain proof %s on %s", original_id, sub_chain.name)
            retry = True
            continue
        del pending[original_id]
    sub_chain._next_proof_acknowledgement_attempt = time.monotonic() + 5.0 if retry else 0.0


def _restore_proof_acknowledgements(sub_chain: SubChain, main_chain: MainChain) -> None:
    get_proofs: Callable[[str], Iterable[Mapping[str, object]]] | None = getattr(
        main_chain, "get_proofs_by_sub_chain", None,
    )
    if not callable(get_proofs) or not hasattr(sub_chain, "_pending_proof_acknowledgements"):
        return
    completed: set[tuple[object, object]] = set()
    for block in sub_chain.chain:
        for event in block.to_event_list():
            details = event.get("details")
            if (
                isinstance(details, dict)
                and event.get("entity_id") == sub_chain.name
                and is_proof_acknowledgement(event)
            ):
                completed.add((details["block_index"], details["proof_hash"]))
    for proof in get_proofs(sub_chain.name):
        metadata = cast(Mapping[str, object], proof["metadata"])
        proof_details = cast(Mapping[str, object], proof["details"])
        index = metadata.get("latest_block_index")
        proof_hash = proof_details.get("proof_hash")
        if (
            type(index) is int and 0 <= index < len(sub_chain.chain)
            and sub_chain.chain[index].hash == proof_hash and (index, proof_hash) not in completed
        ):
            _queue_proof_acknowledgement(sub_chain, main_chain, sub_chain.chain[index], proof.get("zk_proof") is not None)


def _connect_sub_chain_to_main(sub_chain: SubChain, main_chain: MainChain) -> bool:
    """Connect a Sub-Chain to the Main Chain."""
    previous_connection = sub_chain.main_chain_connection
    try:
        name = sub_chain.name
        main_name = main_chain.name
        registered = name in main_chain.registered_sub_chains
        registration: object = main_chain.sub_chain_metadata.get(name)

        if registered:
            if not registration_matches(registration, name, sub_chain.domain_type):
                return False
        else:
            connected_at = time.time()
            proposed_metadata: dict[str, object] = {
                "domain_type": sub_chain.domain_type,
                "sub_chain_name": name,
                "connected_at": connected_at,
                "capabilities": ["domain_operations", "proof_submission"],
            }
            if not main_chain.register_sub_chain(name, proposed_metadata):
                # A concurrent or previously durable registration may have
                # appeared since the first membership check. Reuse it only
                # when its signed domain identity agrees with this child.
                if name not in main_chain.registered_sub_chains:
                    return False
                registration = main_chain.sub_chain_metadata.get(name)
                if not registration_matches(registration, name, sub_chain.domain_type):
                    return False
            else:
                registration = main_chain.sub_chain_metadata.get(name)

        if not _restore_proof_schedule(sub_chain, main_chain):
            return False
        _restore_proof_acknowledgements(sub_chain, main_chain)

        registration_time: object = (
            registration.get("connected_at") if isinstance(registration, dict) else None
        )
        if (
            not isinstance(registration_time, (int, float))
            or isinstance(registration_time, bool)
            or not _is_finite_number(registration_time)
        ):
            registration_time = 0.0

        sub_chain.main_chain_connection = main_chain
        if not _has_connection_event(sub_chain, main_name):
            connection_event = {
                "entity_id": name,
                "event": "main_chain_connection",
                "event_id": bound_internal_event_id(f"main-connection:{name}:{main_name}"),
                "timestamp": registration_time,
                "details": {
                    "main_chain_name": main_name,
                    "connected_at": registration_time,
                    "status": "connected",
                },
            }
            try:
                sub_chain.add_event(connection_event, internal=True)
            except Exception:
                # An append can fail after its journal frame became durable.
                # Treat that exact durable event as accepted; its stable ID
                # makes a later retry content-safe.
                if not _has_connection_event(sub_chain, main_name):
                    sub_chain.main_chain_connection = previous_connection
                    return False
        return True
    except (AttributeError, TypeError, ValueError, RuntimeError, OSError, OverflowError):
        sub_chain.main_chain_connection = previous_connection
        return False

    return False


def _restore_proof_schedule(sub_chain: SubChain, main_chain: MainChain) -> bool:
    """Restore a conservative due/not-due schedule from the durable proof index."""
    latest = main_chain.latest_proofs.get(sub_chain.name)
    timestamp = latest.get("timestamp") if isinstance(latest, dict) else None
    block_index = latest.get("latest_block_index") if isinstance(latest, dict) else None
    proof_hash = latest.get("proof_hash") if isinstance(latest, dict) else None
    finite_timestamp = _is_finite_number(timestamp)
    get_latest_block = getattr(sub_chain, "get_latest_block", None)
    latest_block = get_latest_block() if callable(get_latest_block) else None
    tip_index = latest_block.index if latest_block is not None else None
    blocks = getattr(sub_chain, "chain", ())
    if (
        not isinstance(timestamp, (int, float))
        or isinstance(timestamp, bool)
        or not finite_timestamp
        or timestamp <= 0
        or timestamp > time.time()
        or not isinstance(block_index, int)
        or isinstance(block_index, bool)
        or block_index < 0
        or not isinstance(tip_index, int)
        or isinstance(tip_index, bool)
        or block_index > tip_index
        or block_index >= len(blocks)
        or not isinstance(proof_hash, str)
        or proof_hash != blocks[block_index].hash
    ):
        # Missing or malformed proof metadata must make the child immediately
        # eligible for a fresh anchor instead of resetting the interval clock.
        sub_chain.last_proof_submission = 0.0
        sub_chain.last_proof_block_index = -1
        return True
    sub_chain.last_proof_submission = float(timestamp)
    sub_chain.last_proof_block_index = block_index
    return True


def _is_finite_number(value: object) -> bool:
    """Check finite numeric metadata without accepting booleans or overflow."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, TypeError, ValueError):
        return False


def _has_connection_event(sub_chain: SubChain, main_name: str) -> bool:
    """Find a matching connection event across committed and queued tiers."""
    from hierachain.core.utils import get_block_events

    def matches(event: object) -> bool:
        if not isinstance(event, dict):
            return False
        if (
            event.get("event") != "main_chain_connection"
            or event.get("entity_id") != sub_chain.name
        ):
            return False
        details = event.get("details")
        if not isinstance(details, dict):
            return True
        return details.get("main_chain_name", main_name) == main_name

    for block in sub_chain.chain:
        if any(matches(event) for event in get_block_events(block)):
            return True
    if any(matches(event) for event in sub_chain.pending_events):
        return True

    ordering_service: OrderingService | None = getattr(sub_chain, "ordering_service", None)
    for pending in getattr(ordering_service, "pending_events", {}).values():
        if matches(getattr(pending, "event_data", None)):
            return True

    journal = getattr(ordering_service, "journal", None)
    read_since = getattr(journal, "read_since", None)
    if callable(read_since):
        rows, _ = read_since()
    else:
        replay = getattr(journal, "replay", None)
        rows = list(replay()) if callable(replay) else []
    return any(
        row.get("channel_id") == sub_chain.name and matches(row)
        for row in rows
        if isinstance(row, dict)
    )
