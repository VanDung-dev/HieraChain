"""
Block implementation for HieraChain Ledger.

This module implements the Block class following the Ledger guidelines:
- Blocks contain multiple events, not one event per block
- Never equate a block with an entity
- Events are domain-specific operations with metadata
"""

import hashlib
import logging
import time
from collections.abc import Mapping, Sequence
from typing import TypeVar, cast

import pyarrow as pa
import pyarrow.compute as pc

from hierachain.config.serialization import loads_json, require_json_object, require_json_string
from hierachain.core.block_contract import BlockHeader, calculate_block_hash
from hierachain.core.merkle_tree import MerkleTree, serialize_event_payload

logger = logging.getLogger(__name__)
_Value = TypeVar("_Value")


class BlockSnapshot(BlockHeader):
    events: list[dict[str, object]]
    hash: str
    signature: str | None


class Block:
    """
    Block class using Apache Arrow for high-performance event storage.

    Data Consistency:
    - Events are stored internally as a `pyarrow.Table`.
    - `self.events` property exposes this Table.
    - Hashing uses strict JSON canonicalization.
    """
    __slots__ = (
        '_events',
        'creator_id',
        'hash',
        'index',
        'merkle_root',
        'nonce',
        'previous_hash',
        'signature',
        'timestamp',
    )
    _events: pa.Table
    merkle_root: str

    def __init__(
        self,
        index: int,
        events: Sequence[Mapping[str, object]] | pa.Table,
        timestamp: float | None = None,
        previous_hash: str = "",
        nonce: int = 0,
        merkle_root: str | None = None,
        creator_id: str | None = None,
        signature: str | None = None
    ) -> None:
        self.index: int = index
        self.timestamp: float = time.time() if timestamp is None else timestamp
        self.previous_hash: str = previous_hash
        self.nonce: int = nonce
        self.creator_id: str | None = creator_id
        self.signature: str | None = signature

        # Handle events based on input type
        if isinstance(events, pa.Table):
            self._events = events
            self.merkle_root = merkle_root if merkle_root is not None else calculate_merkle_from_arrow(self._events)
        else:
            if merkle_root is not None:
                self.merkle_root = merkle_root
                self._events = convert_events_to_arrow(events)
            else:
                processed, data_list = _prepare_events(events)
                self.merkle_root = calculate_merkle_from_data(data_list)
                self._events = _build_arrow_from_processed(processed)

        self.hash: str = self.calculate_hash()

    @property
    def events(self) -> pa.Table:
        """Access events as an Arrow Table."""
        return self._events

    def event_count(self) -> int:
        return self._events.num_rows

    def short_hash(self, length: int = 16) -> str:
        if not self.hash:
            return "None"
        return self.hash[:length]

    def filter_events(self, filter_expr: pc.Expression) -> list[dict[str, object]]:
        return table_to_list_of_dicts(self._events.filter(filter_expr))

    def concat_event_table(self, extra: pa.Table) -> pa.Table:
        return pa.concat_tables([self._events, extra])

    def update_ordering_position(self, index: int, previous_hash: str, creator_id: str) -> None:
        self.index = index
        self.previous_hash = previous_hash
        self.creator_id = creator_id
        self.hash = self.calculate_hash()

    def refresh_header(self, timestamp: float | None = None) -> None:
        if timestamp is not None:
            self.timestamp = timestamp
        self.hash = self.calculate_hash()

    def adopt_creator(self, creator_id: str | None) -> None:
        self.creator_id = creator_id
        self.hash = self.calculate_hash()

    def attach_signature(self, signature: str) -> None:
        if not isinstance(signature, str) or not signature:
            raise ValueError("Block signature must be a non-empty string")
        self.signature = signature

    def calculate_merkle_root(self) -> str:
        """Calculate the Merkle Root of the block's events."""
        return calculate_merkle_from_arrow(self._events)

    def calculate_hash(self) -> str:
        """Calculate the hash of the block."""
        return calculate_block_hash(
            index=self.index,
            timestamp=self.timestamp,
            previous_hash=self.previous_hash,
            nonce=self.nonce,
            merkle_root=self.merkle_root,
            creator_id=self.creator_id,
        )

    def get_events_by_entity(self, entity_id: str) -> list[dict[str, object]]:
        """Get all events for a specific entity using Arrow filtering."""
        filtered = self.events.filter(pc.field("entity_id") == entity_id)
        return table_to_list_of_dicts(filtered)

    def get_events_by_type(self, event_type: str) -> list[dict[str, object]]:
        """Get all events of a specific type."""
        filtered = self.events.filter(pc.field("event") == event_type)
        return table_to_list_of_dicts(filtered)

    def to_event_list(self) -> list[dict[str, object]]:
        """Return an independent event snapshot of the verified Arrow data."""
        return table_to_list_of_dicts(self.events)

    def validate_structure(self) -> bool:
        """
        Validate the block structure.

        Returns:
            Checks if the internal event table conforms to the schema.
        """
        if not isinstance(self._events, pa.Table):
            return False

        # Verify schema matches expected Event Schema
        required = ['entity_id', 'event', 'timestamp']
        
        names = self.events.column_names
        for r in required:
            if r not in names:
                return False
        
        return True

    def to_dict(self) -> BlockSnapshot:
        """
        Convert block to dictionary representation.
        
        Returns:
            Dictionary representation of the block
        """
        return {
            "index": self.index,
            "events": self.to_event_list(),
            "timestamp": self.timestamp,
            "previous_hash": self.previous_hash,
            "nonce": self.nonce,
            "merkle_root": self.merkle_root,
            "hash": self.hash,
            "creator_id": self.creator_id,
            "signature": self.signature
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> 'Block':
        """
        Create a Block instance from dictionary data.

        Args:
            data: Dictionary containing block data

        Returns:
            Block instance
        """
        index = data["index"]
        timestamp = data["timestamp"]
        nonce = data.get("nonce", 0)
        event_data = data["events"]
        if not isinstance(index, int) or not isinstance(nonce, int):
            raise TypeError("Block index and nonce must be integers")
        if timestamp is not None and not isinstance(timestamp, (int, float)):
            raise TypeError("Block timestamp must be numeric")
        if isinstance(event_data, pa.Table):
            events: Sequence[Mapping[str, object]] | pa.Table = event_data
        elif isinstance(event_data, (list, tuple)) and all(isinstance(event, Mapping) for event in event_data):
            events = cast(Sequence[Mapping[str, object]], event_data)
        else:
            raise TypeError("Block events must contain event objects")
        merkle_root = data.get("merkle_root")
        creator_id = data.get("creator_id")
        signature = data.get("signature")
        block = cls(
            index=index,
            events=events,
            timestamp=timestamp,
            previous_hash=require_json_string(data["previous_hash"]),
            nonce=nonce,
            merkle_root=None if merkle_root is None else require_json_string(merkle_root),
            creator_id=None if creator_id is None else require_json_string(creator_id),
            signature=None if signature is None else require_json_string(signature),
        )
        # Verify integrity: recalculate hash and compare with stored hash
        stored_hash = data.get("hash")
        if isinstance(stored_hash, str) and block.hash != stored_hash:
            raise ValueError(
                f"Block hash MISMATCH! index={block.index} "
                f"stored={stored_hash[:16]} computed={block.hash[:16]}"
            )
        return block

    @classmethod
    def from_verified_dict(cls, data: Mapping[str, object]) -> 'Block':
        """Build a block through ``__init__`` and verify stored merkle/hash.

        Used for persisted blocks: fields are decoded with strict JSON
        decoders and the Merkle root is recomputed from events (never
        trusted from storage) before comparing with the stored values.
        """
        from hierachain.config.serialization import (
            require_json_float,
            require_json_int,
            require_json_list,
            require_json_object,
            require_optional_json_string,
        )

        raw_events = require_json_list(data["events"])
        events = [require_json_object(event) for event in raw_events]
        block = cls(
            index=require_json_int(data["index"]),
            events=events,
            timestamp=require_json_float(data["timestamp"]),
            previous_hash=require_json_string(data["previous_hash"]),
            nonce=require_json_int(data.get("nonce", 0)),
            creator_id=require_optional_json_string(data.get("creator_id")),
            signature=require_optional_json_string(data.get("signature")),
        )
        stored_merkle = require_optional_json_string(data.get("merkle_root"))
        if stored_merkle is not None and stored_merkle != block.merkle_root:
            raise ValueError(
                f"Block Merkle root MISMATCH! block={block.index} "
                f"stored={stored_merkle[:16]} computed={block.merkle_root[:16]}"
            )
        stored_hash = require_optional_json_string(data.get("hash"))
        if stored_hash is not None and stored_hash != block.hash:
            raise ValueError(
                f"Block hash MISMATCH! block={block.index} "
                f"stored={stored_hash[:16]} computed={block.hash[:16]}"
            )
        return block

    def __str__(self) -> str:
        """String representation of the block."""
        return (
            f"Block(index={self.index}, "
            f"events={len(self._events)}, "
            f"hash={self.hash[:10]}...)"
        )

    def __repr__(self) -> str:
        """Detailed string representation of the block."""
        return (
            f"Block(index={self.index}, "
            f"events={len(self._events)}, "
            f"hash={self.hash})"
        )


def _process_event_details(details: object) -> list[object]:
    """Process details field for Arrow Map<String, String> conversion."""
    if isinstance(details, dict):
        return [(k, str(v)) for k, v in details.items()]
    if isinstance(details, list):
        return details
    return []


def _convert_events_to_arrow(events_list: Sequence[Mapping[str, object]]) -> pa.Table:
    """Convert list of dicts to Arrow Table."""
    processed, _ = _prepare_events(events_list)
    return _build_arrow_from_processed(processed)


def convert_events_to_arrow(events_list: Sequence[Mapping[str, object]]) -> pa.Table:
    """Convert list of dicts to Arrow Table."""
    return _convert_events_to_arrow(events_list)


def _prepare_events(
    events_list: Sequence[Mapping[str, object]],
) -> tuple[list[dict[str, object]], list[bytes]]:
    """Pre-process events: compute data bytes + Arrow-friendly details. Returns (processed_events, data_bytes)."""
    processed = []
    data_list = []
    for e in events_list:
        ev = dict(e)
        ev['details'] = _process_event_details(ev.get('details'))
        data = serialize_event_payload(e)
        ev['data'] = data
        processed.append(ev)
        data_list.append(data)
    return processed, data_list


EVENT_SCHEMA = pa.schema([
    ('entity_id', pa.string()),
    ('event', pa.string()),
    ('timestamp', pa.float64()),
    ('details', pa.map_(pa.string(), pa.string())),
    ('details_cid', pa.string()),
    ('details_nonce', pa.string()),
    ('data', pa.binary()),
])


def _build_arrow_from_processed(processed_events: Sequence[Mapping[str, object]]) -> pa.Table:
    """Build Arrow table from pre-processed event dicts (avoids re-serialization)."""
    schema = EVENT_SCHEMA
    if not processed_events:
        return pa.table({name: [] for name in schema.names}, schema=schema)
    pydict = {
        name: [row.get(name) for row in processed_events]
        for name in schema.names
    }
    return pa.table(pydict, schema=schema)


def calculate_merkle_from_data(data_list: list[bytes]) -> str:
    """Compute Merkle root from pre-serialized data bytes (no double JSON encoding)."""
    if not data_list:
        return MerkleTree([]).get_root()
    leaves = [hashlib.sha256(d).hexdigest() for d in data_list]
    return MerkleTree(leaves=leaves).get_root()


def calculate_merkle_from_arrow(table: pa.Table) -> str:
    """Compute Merkle root directly from Arrow table's pre-serialized data column."""
    if 'data' in table.column_names:
        data_list = table.column('data').to_pylist()
        return calculate_merkle_from_data(data_list)
    return calculate_merkle_from_list(table_to_list_of_dicts(table))


def calculate_merkle_from_list(events_list: Sequence[dict[str, _Value]]) -> str:
    """Calculate Merkle Root from a list of event dictionaries."""
    if not events_list:
        return MerkleTree([]).get_root()
    tree = MerkleTree(events_list)
    return tree.get_root()


def _decode_event_payload(data: str | bytes | bytearray) -> dict[str, object]:
    return cast(dict[str, object], require_json_object(loads_json(data)))


def _recover_from_data_column(row: Mapping[str, object]) -> dict[str, object] | None:
    """Try to recover full event object from binary data column."""
    data = row.get('data')
    if not isinstance(data, (str, bytes, bytearray)):
        return None
    try:
        return _decode_event_payload(data)
    except (ValueError, TypeError) as e:
        logger.debug("JSON decode fallback: %s", e)
        return None


def _reconstruct_from_flat_schema(row: Mapping[str, object]) -> dict[str, object]:
    """Reconstruct event object from flat schema columns."""
    res = dict(row)
    details = res.get('details')
    res['details'] = dict(details) if isinstance(details, list) else (details or {})

    # Remove internal 'data' field from output
    res.pop('data', None)
    return res


def _process_arrow_row(row: Mapping[str, object], has_data_col: bool) -> dict[str, object]:
    """Process a single Arrow row, recovering full payload or reconstructing details."""
    if has_data_col:
        recovered = _recover_from_data_column(row)
        if recovered is not None:
            return recovered

    return _reconstruct_from_flat_schema(row)


def table_to_list_of_dicts(table: pa.Table) -> list[dict[str, object]]:
    """
    Convert Arrow Table to list of dicts with parsed details.

    Uses 'data' field for full payload recovery when available.
    """
    if 'data' in table.column_names:
        return [_decode_event_payload(d.as_py()) for d in table.column('data') if d is not None]

    return [_process_arrow_row(row, False) for row in table.to_pylist()]
