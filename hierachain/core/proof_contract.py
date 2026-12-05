from collections.abc import Iterator
from typing import Any

from hierachain.core.event_contract import bound_internal_event_id


def has_unanchored_events(sub_chain: Any, anchored_index: int) -> bool:
    blocks = sub_chain.chain
    anchored_hash = getattr(blocks[anchored_index], "hash", None) if 0 <= anchored_index < len(blocks) else None
    for index in range(len(blocks) - 1, max(0, anchored_index), -1):
        events = sub_chain.chain[index].to_event_list()
        if events and events[-1].get("event") == "consensus_finalization":
            events.pop()
        for event in events:
            if event.get("event") != "proof_submitted" or event.get("entity_id") != sub_chain.name:
                return True
            details = event.get("details")
            if not isinstance(details, dict) or details.get("block_index") != anchored_index:
                return True
            proof_hash = details.get("proof_hash")
            if not isinstance(proof_hash, str) or proof_hash != anchored_hash:
                return True
            if not is_proof_acknowledgement(event):
                return True
    return False


def proof_covered_block(sub_chain: Any, proof: dict[str, Any]) -> Any | None:
    tip = sub_chain.get_latest_block()
    proof_hash = proof.get("proof_hash")
    if tip is None or not isinstance(proof_hash, str):
        return None
    if proof_hash == tip.hash:
        return tip
    index = proof.get("latest_block_index")
    if type(index) is not int or not 0 <= index < tip.index or index >= len(sub_chain.chain):
        return None
    block = sub_chain.chain[index]
    if getattr(block, "hash", None) == proof_hash and not has_unanchored_events(sub_chain, index):
        return block
    return None


def proof_acknowledgement_id(name: str, block_index: int, block_hash: str, *, replacement: bool = False) -> str:
    prefix = "proof-submitted-v2" if replacement else "proof-submitted"
    return bound_internal_event_id(f"{prefix}:{name}:{block_index}:{block_hash}")


def is_proof_acknowledgement(event: dict[str, Any]) -> bool:
    details = event.get("details")
    name = event.get("entity_id")
    if event.get("event") != "proof_submitted" or not isinstance(details, dict) or not isinstance(name, str):
        return False
    index = details.get("block_index")
    proof_hash = details.get("proof_hash")
    if type(index) is not int or not isinstance(proof_hash, str):
        return False
    return event.get("event_id") in {
        proof_acknowledgement_id(name, index, proof_hash),
        proof_acknowledgement_id(name, index, proof_hash, replacement=True),
    }


def iter_proof_events(main_chain: Any, sub_chain_name: str) -> Iterator[dict[str, Any]]:
    pending = getattr(main_chain, "pending_events", None)
    if isinstance(pending, list):
        yield from reversed(pending)
    chain = getattr(main_chain, "chain", None)
    if isinstance(chain, list):
        proof_index = getattr(main_chain, "proof_index", None)
        indices = (
            proof_index.get(sub_chain_name, ())
            if isinstance(proof_index, dict) and getattr(main_chain, "proof_storage", None) is not None
            else range(len(chain))
        )
        for index in reversed(indices):
            block = chain[index]
            events = (
                block.to_event_list() if callable(getattr(block, "to_event_list", None)) else getattr(block, "events", [])
            )
            if isinstance(events, list):
                yield from reversed(events)


def find_proof_at_index(main_chain: Any, sub_chain_name: str, block_index: int) -> dict[str, Any] | None:
    for event in iter_proof_events(main_chain, sub_chain_name):
        details = event.get("details")
        metadata = event.get("metadata")
        if (
            event.get("event") == "proof_submission"
            and isinstance(details, dict)
            and details.get("sub_chain_name") == sub_chain_name
            and isinstance(metadata, dict)
            and metadata.get("latest_block_index") == block_index
        ):
            return event
    return None
