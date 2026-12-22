"""
Base Consensus mechanism for HieraChain Ledger.

This module defines the abstract base class for consensus mechanisms.
The Ledger supports various consensus algorithms while maintaining
the event-based model and hierarchical structure principles.
"""

import logging
import re
from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Protocol, TypedDict, runtime_checkable

import pyarrow as pa

from hierachain.config.serialization import require_json_string
from hierachain.config.settings import Settings, settings
from hierachain.core.block import Block, calculate_merkle_from_list
from hierachain.security.verify.zk_verifier import get_zk_verifier

logger = logging.getLogger(__name__)


def _is_event_structure_valid(event: object) -> bool:
    """Check if basic event structure and required fields are present."""
    if not isinstance(event, dict):
        return False
    return "event" in event and "timestamp" in event


@runtime_checkable
class AuthorityManager(Protocol):
    """Unified authority surface implemented by both PoA and PoF."""

    @property
    def authorities(self) -> set[str]:
        ...

    def add_authority(
        self, authority_id: str, metadata: Mapping[str, object] | None = None
    ) -> bool:
        ...

    def remove_authority(self, authority_id: str) -> bool:
        ...

    def is_authority(self, authority_id: str) -> bool:
        ...

    def can_create_block(self, authority_id: str | None = None) -> bool:
        ...


class ConsensusConfig(TypedDict, total=False):
    block_interval: float
    require_authority_signature: bool
    max_authorities: int
    min_validators: int
    enforce_rotation: bool


class BaseConsensus(ABC):
    """
    Abstract base class for consensus mechanisms.

    This class defines the interface that all consensus mechanisms must implement
    in the HieraChain Ledger. It ensures that consensus algorithms
    work with the event-based model and support the hierarchical structure.
    """
    __slots__ = ('_settings', 'config', 'name')

    # Terms that should not appear in non-technical event fields
    FORBIDDEN_TERMS = ["transaction", "mining", "coin", "token", "wallet", "fee"]

    # Fields that are excluded from content validation (hashes, signatures, etc.)
    EXCLUDED_CONTENT_FIELDS = {
        "authority_signature",
        "signature",
        "hash",
        "proof_hash",
        "zk_proof",
        "merkle_root",
        "previous_state",
        "current_state",
        "details",
        "event",
        "timestamp"
    }

    def __init__(self, name: str, settings_obj: Settings = settings) -> None:
        """
        Initialize the consensus mechanism.
        Args:
            name: Name of the consensus mechanism
            settings_obj: Settings source (injectable for tests/hosts)
        """
        self.name: str = name
        self.config: ConsensusConfig = {}
        self._settings: Settings = settings_obj

    def block_spacing(self) -> float:
        interval = self.config.get("block_interval", 0.0)
        if not isinstance(interval, (int, float)) or isinstance(interval, bool):
            return 0.0
        return float(interval)

    def get_validator_count(self) -> int:
        """
        Get the number of active validators/authorities.
        Returns:
            The count of entities capable of signing blocks.
        """
        return 0

    @abstractmethod
    def validate_block(self, block: Block, previous_block: Block) -> bool:
        """
        Validate a block according to the consensus rules.
        Args:
            block: Block to validate
            previous_block: Previous block in the chain
        Returns:
            True if block is valid according to consensus rules, False otherwise
        """
        raise NotImplementedError("Subclasses must implement validate_block()")

    @abstractmethod
    def finalize_block(self, block: Block) -> Block:
        """
        Finalize a block according to the consensus mechanism.
        This method applies consensus-specific modifications to the block
        (e.g., proof-of-work nonce, authority signatures, etc.)
        Args:
            block: Block to finalize
        Returns:
            Finalized block
        """
        raise NotImplementedError("Subclasses must implement finalize_block()")

    @abstractmethod
    def can_create_block(self, authority_id: str | None = None) -> bool:
        """
        Check if a block can be created by the given authority.
        Args:
            authority_id: ID of the authority requesting block creation
        Returns:
            True if block creation is allowed, False otherwise
        """
        raise NotImplementedError("Subclasses must implement can_create_block()")

    def _contains_forbidden_terms(self, value: object) -> bool:
        """
        Check if a value contains any forbidden cryptocurrency-related terms.
        Uses word-boundary matching to avoid false positives
        (e.g., "coffee" should not match "fee").

        Args:
            value: The value to check (will be converted to lower-case string)

        Returns:
            True if a forbidden term is found, False otherwise
        """
        value_str = str(value).lower()
        return any(
            re.search(rf"\b{re.escape(term)}\b", value_str) is not None
            for term in self.FORBIDDEN_TERMS
        )

    def _check_content_fields(self, data: Mapping[str, object]) -> bool:
        """Validate a dictionary of fields for forbidden content."""
        return not any(
            self._contains_forbidden_terms(value)
            for key, value in data.items()
            if key not in self.EXCLUDED_CONTENT_FIELDS
        )

    def _validate_details_content(self, details: object) -> bool:
        """Validate the details field content."""
        if isinstance(details, dict):
            return self._check_content_fields(details)
        if details and isinstance(details, str):
            return not self._contains_forbidden_terms(details)
        return True

    def validate_event_for_consensus(self, event: Mapping[str, object]) -> bool:
        """
        Validate an event according to consensus-specific rules.

        This method checks for event integrity and ensures it doesn't contain
        disallowed cryptocurrency-related terminology in content fields.
        """
        if isinstance(event, (pa.Table, pa.RecordBatch)):
            return True

        return (
            _is_event_structure_valid(event) and
            not self._contains_forbidden_terms(event.get("event", "")) and
            self._validate_details_content(event.get("details")) and
            self._check_content_fields(event)
        )

    def __str__(self) -> str:
        """String representation of the consensus mechanism."""
        return f"{self.__class__.__name__}(name={self.name})"

    def __repr__(self) -> str:
        """Detailed string representation of the consensus mechanism."""
        return f"{self.__class__.__name__}(name={self.name}, config={self.config})"


def _trailing_consensus_events(events: list[dict[str, object]]) -> list[dict[str, object]]:
    """Return the contiguous consensus_finalization tail, in block order."""
    end: int = len(events)
    while end > 0 and events[end - 1].get("event") == "consensus_finalization":
        end -= 1
    return events[end:]


def _extract_zk_proof_data(block: Block) -> tuple[object, dict[str, object]]:
    """Extract ZK proof and details from the trailing consensus events."""
    events = block.to_event_list() if hasattr(block, 'to_event_list') else []
    for event in _trailing_consensus_events(events):
        details = event.get("details", {})
        if not isinstance(details, dict):
            raise TypeError("Consensus finalization details must be an object")
        if details.get("zk_proof") is not None:
            return details.get("zk_proof"), details
    return None, {}


def _unfinalized_merkle_root(block: Block) -> str:
    events = block.to_event_list()
    unfinalized = events[: len(events) - len(_trailing_consensus_events(events))]
    return calculate_merkle_from_list(unfinalized)


def _build_public_inputs(
    block: Block,
    previous_block: Block | None,
    details: Mapping[str, object],
    *,
    bind_block_merkle_roots: bool,
) -> dict[str, object]:
    """Build public inputs for ZK verification."""
    old_state: object
    new_state: object
    if bind_block_merkle_roots:
        if previous_block is None:
            raise ValueError("Previous block is required for ZK proof verification")
        old_state = previous_block.merkle_root
        new_state = _unfinalized_merkle_root(block)
        if (
            details.get("previous_state", old_state) != old_state
            or details.get("current_state", new_state) != new_state
        ):
            raise ValueError("Declared ZK state roots do not match the block Merkle roots")
    else:
        old_state = details.get("previous_state")
        if old_state is None and previous_block:
            old_state = getattr(previous_block, "merkle_root", None) or "genesis"
        new_state = details.get("current_state") or getattr(block, "merkle_root", None) or block.hash

    return {
        "old_state_root": old_state or "",
        "new_state_root": new_state,
        "block_index": block.index
    }


def _verify_block_zk_proof(
    block: Block,
    previous_block: Block | None = None,
    *,
    bind_block_merkle_roots: bool = False,
    settings_obj: Settings = settings,
) -> bool:
    """
    Verify ZK proof attached to a block's consensus event.

    Returns:
        True if ZK proof is valid or not required, False otherwise
    """
    if not settings_obj.ENABLE_ZK_PROOFS:
        return True

    zk_proof, details = _extract_zk_proof_data(block)

    if zk_proof is None:
        return True

    try:
        public_inputs = _build_public_inputs(
            block, previous_block, details, bind_block_merkle_roots=bind_block_merkle_roots
        )

        zk_proof_bytes = bytes.fromhex(require_json_string(zk_proof))
        return get_zk_verifier().verify(zk_proof_bytes, public_inputs)

    except Exception as e:
        logger.error("ZK verification error in block %s: %s", block.index, e)
        return False
