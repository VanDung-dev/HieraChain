"""
Blockchain Integrity Verification Script
----------------------------------------
This script performs a structural integrity check of the blockchain data stored
in the SQL backend. It verifies:
1. Block hashes (re-computed vs stored)
2. Merkle roots
3. Chain links (previous_hash continuity)
4. Block sequence (index continuity)

Usage:
    python scripts/security/chain_integrity_verify.py [connection_string]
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

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("ChainIntegrity")

def load_chain_from_db(backend: SQLiteAdapter, chain_name: str | None = None) -> list[Block]:
    """
    Load all blocks from the database and convert to Block objects.
    Note: For very large chains, this should be paginated/streamed.
    """
    logger.info("Loading blockchain from database...")

    chain: list[Block] = []
    latest_block_dict = backend.get_latest_block(chain_name)
    if not latest_block_dict:
        logger.warning("Database appears empty (no blocks found).")
        return []

    tip_index = latest_block_dict["index"]
    logger.info("Chain tip index: %s", tip_index)

    for i in range(tip_index + 1):
        block_dict = backend.get_block_by_index(i, chain_name)
        if not block_dict:
            logger.error("Gap in chain! Missing block at index %s", i)
            break
        try:
            chain.append(Block.from_dict(block_dict))
        except Exception as e:
            logger.error("Failed to reconstruct block at index %s: %s", i, e)
            break

    return chain


def verify_integrity(connection_string: str | None = None, chain_name: str | None = None) -> None:
    """Run the integrity verification."""
    logger.info("Starting Chain Integrity Verification...")

    try:
        backend = SQLiteAdapter(connection_string or "hierachain.db")
    except Exception as e:
        logger.critical("Failed to connect to storage: %s", e)
        return

    chain = load_chain_from_db(backend, chain_name)
    backend.close()
    
    if not chain:
        logger.info("No blocks to verify.")
        return

    logger.info(f"Loaded {len(chain)} blocks. Verifying...")

    verifier = BlockVerifier(strict_mode=False) # Non-strict for basic integrity
    
    # Run verification
    result = verifier.verify_chain(chain)
    
    # Report results
    if result.is_valid:
        logger.info("✅ CHAIN INTEGRITY VERIFIED")
        logger.info(f"Summary: {result.message}")
    else:
        logger.error("❌ CHAIN VERIFICATION FAILED")
        logger.error(f"Reason: {result.message}")
        invalid_blocks = result.details.get("invalid_blocks") if result.details is not None else None
        if isinstance(invalid_blocks, list):
            logger.error("\nInvalid Blocks Details:")
            for error in invalid_blocks:
                if isinstance(error, dict):
                    logger.error(f"  - Block {error['index']}: {error['errors']}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Verify HieraChain Integrity")
    parser.add_argument("--db", type=str, help="SQLite database path", default=None)
    parser.add_argument("--chain", type=str, help="Chain name to verify", default=None)
    args = parser.parse_args()

    verify_integrity(args.db, args.chain)
