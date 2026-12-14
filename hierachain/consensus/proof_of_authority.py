"""
Proof of Authority consensus mechanism for HieraChain Ledger.

This module implements a Proof of Authority (PoA) consensus mechanism suitable
for the HieraChain Ledger where specific authorities (Main Chain,
Sub-Chains) have designated roles and permissions for block creation.
"""

import logging
import math
import time
from collections.abc import Mapping
from typing import TypedDict

import pyarrow as pa

from hierachain.config.settings import Settings, settings
from hierachain.consensus.base_consensus import (
    BaseConsensus,
    ConsensusConfig,
    _unfinalized_merkle_root,
    _verify_block_zk_proof,
)
from hierachain.core.block import (
    Block,
    calculate_merkle_from_list,
    convert_events_to_arrow,
    table_to_list_of_dicts,
)
from hierachain.core.utils import generate_hash
from hierachain.security.security_utils import KeyPair

logger = logging.getLogger(__name__)


class AuthorityStatistics(TypedDict):
    total_authorities: int
    authorities: list[str]
    authority_metadata: dict[str, dict[str, object]]
    max_authorities: int


class ProofOfAuthority(BaseConsensus):
    """
    Proof of Authority consensus mechanism.
    This consensus mechanism is ideal for the HieraChain Ledger
    where:
    - Main Chain acts as the root authority
    - Sub-Chains are authorized domain-specific authorities
    - Block creation is controlled by authorized entities
    - No energy-intensive mining (suitable for business applications)
    """
    __slots__ = (
        'authorities', 'authority_metadata', '_authority_private_keys',
        '_membership_epochs', '_last_seen_height', 'block_interval',
    )

    def __init__(
        self, name: str = "ProofOfAuthority", block_interval: float | None = None,
        settings_obj: "Settings" = settings,
    ) -> None:
        """
        Initialize Proof of Authority consensus.
        Args:
            name: Name of the consensus mechanism
            block_interval: Optional spacing setting (None = 0.0, no additional delay).
                Positive values retain the validation threshold of half this value.
        """
        super().__init__(name, settings_obj)
        self.authorities: set[str] = set()
        self.authority_metadata: dict[str, dict[str, object]] = {}
        self._authority_private_keys: dict[str, str] = {}
        self._membership_epochs: list[tuple[int, tuple[str, ...]]] = []
        self._last_seen_height: int = -1
        self.block_interval: float = block_interval if block_interval is not None else 0.0
        if not math.isfinite(self.block_interval) or self.block_interval < 0:
            raise ValueError("PoA block_interval must be finite and nonnegative")
        self.config: ConsensusConfig = {
            "block_interval": self.block_interval,
            "require_authority_signature": True,
            "max_authorities": 100
        }

    # Forbidden event types for business logic
    FORBIDDEN_EVENT_TYPES = {"transaction", "mining", "coin_transfer", "wallet_update"}

    def add_authority(
        self,
        authority_id: str,
        metadata: Mapping[str, object] | None = None
    ) -> bool:
        """
        Add a new authority to the consensus mechanism.

        Args:
            authority_id: Unique identifier for the authority
            metadata: Additional metadata about the authority
        Returns:
            True if authority was added successfully, False otherwise
        """
        if len(self.authorities) >= self.config["max_authorities"]:
            return False

        self.authorities.add(authority_id)
        meta = dict(metadata) if metadata is not None else {}
        supplied_private_key: object = meta.pop("private_key", None)
        if "public_key" not in meta:
            try:
                kp = KeyPair()
                meta["public_key"] = kp.public_key
                supplied_private_key = kp.private_key
            except Exception as e:
                logger.error("Failed to auto-generate key pair in add_authority: %s", e)
        if isinstance(supplied_private_key, str) and supplied_private_key:
            self._authority_private_keys[authority_id] = supplied_private_key
        self.authority_metadata[authority_id] = meta
        self._record_membership()
        return True

    def remove_authority(self, authority_id: str) -> bool:
        """
        Remove an authority from the consensus mechanism.

        Args:
            authority_id: Authority identifier to remove

        Returns:
            True if authority was removed successfully, False otherwise
        """
        if authority_id in self.authorities:
            self.authorities.remove(authority_id)
            self.authority_metadata.pop(authority_id, None)
            self._authority_private_keys.pop(authority_id, None)
            self._record_membership()
            return True
        return False

    def _note_height(self, block_index: int) -> None:
        if isinstance(block_index, int) and block_index > self._last_seen_height:
            self._last_seen_height = block_index

    def _record_membership(self) -> None:
        effective_height = self._last_seen_height + 1
        snapshot = tuple(sorted(self.authorities))
        if self._membership_epochs and self._membership_epochs[-1] == (effective_height, snapshot):
            return
        self._membership_epochs.append((effective_height, snapshot))

    def _membership_for_height(self, block_index: int) -> tuple[str, ...]:
        members: tuple[str, ...] = tuple(sorted(self.authorities))
        for effective_height, snapshot in self._membership_epochs:
            if effective_height > block_index:
                break
            members = snapshot
        return members

    def is_authority(self, authority_id: str) -> bool:
        """
        Check if an entity is an authorized authority.

        Args:
            authority_id: Authority identifier to check

        Returns:
            True if entity is an authority, False otherwise
        """
        return authority_id in self.authorities

    def can_create_block(self, authority_id: str | None = None) -> bool:
        """Check if a block can be created by the given authority."""
        if authority_id is None:
            return False
        return self.is_authority(authority_id)

    def _check_block_timing(self, block: Block, previous_block: Block) -> bool:
        """Reject decreasing timestamps and enforce explicitly configured spacing."""
        time_diff = block.timestamp - previous_block.timestamp
        return time_diff >= self.config["block_interval"] / 2

    def _validate_block_events(self, block: Block) -> bool:
        """Validate all events in a block for consensus."""
        return all(
            self.validate_event_for_consensus(event)
            for event in block.to_event_list()
        )

    def validate_block(self, block: Block, previous_block: Block) -> bool:
        """
        Validate a block according to PoA consensus rules.

        Returns:
            True if block is valid, False otherwise
        """
        if not block.validate_structure():
            logger.debug("Block %d failed structure validation", block.index)
            return False
        self._note_height(block.index)

        timing_ok = self._check_block_timing(block, previous_block)
        if not timing_ok:
            logger.debug(
                "Block %d timing check failed: time_diff=%s, threshold=%s",
                block.index,
                block.timestamp - previous_block.timestamp,
                self.config["block_interval"] / 2,
            )
            return False

        events_ok = self._validate_block_events(block)
        if not events_ok:
            logger.debug("Block %d event validation failed", block.index)
            return False

        if self.config["require_authority_signature"]:
            sig_ok = self._has_valid_authority_signature(block)
            if not sig_ok:
                logger.debug("Block %d authority signature validation failed", block.index)
                return False

        zk_ok = _verify_block_zk_proof(
            block, previous_block, bind_block_merkle_roots=True, settings_obj=self._settings
        )
        if not zk_ok:
            logger.debug("Block %d ZK proof verification failed", block.index)
            return False

        return True

    def finalize_block(
        self,
        block: Block,
        authority_id: str | None = None,
        private_key: str | None = None
    ) -> Block:
        """
        Finalize a block according to PoA consensus.

        Returns:
            Finalized block with PoA consensus data
        """
        if authority_id and self.is_authority(authority_id):
            if not private_key:
                private_key = self._authority_private_keys.get(authority_id)
            timestamp = time.time()
            authority_signature = _create_authority_signature(
                block, authority_id, private_key, timestamp
            )
            consensus_event = {
                "event": "consensus_finalization",
                "entity_id": "system_consensus",
                "timestamp": timestamp,
                "details": {
                    "consensus_type": "proof_of_authority",
                    "authority_id": authority_id,
                    "authority_signature": authority_signature,
                    "timestamp": timestamp,
                    "finalized_at": time.time()
                }
            }
            # Append consensus event to Arrow table directly, avoiding dict → Arrow round-trip
            consensus_arrow = convert_events_to_arrow([consensus_event])
            merged_events = pa.concat_tables([block.events, consensus_arrow])
            events_list = table_to_list_of_dicts(merged_events)
            block = Block(
                index=block.index,
                events=merged_events,
                previous_hash=block.previous_hash,
                timestamp=block.timestamp,
                nonce=block.nonce,
                merkle_root=calculate_merkle_from_list(events_list),
            )
        return block

    def _get_signature_metadata(self, block: Block) -> tuple[str, str, str, dict[str, object]] | None:
        """Extract authority_id, signature, public_key, and details from block."""
        events = block.to_event_list()
        if not events or events[-1].get("event") != "consensus_finalization":
            return None
        consensus_event = events[-1]

        details = consensus_event.get("details", {})
        if not isinstance(details, dict):
            return None
        authority_id = details.get("authority_id")
        if not isinstance(authority_id, str) or not authority_id or not self.is_authority(authority_id):
            return None

        signature = details.get("authority_signature")
        public_key = self.authority_metadata.get(authority_id, {}).get("public_key")

        if not isinstance(public_key, str) or not isinstance(signature, str):
            logger.warning(
                "Invalid authority signature: public_key=%s signature=%s",
                type(public_key).__name__, type(signature).__name__
            )
            return None

        return authority_id, signature, public_key, details

    def _has_valid_authority_signature(self, block: Block) -> bool:
        """Check if block has a valid authority signature."""
        metadata = self._get_signature_metadata(block)
        if not metadata:
            return False

        authority_id, signature, public_key, details = metadata

        public_key = self.authority_metadata.get(authority_id, {}).get("public_key")
        if not isinstance(public_key, str):
            logger.warning(
                "Invalid authority public_key: public_key=%s signature=%s",
                type(public_key).__name__, type(signature).__name__
            )
            return False

        # Reconstruct the unfinalized block's hash by removing the consensus_finalization event
        unfinalized_hash = generate_hash({
            "index": block.index,
            "timestamp": block.timestamp,
            "previous_hash": block.previous_hash,
            "nonce": block.nonce,
            "merkle_root": _unfinalized_merkle_root(block),
            "creator_id": block.creator_id
        })

        from hierachain.security.security_utils import verify_signature
        sig_str = f"{unfinalized_hash}{authority_id}{details.get('timestamp')}"
        if not verify_signature(public_key, sig_str.encode(), signature):
            return False

        block_signature = getattr(block, "signature", None)
        if isinstance(block_signature, str) and block_signature:
            from hierachain.security.verify.block_verifier import BlockVerifier
            signable = BlockVerifier._get_signable_content(block)
            if not verify_signature(public_key, signable, block_signature):
                logger.warning(
                    "Block %d header signature does not match authority key", block.index
                )
                return False
        return True

    def get_next_authority(self, current_block_index: int) -> str | None:
        """Get the next authority that should create a block (round-robin)."""
        if not self.authorities:
            return None
        self._note_height(current_block_index)
        next_height = current_block_index + 1
        members = self._membership_for_height(next_height)
        if not members:
            return None
        return members[next_height % len(members)]

    def get_authority_stats(self) -> AuthorityStatistics:
        """Get statistics about authorities."""
        return {
            "total_authorities": len(self.authorities),
            "authorities": list(self.authorities),
            "authority_metadata": {
                authority_id: {
                    key: value for key, value in metadata.items()
                    if key not in {"private_key", "secret_key", "seed"}
                }
                for authority_id, metadata in self.authority_metadata.items()
            },
            "max_authorities": self.config["max_authorities"]
        }

    def validate_event_for_consensus(self, event: Mapping[str, object]) -> bool:
        """
        Validate an event according to PoA consensus rules.

        Returns:
            True if event is valid, False otherwise
        """
        if not super().validate_event_for_consensus(event):
            return False

        return (
            _validate_entity_id(event.get("entity_id")) and
            event.get("event", "") not in self.FORBIDDEN_EVENT_TYPES
        )

    def __str__(self) -> str:
        """String representation of PoA consensus."""
        return f"ProofOfAuthority(authorities={len(self.authorities)})"

    def __repr__(self) -> str:
        """Detailed string representation of PoA consensus."""
        return (f"ProofOfAuthority(name={self.name}, "
                f"authorities={len(self.authorities)}, "
                f"block_interval={self.config['block_interval']})")


def _create_authority_signature(
    block: Block, authority_id: str, private_key: str | None = None, timestamp: float | None = None
) -> str:
    """Create an authority signature for the block."""
    if timestamp is None:
        timestamp = time.time()
    signature_data = {
        "block_hash": block.hash,
        "authority_id": authority_id,
        "timestamp": timestamp,
        "block_index": block.index
    }
    # Create plain text signature data
    sig_str = (
        f"{signature_data['block_hash']}"
        f"{authority_id}"
        f"{signature_data['timestamp']}"
    )
    
    if private_key:
        try:
            kp = KeyPair.from_private_key(private_key)
            return kp.sign(sig_str.encode())
        except Exception as e:
            logger.error("Failed to sign block with private key: %s", e)

    logger.error(
        "Cannot sign block %d for authority %s: no private key",
        block.index, authority_id
    )
    return ""


def _validate_entity_id(entity_id: object) -> bool:
    """Validate optional entity_id structure."""
    if entity_id is None:
        return True
    return isinstance(entity_id, str)
