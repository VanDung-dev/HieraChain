"""
Blockchain Signature Verification Script
----------------------------------------
This script performs a cryptographic audit of the blockchain.
It verifies:
1. Block creator signatures (if available)
2. Event issuer signatures (on every event in every block)

Usage:
    python scripts/security/signature_verify.py [--db connection_string] [--limit N]
"""

import argparse
import logging
import os
import sys

# Ensure hierachain package is in path
sys.path.append(os.getcwd())

from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter
from hierachain.core.block import Block
from hierachain.core.block_verifier import BlockVerifier
from hierachain.security.verify.signature_verifier import SignatureVerifier

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("SigAudit")


def _connect_backend(connection_string: str | None) -> SQLiteAdapter | None:
    try:
        return SQLiteAdapter(connection_string or "hierachain.db")
    except Exception as e:
        logger.critical("Failed to connect to storage: %s", e)
        return None


def _determine_start_index(tip_index: int, limit: int) -> int:
    if limit > 0 and tip_index > limit:
        start_index = tip_index - limit + 1
        logger.info(
            f"Verifying last {limit} blocks (Index {start_index} to {tip_index})"
        )
        return start_index
    logger.info(f"Verifying all blocks (Index 0 to {tip_index})")
    return 0


def _init_stats() -> dict[str, int]:
    return {
        "blocks_checked": 0,
        "blocks_valid": 0,
        "blocks_invalid_sig": 0,
        "blocks_no_sig": 0,
        "events_checked": 0,
        "events_valid": 0,
        "events_invalid": 0,
        "events_no_sig": 0,
    }


def _verify_block_signature(block: Block, block_verifier: BlockVerifier, stats: dict) -> None:
    if hasattr(block, "signature") and block.signature:
        res = block_verifier.verify_block_signature(block)
        if res.is_valid:
            stats["blocks_valid"] += 1
        else:
            logger.error(
                f"❌ Block {block.index} signature invalid: {res.message}"
            )
            stats["blocks_invalid_sig"] += 1
    else:
        stats["blocks_no_sig"] += 1


def _verify_event_signatures(
    block: Block, sig_verifier: SignatureVerifier, stats: dict
) -> None:
    events_list = block.to_event_list()
    for event in events_list:
        stats["events_checked"] += 1
        signature = event.get("signature")
        details = event.get("details", {})
        public_key = (
            details.get("public_key") if isinstance(details, dict) else None
        )
        if not public_key and not signature:
            stats["events_no_sig"] += 1
            continue
        if not public_key:
            logger.debug(
                f"Event {event.get('event_id')} has sig but no public key found."
            )
            stats["events_no_sig"] += 1
            continue
        if sig_verifier.verify_event_signature(event, public_key):
            stats["events_valid"] += 1
        else:
            logger.error(
                "❌ Event "
                f"{event.get('event_id', '?')} in Block {block.index} "
                "has INVALID signature."
            )
            stats["events_invalid"] += 1


def _process_block_index(
    index: int,
    backend: SQLiteAdapter,
    block_verifier: BlockVerifier,
    sig_verifier: SignatureVerifier,
    stats: dict,
    chain_name: str | None = None,
) -> None:
    block_dict = backend.get_block_by_index(index, chain_name)
    if not block_dict:
        logger.error(f"Missing block at index {index}")
        return
    try:
        block = Block.from_dict(block_dict)
        stats["blocks_checked"] += 1
        _verify_block_signature(block, block_verifier, stats)
        _verify_event_signatures(block, sig_verifier, stats)
    except Exception as e:
        logger.error(f"Error processing block {index}: {e}")


def _log_stats(stats: dict) -> None:
    logger.info("-" * 40)
    logger.info("AUDIT COMPLETE")
    logger.info("-" * 40)
    logger.info(f"Blocks Checked:      {stats['blocks_checked']}")
    logger.info(f"  - Valid Sig:       {stats['blocks_valid']}")
    logger.info(f"  - Invalid Sig:     {stats['blocks_invalid_sig']}")
    logger.info(f"  - No Sig/Skipped:  {stats['blocks_no_sig']}")
    logger.info("-" * 40)
    logger.info(f"Events Checked:      {stats['events_checked']}")
    logger.info(f"  - Valid:           {stats['events_valid']}")
    logger.info(f"  - Invalid:         {stats['events_invalid']}")
    logger.info(f"  - No Key/Sig:      {stats['events_no_sig']}")


def run_signature_audit(
    connection_string: str | None = None, limit: int = 0, chain_name: str | None = None
) -> None:
    """Run the signature audit."""
    logger.info("Starting Cryptographic Signature Audit...")
    backend = _connect_backend(connection_string)
    if backend is None:
        return
    block_verifier = BlockVerifier(strict_mode=True)
    sig_verifier = SignatureVerifier()
    latest_block_dict = backend.get_latest_block(chain_name)
    if not latest_block_dict:
        logger.info("Database empty.")
        backend.close()
        return
    tip_index = latest_block_dict["index"]
    start_index = _determine_start_index(tip_index, limit)
    stats = _init_stats()
    for i in range(start_index, tip_index + 1):
        _process_block_index(i, backend, block_verifier, sig_verifier, stats, chain_name)
    backend.close()
    _log_stats(stats)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="HieraChain Signature Audit")
    parser.add_argument("--db", type=str, help="SQLite database path", default=None)
    parser.add_argument("--limit", type=int, help="Check only last N blocks", default=0)
    parser.add_argument("--chain", type=str, help="Chain name to audit", default=None)
    args = parser.parse_args()

    run_signature_audit(args.db, args.limit, args.chain)
