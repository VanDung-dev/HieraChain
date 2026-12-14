"""Collect PoF leader endorsements from peer nodes over HTTP."""

import logging
import time
from collections.abc import Mapping

import httpx

from hierachain.config.settings import get_settings
from hierachain.consensus.proof_of_federation import (
    ProofOfFederation,
    _strip_endorsements,
    _trailing_endorsements,
    validators_from_env,
)
from hierachain.core.block import Block

logger = logging.getLogger(__name__)


def _endorsed_copy(block: Block, details: dict[str, object]) -> Block:
    events = block.to_event_list()
    finalized_at = details.get("finalized_at")
    events.append({
        "event": "consensus_finalization",
        "timestamp": finalized_at if isinstance(finalized_at, (int, float)) else time.time(),
        "details": details,
    })
    return Block(
        index=block.index,
        previous_hash=block.previous_hash,
        timestamp=block.timestamp,
        events=events,
        nonce=block.nonce,
        creator_id=block.creator_id,
    )


def collect_endorsements(
    consensus: ProofOfFederation,
    block: Block,
    chain_name: str,
    peer_urls: Mapping[str, str],
    token: str,
    timeout: float = 2.0,
) -> Block:
    """Request endorsements from configured peers and assemble a quorum block."""
    unsigned = _strip_endorsements(block)
    endorsed_ids = {
        str(details.get("leader_id"))
        for details in _trailing_endorsements(block)
    }
    endorsed_blocks = [block]
    for leader_id, base_url in sorted(peer_urls.items()):
        if leader_id in endorsed_ids or not base_url:
            continue
        try:
            response = httpx.post(
                f"{base_url.rstrip('/')}/internal/pof/endorse",
                json={
                    "chain_name": chain_name,
                    "block": block.to_dict(),
                },
                headers={"X-PoF-Token": token},
                timeout=timeout,
            )
        except httpx.RequestError as exc:
            logger.warning("PoF endorsement request to %s failed: %s", leader_id, exc)
            continue
        if response.status_code != 200:
            logger.warning(
                "PoF endorsement from %s rejected with HTTP %s",
                leader_id, response.status_code,
            )
            continue
        try:
            payload = response.json()
        except ValueError:
            continue
        if not isinstance(payload, dict):
            continue
        endorsed_blocks.append(_endorsed_copy(unsigned, payload))
    return consensus.assemble_quorum_block(block, *endorsed_blocks)


def finalize_with_quorum(
    consensus: ProofOfFederation, block: Block, chain_name: str, timeout: float = 2.0,
) -> Block:
    own_id = consensus.own_leader_id()
    finalized = (
        consensus.finalize_block(block, own_id) if own_id is not None else block
    )
    validators = validators_from_env()
    peer_urls = {
        leader_id: entry.get("base_url", "")
        for leader_id, entry in validators.items()
    }
    token = get_settings().POF_TRANSPORT_TOKEN
    return collect_endorsements(consensus, finalized, chain_name, peer_urls, token, timeout)
