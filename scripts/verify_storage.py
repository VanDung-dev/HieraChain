"""
This script verifies the persistence of SQLiteAdapter by simulating the ordering service
saving blocks and then verifying that the blocks can be retrieved after the backend is closed and reopened.
"""

import logging
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter

# Setup logger
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(message)s')
logger = logging.getLogger("VerifyPersistence")

def run_verification() -> None:
    chain_name = "storage-verification"
    with TemporaryDirectory(prefix="hrc-storage-") as directory:
        database_path = Path(directory) / "verification.db"
        with closing(SQLiteAdapter(str(database_path))) as writer:
            for index in range(10):
                timestamp = time.time()
                saved = writer.save_block({
                    "chain_name": chain_name,
                    "index": index,
                    "hash": f"hash_{index}",
                    "previous_hash": f"hash_{index - 1}" if index else "0",
                    "timestamp": timestamp,
                    "events": [{
                        "entity_id": f"item-{index}",
                        "event": "created",
                        "timestamp": timestamp,
                        "details": {"value": index},
                    }],
                })
                if not saved:
                    raise RuntimeError(f"Could not persist block {index}")

        with closing(SQLiteAdapter(str(database_path))) as reader:
            latest = reader.get_latest_block(chain_name)
            if latest is None or latest["index"] != 9:
                raise RuntimeError("Expected latest block index 9 after reopening SQLite")

            stored = reader.get_block_by_index(5, chain_name)
            if stored is None or stored["hash"] != "hash_5" or len(stored["events"]) != 1:
                raise RuntimeError("Could not retrieve block 5 and its event after reopening SQLite")

        logger.info("Verified SQLite persistence after reopening (%d bytes).", database_path.stat().st_size)

if __name__ == "__main__":
    run_verification()
