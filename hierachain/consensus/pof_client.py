"""Collect PoF leader endorsements from peer nodes over HTTP."""

import logging
import os
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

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

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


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


def _token_for_leader(token: str | Mapping[str, str], leader_id: str) -> str:
    if isinstance(token, Mapping):
        value = token.get(leader_id, "")
        return value if isinstance(value, str) else ""
    if isinstance(token, str):
        return token
    return ""


def _is_http_non_loopback(base_url: str) -> bool:
    parsed = urlparse(base_url)
    if parsed.scheme.lower() != "http":
        return False
    return (parsed.hostname or "").lower() not in _LOOPBACK_HOSTS


def _tls_verify() -> bool | str:
    configured = os.getenv("HRC_POF_TLS_CA_FILE", "").strip()
    return configured or True


def _peer_config() -> tuple[dict[str, str], dict[str, str]]:
    validators = validators_from_env()
    peer_urls = {
        leader_id: entry.get("base_url", "")
        for leader_id, entry in validators.items()
    }
    global_token = get_settings().POF_TRANSPORT_TOKEN
    tokens = {
        leader_id: entry.get("transport_token", "") or global_token
        for leader_id, entry in validators.items()
    }
    return peer_urls, tokens


def _fetch_peer_endorsement(
    consensus: ProofOfFederation,
    unsigned: Block,
    block: Block,
    chain_name: str,
    leader_id: str,
    base_url: str,
    token: str,
    timeout: float,
    previous_block: Block | None = None,
) -> Block | None:
    request_body: dict[str, object] = {
        "chain_name": chain_name,
        "block": block.to_dict(),
    }
    if previous_block is not None:
        request_body["previous_block"] = previous_block.to_dict()
    try:
        response = httpx.post(
            f"{base_url.rstrip('/')}/internal/pof/endorse",
            json=request_body,
            headers={"X-PoF-Token": token},
            timeout=timeout,
            verify=_tls_verify(),
        )
    except httpx.RequestError as exc:
        logger.warning("PoF endorsement request to %s failed: %s", leader_id, exc)
        return None
    if response.status_code != 200:
        logger.warning(
            "PoF endorsement from %s rejected with HTTP %s",
            leader_id, response.status_code,
        )
        return None
    try:
        payload = response.json()
    except ValueError:
        logger.warning("PoF endorsement from %s returned invalid JSON", leader_id)
        return None
    if not isinstance(payload, dict):
        logger.warning("PoF endorsement from %s returned an invalid payload", leader_id)
        return None
    if payload.get("leader_id") != leader_id:
        logger.warning(
            "PoF endorsement from %s returned payload for unexpected leader %s",
            leader_id, payload.get("leader_id"),
        )
        return None
    if payload.get("consensus_type") != "proof_of_federation":
        logger.warning(
            "PoF endorsement from %s returned payload for another consensus type",
            leader_id,
        )
        return None
    if consensus.verify_endorsement_signature(payload, unsigned) is not True:
        logger.warning("PoF endorsement from %s failed signature verification", leader_id)
        return None
    return _endorsed_copy(unsigned, payload)


def collect_endorsements(
    consensus: ProofOfFederation,
    block: Block,
    chain_name: str,
    peer_urls: Mapping[str, str],
    token: str | Mapping[str, str],
    timeout: float = 2.0,
    previous_block: Block | None = None,
) -> Block:
    """Request endorsements from configured peers and assemble a quorum block."""
    unsigned = _strip_endorsements(block)
    endorsed_ids = {
        str(details.get("leader_id"))
        for details in _trailing_endorsements(block)
    }
    eligible: list[tuple[str, str]] = []
    for leader_id, base_url in sorted(peer_urls.items()):
        if leader_id in endorsed_ids or not base_url:
            continue
        if _is_http_non_loopback(base_url):
            logger.warning(
                "PoF endorsement from %s skipped over non-loopback HTTP", leader_id
            )
            continue
        eligible.append((leader_id, base_url))
    endorsed_blocks = [block]
    if eligible:
        with ThreadPoolExecutor(max_workers=min(len(eligible), 8)) as executor:
            futures = [
                executor.submit(
                    _fetch_peer_endorsement,
                    consensus,
                    unsigned,
                    block,
                    chain_name,
                    leader_id,
                    base_url,
                    _token_for_leader(token, leader_id),
                    timeout,
                    previous_block,
                )
                for leader_id, base_url in eligible
            ]
            for future in futures:
                endorsed = future.result()
                if endorsed is not None:
                    endorsed_blocks.append(endorsed)
    return consensus.assemble_quorum_block(block, *endorsed_blocks)


def finalize_with_quorum(
    consensus: ProofOfFederation,
    block: Block,
    chain_name: str,
    timeout: float = 2.0,
    previous_block: Block | None = None,
) -> Block:
    own_id = consensus.own_leader_id()
    if own_id is None:
        finalized = block
    else:
        try:
            finalized = consensus.finalize_block(block, own_id)
        except RuntimeError:
            if consensus.get_current_leader(block.index) == own_id:
                raise
            finalized = block
    peer_urls, tokens = _peer_config()
    return collect_endorsements(
        consensus, finalized, chain_name, peer_urls, tokens, timeout, previous_block
    )


def _append_once(
    base_url: str,
    chain_name: str,
    block: Block,
    token: str,
    timeout: float,
) -> tuple[int, int | None]:
    try:
        response = httpx.post(
            f"{base_url.rstrip('/')}/internal/pof/append",
            json={"chain_name": chain_name, "block": block.to_dict()},
            headers={"X-PoF-Token": token},
            timeout=timeout,
            verify=_tls_verify(),
        )
    except httpx.RequestError as exc:
        logger.warning("PoF append to %s failed: %s", base_url, exc)
        return 0, None
    tip_index: int | None = None
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        raw_tip = payload.get("tip_index")
        if isinstance(raw_tip, int) and not isinstance(raw_tip, bool):
            tip_index = raw_tip
    return response.status_code, tip_index


def _push_to_peer(
    chain_blocks: Sequence[Block],
    target: Block,
    chain_name: str,
    leader_id: str,
    base_url: str,
    token: str,
    timeout: float,
) -> None:
    blocks_by_index = {block.index: block for block in chain_blocks}
    if target.index not in blocks_by_index:
        blocks_by_index[target.index] = target
    current = target
    for _ in range(len(chain_blocks) + 2):
        status_code, tip_index = _append_once(
            base_url, chain_name, current, token, timeout
        )
        if status_code == 200:
            if current.index >= target.index:
                return
            current = target
            continue
        if tip_index is None or tip_index >= current.index:
            logger.warning(
                "PoF append to %s rejected with HTTP %s at height %d",
                leader_id,
                status_code,
                current.index,
            )
            return
        next_block = blocks_by_index.get(tip_index + 1)
        if next_block is None:
            logger.warning(
                "PoF append to %s missing block at height %d for catch-up",
                leader_id,
                tip_index + 1,
            )
            return
        current = next_block


def push_finalized_block(
    consensus: ProofOfFederation,
    chain_blocks: Sequence[Block],
    target: Block,
    chain_name: str,
    peer_urls: Mapping[str, str],
    token: str | Mapping[str, str],
    timeout: float = 5.0,
) -> None:
    own_id = consensus.own_leader_id()
    eligible: list[tuple[str, str]] = []
    for leader_id, base_url in sorted(peer_urls.items()):
        if leader_id == own_id or not base_url:
            continue
        if _is_http_non_loopback(base_url):
            logger.warning("PoF append to %s skipped over non-loopback HTTP", leader_id)
            continue
        eligible.append((leader_id, base_url))
    if not eligible:
        return
    with ThreadPoolExecutor(max_workers=min(len(eligible), 8)) as executor:
        futures = [
            executor.submit(
                _push_to_peer,
                chain_blocks,
                target,
                chain_name,
                leader_id,
                base_url,
                _token_for_leader(token, leader_id),
                timeout,
            )
            for leader_id, base_url in eligible
        ]
        for future in futures:
            future.result()


def push_finalized_block_from_env(
    consensus: ProofOfFederation,
    chain_blocks: Sequence[Block],
    target: Block,
    chain_name: str,
    timeout: float = 5.0,
) -> None:
    peer_urls, tokens = _peer_config()
    push_finalized_block(
        consensus, chain_blocks, target, chain_name, peer_urls, tokens, timeout
    )
