"""Leader endorsements on federation blocks: signing, parsing and quorum checks."""

import time
from collections.abc import Mapping

from nacl.signing import SigningKey

from hierachain.config.secure_logging import get_security_logger
from hierachain.config.settings import Settings, settings
from hierachain.core.block import Block
from hierachain.core.cryptographic import verify_signature

logger = get_security_logger()


def endorsement_message(block_hash: str, round_index: int, view: int = 0) -> bytes:
    suffix = f":view:{view}" if view else ""
    return f"hierachain-pof-v1:{round_index}:{block_hash}{suffix}".encode("utf-8")


def endorsement_view(details: Mapping[str, object]) -> int | None:
    view = details.get("view", 0)
    return view if type(view) is int and view >= 0 else None


def signature_matches(
    public_key: str, block_hash: str, round_index: int, signature: str,
    *, view: int = 0, settings_obj: Settings | None = None,
) -> bool:
    if verify_signature(public_key, endorsement_message(block_hash, round_index, view), signature):
        return True
    active_settings = settings_obj or settings
    if view or not getattr(active_settings, "POF_ALLOW_LEGACY_SIGNATURES", False):
        return False
    logger.warning(
        "PoF accepted a legacy raw-hash signature; migrate to domain-separated endorsements"
    )
    return verify_signature(public_key, block_hash.encode("utf-8"), signature)


def trailing_endorsements(block: Block) -> list[dict[str, object]]:
    """Return details of the contiguous consensus_finalization tail, in order."""
    events = block.to_event_list()
    endorsements: list[dict[str, object]] = []
    for event in reversed(events):
        if event.get("event") != "consensus_finalization":
            break
        details = event.get("details")
        endorsements.append(details if isinstance(details, dict) else {})
    endorsements.reverse()
    return endorsements


def strip_endorsements(block: Block) -> Block:
    """Return the block without its trailing endorsement events."""
    events = block.to_event_list()
    end: int = len(events)
    while end > 0 and events[end - 1].get("event") == "consensus_finalization":
        end -= 1
    if end == len(events):
        return block
    return Block(
        index=block.index,
        events=events[:end],
        timestamp=block.timestamp,
        previous_hash=block.previous_hash,
        nonce=block.nonce,
        creator_id=block.creator_id,
    )


def endorsement_event(
    block: Block, leader_id: str, signature: str, validators_count: int, view: int = 0,
) -> dict[str, object]:
    details: dict[str, object] = {
        "consensus_type": "proof_of_federation",
        "leader_id": leader_id,
        "signature": signature,
        "block_hash": block.hash,
        "validators_count": validators_count,
        "round": block.index,
        "finalized_at": time.time(),
    }
    if view:
        details["view"] = view
    return {"event": "consensus_finalization", "timestamp": time.time(), "details": details}


def create_federation_signature(block: Block, signing_key: SigningKey | None, view: int = 0) -> str:
    """Create an Ed25519 federation signature for the block.

    Signs a domain-separated endorsement message for the block.

    Args:
        block: Block to sign.
        signing_key: Ed25519 signing key of the leader.

    Returns:
        Hex-encoded Ed25519 signature, or empty string if no signing key.
    """
    if signing_key is None:
        logger.warning("No signing key configured for PoF — cannot sign block %d", block.index)
        return ""
    message = endorsement_message(block.hash, block.index, view)
    signed = signing_key.sign(message)
    return signed.signature.hex()


def required_quorum(
    total_validators: int, manually_required: int | None
) -> int:
    """Calculate the required number of signatures for a quorum."""
    if manually_required is not None:
        return manually_required
    return (total_validators * 2) // 3 + 1


def is_signature_valid(
    sig_entry: dict[str, str],
    message: bytes,
    validators: list[str],
    validator_metadata: Mapping[str, Mapping[str, object]],
    seen_public_keys: set[str]
) -> bool:
    """Validate a single signature from the signatures list."""
    validator_id = sig_entry.get("validator_id")
    signature = sig_entry.get("signature")

    if not validator_id or not signature:
        return False

    if validator_id not in validators:
        return False

    public_key = validator_metadata.get(validator_id, {}).get("public_key")
    if not isinstance(public_key, str) or not public_key:
        return False

    if public_key in seen_public_keys:
        return False

    return verify_signature(public_key, message, signature)


def endorsement_defect(
    details: Mapping[str, object],
    unsigned: Block,
    validator_metadata: Mapping[str, Mapping[str, object]],
    settings_obj: Settings | None = None,
) -> str | None:
    """Return why an endorsement does not count for the unsigned block, or None if it is valid."""
    leader_id = details.get("leader_id")
    if not isinstance(leader_id, str) or leader_id not in validator_metadata:
        return "from an unknown leader"
    if details.get("consensus_type") != "proof_of_federation":
        return "with an invalid consensus type"
    signature = details.get("signature")
    if not isinstance(signature, str) or not signature:
        return "without a signature"
    if details.get("block_hash") != unsigned.hash:
        return "for another hash"
    round_value = details.get("round")
    if type(round_value) is not int or round_value != unsigned.index:
        return "for another round"
    view = endorsement_view(details)
    if view is None:
        return "for an invalid view"
    public_key = validator_metadata[leader_id].get("public_key")
    if not isinstance(public_key, str) or not public_key:
        return "without a public key"
    if not signature_matches(
        public_key, unsigned.hash, unsigned.index, signature, view=view, settings_obj=settings_obj
    ):
        return "with an invalid signature"
    return None


def verify_block_quorum(
    block: Block,
    validator_metadata: Mapping[str, Mapping[str, object]],
    signer_id: str | None = None,
    required_count: int | None = None,
    settings_obj: Settings | None = None,
) -> bool:
    """Verify trailing leader endorsements form a quorum over the block payload.

    Distinct valid endorsements are counted and invalid endorsements are
    skipped; the collected distinct valid endorsements must reach
    required_count (default: 2n/3 + 1 of validator_metadata).
    """
    endorsements = trailing_endorsements(block)
    if not endorsements:
        logger.warning("Block %d has no federation endorsements — rejecting", block.index)
        return False
    if signer_id is not None and endorsements[0].get("leader_id") != signer_id:
        return False
    required = required_quorum(len(validator_metadata), required_count)
    unsigned = strip_endorsements(block)
    view = endorsement_view(endorsements[0])
    seen: set[object] = set()
    for details in endorsements:
        leader_id = details.get("leader_id")
        defect = (
            "that repeats a leader" if leader_id in seen
            else "for another view" if endorsement_view(details) != view
            else endorsement_defect(details, unsigned, validator_metadata, settings_obj)
        )
        if defect is not None:
            logger.warning(
                "Block %d skipping federation endorsement %s (leader %r)",
                block.index, defect, leader_id,
            )
            continue
        seen.add(leader_id)
    if signer_id is not None and signer_id not in seen:
        logger.warning(
            "Block %d lacks a valid endorsement from scheduled leader %s",
            block.index, signer_id,
        )
        return False
    if len(seen) < required:
        logger.warning(
            "Block %d quorum endorsements %d below required %d",
            block.index, len(seen), required,
        )
        return False
    return True
