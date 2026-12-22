"""
Utility functions for HieraChain Ledger.

This module provides common utility functions used throughout the Ledger,
including cryptographic utilities, validation helpers, and data processing functions.
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, TypeVar, cast, overload

from hierachain.core.merkle_tree import generate_hash

if TYPE_CHECKING:
    from hierachain.core.block import Block

_Value = TypeVar("_Value")


def generate_entity_id(prefix: str = "ENTITY") -> str:
    """
    Generate a unique entity identifier.
    
    Args:
        prefix: Prefix for the entity ID
        
    Returns:
        Unique entity identifier
    """
    timestamp = int(time.time())
    unique_id = uuid.uuid4().hex[:8]
    return f"{prefix}-{timestamp}-{unique_id}"


def generate_proof_hash(block_hash: str, metadata: dict[str, _Value]) -> str:
    """
    Generate a proof hash for Main Chain submission.
    
    Args:
        block_hash: Hash of the block being proven
        metadata: Summary metadata for the proof
        
    Returns:
        Proof hash for Main Chain storage
    """
    proof_data = {
        "block_hash": block_hash,
        "metadata": metadata
    }
    return generate_hash(proof_data)


def _check_required_fields(event: Mapping[str, object]) -> bool:
    """Check if all required fields are present in the event."""
    required_fields = ["event", "timestamp", "entity_id"]
    return all(field in event for field in required_fields)


def _check_field_types(event: Mapping[str, object]) -> bool:
    """Check if basic fields have correct data types."""
    if not isinstance(event["event"], str):
        return False
    if not isinstance(event["timestamp"], (int, float)):
        return False
    if not isinstance(event["entity_id"], str):
        return False
    if "details" in event and not isinstance(event["details"], dict):
        return False
    return True


def validate_event_structure(event: object) -> bool:
    """
    Validate event structure according to Ledger guidelines.
    
    Args:
        event: Event dictionary to validate
        
    Returns:
        True if event structure is valid, False otherwise
    """
    if not isinstance(event, dict):
        return False
    
    # 1. Required fields
    if not _check_required_fields(event):
        return False
    
    # 2. Type validation
    if not _check_field_types(event):
        return False
    
    # `sender` is the public-key field of the signed API envelope, not business content.
    business_content = {key: value for key, value in event.items() if key != "sender"}
    if not validate_no_cryptocurrency_terms(business_content):
        return False
    if not validate_no_cryptocurrency_terms(event.get("sender", "")):
        return False
    
    return True


def _check_forbidden_fields(metadata: Mapping[str, object]) -> bool:
    """Check for forbidden detailed fields in metadata."""
    forbidden_detailed_fields = [
        "full_details", "raw_data", "complete_record",
        "internal_data", "complete_log", "detailed_data"
    ]
    return any(field in metadata for field in forbidden_detailed_fields)


_MAX_SUMMARY_KEYS = 5
_MAX_SUMMARY_ITEMS = 10


def _check_nested_structures(value: object) -> bool:
    """Check if nested structures (dict/list) exceed summary size limits."""
    if isinstance(value, dict):
        if len(value) > _MAX_SUMMARY_KEYS:
            return False
        # Recursively check nested dictionaries
        return validate_proof_metadata(value)
    
    if isinstance(value, list):
        return len(value) <= _MAX_SUMMARY_ITEMS and all(_check_nested_structures(item) for item in value)
        
    return True


def validate_proof_metadata(metadata: object) -> bool:
    """
    Validate proof metadata for Main Chain submission.
    
    Args:
        metadata: Metadata dictionary to validate
        
    Returns:
        True if metadata is valid, False otherwise
    """
    if not isinstance(metadata, dict):
        return False
    
    # 1. Check for forbidden summary fields
    if _check_forbidden_fields(metadata):
        return False
    
    # 2. Check for nested detailed data
    for _, value in metadata.items():
        if not _check_nested_structures(value):
            return False
            
    return True


def create_event(
    entity_id: str, event_type: str,
    details: dict[str, _Value] | None = None,
    timestamp: float | None = None
) -> dict[str, object]:
    """
    Create a properly structured event following Ledger guidelines.
    
    Args:
        entity_id: Entity identifier (used as metadata)
        event_type: Type of event
        details: Additional event details
        timestamp: Event timestamp (defaults to current time)
        
    Returns:
        Properly structured event dictionary
    """
    event: dict[str, object] = {
        "entity_id": entity_id,  # Metadata field, not block identifier
        "event": event_type,
        "timestamp": timestamp or time.time()
    }
    
    if details:
        event["details"] = details
    
    return event


def _is_summary_value(value: object) -> bool:
    """Check if a value is brief enough to be considered summary-level."""
    if isinstance(value, (str, int, float, bool)):
        return True
    if isinstance(value, dict) and len(value) <= _MAX_SUMMARY_KEYS:
        return True
    if isinstance(value, list) and len(value) <= _MAX_SUMMARY_ITEMS:
        return True
    return False


_OMIT_METADATA_VALUE = object()


def _sanitize_summary_value(value: object) -> object:
    if isinstance(value, dict):
        if len(value) > _MAX_SUMMARY_KEYS:
            return _OMIT_METADATA_VALUE
        return sanitize_metadata_for_main_chain(value)
    if isinstance(value, list):
        if len(value) > _MAX_SUMMARY_ITEMS:
            return _OMIT_METADATA_VALUE
        sanitized = [_sanitize_summary_value(item) for item in value]
        return [item for item in sanitized if item is not _OMIT_METADATA_VALUE]
    return value if _is_summary_value(value) else _OMIT_METADATA_VALUE


def sanitize_metadata_for_main_chain(metadata: Mapping[str, object]) -> dict[str, object]:
    """
    Sanitize metadata for Main Chain submission by removing detailed data.
    
    Args:
        metadata: Original metadata dictionary
        
    Returns:
        Sanitized metadata suitable for Main Chain
    """
    # Fields that should be removed for Main Chain (too detailed)
    detailed_fields = {
        "full_details", "raw_data", "complete_record", "individual_events",
        "detailed_logs", "complete_history", "full_trace", "internal_data",
        "complete_log", "detailed_data"
    }
    
    # Fields that must always be preserved (ZK proofs)
    critical_fields = {"zk_proof", "zk_public_inputs", "proof_hash"}

    sanitized = {}
    for key, value in metadata.items():
        # Preserve proof scalars; still inspect any nested proof metadata.
        if key in critical_fields and not isinstance(value, (dict, list)):
            sanitized[key] = value
            continue

        if key not in detailed_fields:
            summary_value = _sanitize_summary_value(value)
            if summary_value is not _OMIT_METADATA_VALUE:
                sanitized[key] = summary_value
    
    return sanitized


# Single compiled pattern: 1 regex search vs 12 per string
_FORBIDDEN_CRYPTO_PATTERN = re.compile(
    r"\b(" + "|".join(re.escape(t) for t in [
        "transaction", "mining", "coin", "token", "wallet", "address",
        "sender", "receiver", "amount", "fee", "reward", "coinbase",
    ]) + r")\b"
)


def validate_no_cryptocurrency_terms(data: object) -> bool:
    """Validate that data doesn't contain standalone cryptocurrency terminology."""
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(key, str) and _FORBIDDEN_CRYPTO_PATTERN.search(key.lower()):
                return False
            if isinstance(value, str) and _FORBIDDEN_CRYPTO_PATTERN.search(value.lower()):
                return False
            if isinstance(value, (dict, list)) and not validate_no_cryptocurrency_terms(value):
                return False
        return True
    if isinstance(data, list):
        return all(validate_no_cryptocurrency_terms(item) for item in data)
    if isinstance(data, str):
        return _FORBIDDEN_CRYPTO_PATTERN.search(data.lower()) is None
    return _FORBIDDEN_CRYPTO_PATTERN.search(str(data).lower()) is None


@overload
def get_block_events(block: Block) -> list[dict[str, object]]:
    ...


@overload
def get_block_events(block: object) -> Sequence[object]:
    ...


def get_block_events(block: object) -> Sequence[object]:
    """
    Extract events from a block, handling plain lists, PyArrow objects,
    and blocks that expose a ``to_event_list()`` helper.
    """
    to_event_list: object = getattr(block, "to_event_list", None)
    if callable(to_event_list):
        return cast(Sequence[object], to_event_list())

    events_obj: object = getattr(block, 'events', [])

    if isinstance(events_obj, list):
        return events_obj

    # PyArrow path
    to_pylist: object = getattr(events_obj, "to_pylist", None)
    if callable(to_pylist):
        try:
            raw = cast(Iterable[object], to_pylist())
            return [event if isinstance(event, dict) else _decode_block_event(event) for event in raw]
        except (AttributeError, TypeError, ValueError):
            pass

    # Fallback: iterate
    try:
        return [_decode_block_event(event) for event in cast(Iterable[object], events_obj)]
    except (AttributeError, TypeError):
        return []


def _decode_block_event(event: object) -> object:
    as_py: object = getattr(event, "as_py", None)
    return as_py() if callable(as_py) else event
