"""Legacy rotating-leader consensus for existing PoF block histories."""

import json
import os
import time
from collections.abc import Mapping

from nacl.encoding import HexEncoder
from nacl.signing import SigningKey

from hierachain.config.settings import Settings, settings

from hierachain.consensus.base_consensus import BaseConsensus, ConsensusConfig, _verify_block_zk_proof
from hierachain.core.block import Block
from hierachain.security.secure_logging import get_security_logger
from hierachain.security.security_utils import verify_signature

logger = get_security_logger()


class ProofOfFederation(BaseConsensus):
    """
    Legacy Proof of Federation block consensus.

    A Round-Robin based consensus mechanism suitable for semi-trusted consortiums.

    Key Features:
    - Rotating Leader: Authorities take turns creating blocks based on block height.
    - Deterministic Schedule: Leader = (BlockHeight) % (TotalAuthorities).
    """
    __slots__ = ('_signing_key', 'validator_metadata', 'validators', '_membership_epochs', '_last_seen_height')

    def __init__(self, name: str = "ProofOfFederation",
                 signing_key_hex: str | None = None,
                 settings_obj: "Settings" = settings) -> None:
        """
        Initialize Proof of Federation.
    
        Args:
            name: Name of the consensus instance.
            signing_key_hex: Optional hex-encoded Ed25519 signing key for
                             creating federation signatures. If omitted,
                             signing operations will log a warning.
        """
        super().__init__(name, settings_obj)
    
        # Internal state
        self.validators: list[str] = []  # Ordered list of validator IDs
        self.validator_metadata: dict[str, dict[str, object]] = {}
        self._membership_epochs: list[tuple[int, tuple[str, ...]]] = []
        self._last_seen_height: int = -1
        self._signing_key: SigningKey | None = None
        if signing_key_hex:
            try:
                key_bytes = HexEncoder.decode(signing_key_hex.encode("utf-8"))
                self._signing_key = SigningKey(key_bytes)
            except (ValueError, TypeError) as e:
                logger.error("Invalid signing_key_hex for PoF: %s", e)
    
        # Configuration defaults (can be updated via settings)
        self.config: ConsensusConfig = {
            "block_interval": 5.0,  # Federation timing is independent of PoA settings.
            "min_validators": 3,    # Minimum size for a valid federation
            "enforce_rotation": True
        }

    @property
    def public_key(self) -> str | None:
        """Hex-encoded public key derived from the node's signing key."""
        if self._signing_key is None:
            return None
        return self._signing_key.verify_key.encode(HexEncoder).decode()

    def get_validator_count(self) -> int:
        """Get the number of active validators."""
        return len(self.validators)

    def _note_height(self, block_index: int) -> None:
        if isinstance(block_index, int) and block_index > self._last_seen_height:
            self._last_seen_height = block_index

    def _record_membership(self) -> None:
        effective_height = self._last_seen_height + 1
        snapshot = tuple(self.validators)
        if self._membership_epochs and self._membership_epochs[-1] == (effective_height, snapshot):
            return
        self._membership_epochs.append((effective_height, snapshot))

    def _membership_for_height(self, block_index: int) -> tuple[str, ...]:
        members: tuple[str, ...] = tuple(self.validators)
        for effective_height, snapshot in self._membership_epochs:
            if effective_height > block_index:
                break
            members = snapshot
        return members

    def add_validator(
        self, validator_id: str, metadata: Mapping[str, object] | None = None
    ) -> bool:
        """
        Add a validator to the federation.
    
        Args:
            validator_id: Unique identifier for the validator node.
            metadata: Info about the organization (e.g., "Hospital A", "University B").
        
        Returns:
            True if added, False if already exists.
        """
        if validator_id in self.validators:
            return False
        
        self.validators.append(validator_id)
        # Keep list sorted to ensure deterministic order across all nodes
        self.validators.sort()
        self._record_membership()
    
        meta = dict(metadata) if metadata is not None else {}
        if "public_key" not in meta:
            try:
                from hierachain.security.security_utils import KeyPair
                kp = KeyPair()
                meta["public_key"] = kp.public_key
            except Exception as e:
                logger.error("Failed to auto-generate key pair for %s: %s", validator_id, e)
        self.validator_metadata[validator_id] = meta
        return True

    def remove_validator(self, validator_id: str) -> bool:
        """
        Remove a validator from the federation.
    
        Args:
            validator_id: ID to remove.
        
        Returns:
            True if removed, False if not found.
        """
        if validator_id in self.validators:
            self.validators.remove(validator_id)
            self.validator_metadata.pop(validator_id, None)
            self._record_membership()
            return True
        return False

    @property
    def authorities(self) -> set[str]:
        return set(self.validators)

    def add_authority(
        self, authority_id: str, metadata: Mapping[str, object] | None = None
    ) -> bool:
        """Alias for add_validator for compatibility."""
        return self.add_validator(authority_id, metadata)

    def remove_authority(self, authority_id: str) -> bool:
        """Alias for remove_validator for compatibility."""
        return self.remove_validator(authority_id)

    def is_authority(self, authority_id: str) -> bool:
        """Check if an ID is an active authority/validator."""
        return authority_id in self.validators

    def get_current_leader(self, block_index: int) -> str | None:
        """
        Determine the expected leader for a specific block index.
    
        Algorithm: Leader = Validators[ BlockIndex % ValidatorCount ]
    
        Args:
            block_index: The height/index of the block to be created.
        
        Returns:
            The validator_id of the expected leader, or None if no validators.
        """
        if not self.validators:
            return None
        self._note_height(block_index)
        members = self._membership_for_height(block_index)
        if not members:
            return None
        leader_idx = block_index % len(members)
        return members[leader_idx]

    def can_create_block(self, authority_id: str | None = None) -> bool:
        """
        Check if the authority can create a block.
    
        Args:
            authority_id: The ID of the authority attempting to create a block.
        
        Returns:
            True if the authority can create a block, False otherwise.
        """
        # 1. Check if we have enough validators
        min_validators = self.config.get("min_validators", 3)
        if len(self.validators) < min_validators:
            return False

        # 2. If authority_id provided, check if it's a valid validator
        if authority_id and authority_id not in self.validators:
            return False
        
        return True

    def validate_block_proposer(self, block_index: int, proposer_id: str) -> bool:
        """
        Strictly validate if the proposer is the correct leader for this block height.
    
        Args:
            block_index: Index of the block.
            proposer_id: ID of the node that signed/proposed the block.
        
        Returns:
            True if it is this proposer's turn.
        """
        expected_leader = self.get_current_leader(block_index)
        return expected_leader == proposer_id

    def validate_block(self, block: Block, previous_block: Block) -> bool:
        """
        Validate a block according to PoF rules.

        Args:
            block: Block to validate.
            previous_block: Previous block in the chain.

        Returns:
            True if block is valid according to PoF rules, False otherwise
        """
        # 1. Basic structure
        if not block.validate_structure():
            return False
        self._note_height(block.index)
        
        # 2. Timing check
        time_diff = block.timestamp - previous_block.timestamp
        # Allow slight leniency (drifting clocks), e.g., 80% of interval
        if time_diff < self.config["block_interval"] * 0.8:
            return False

        # 3. Federation endorsements: trailing consensus_finalization events
        endorsements = _trailing_endorsements(block)
        if not endorsements:
            return False
        members = self._membership_for_height(block.index)
        if not members:
            return False
        if self.config["enforce_rotation"]:
            if endorsements[0].get("leader_id") != self.get_current_leader(block.index):
                return False

        # 4. Quorum verification over the membership epoch for this height
        member_metadata = {
            vid: self.validator_metadata[vid]
            for vid in members
            if vid in self.validator_metadata
        }
        if not _verify_block_quorum(
            block,
            member_metadata,
            required_count=_get_required_quorum_count(len(members), None),
        ):
            logger.error("Block %d federation quorum verification FAILED", block.index)
            return False

        # 5. ZK Proof Verification (if enabled)
        # Uses shared implementation from BaseConsensus
        zk_valid = _verify_block_zk_proof(block, previous_block, settings_obj=self._settings)
        if not zk_valid:
            logger.error("Block %d ZK proof verification FAILED", block.index)
            return False
        logger.debug("Block %d ZK proof verified", block.index)

        return True

    def finalize_block(self, block: Block, authority_id: str | None = None) -> Block:
        """Finalize block by attaching the rotating leader's endorsement."""
        if not authority_id or not self.can_create_block(authority_id):
            return block
        if self.config["enforce_rotation"] and authority_id != self.get_current_leader(block.index):
            logger.warning(
                "PoF finalize refused: %s is not the rotation leader for height %d",
                authority_id, block.index,
            )
            return block
        unsigned = _strip_endorsements(block)
        signature = _create_federation_signature(unsigned, self._signing_key)
        if not signature:
            return block
        events = unsigned.to_event_list()
        events.append(_endorsement_event(unsigned, authority_id, signature, len(self.validators)))
        return Block(
            index=unsigned.index,
            previous_hash=unsigned.previous_hash,
            timestamp=unsigned.timestamp,
            events=events,
            nonce=unsigned.nonce,
            creator_id=unsigned.creator_id,
        )

    def add_endorsement(self, block: Block, authority_id: str) -> Block:
        """Append this instance's endorsement for authority_id to a block.

        The instance signing key must match the public key registered for
        authority_id; a leader cannot endorse on behalf of another leader.
        """
        if authority_id not in self.validators:
            return block
        registered = self.validator_metadata.get(authority_id, {}).get("public_key")
        if self.public_key is None or registered != self.public_key:
            logger.warning(
                "PoF endorsement refused: instance key does not match %s", authority_id
            )
            return block
        unsigned = _strip_endorsements(block)
        signature = _create_federation_signature(unsigned, self._signing_key)
        if not signature:
            return block
        events = block.to_event_list()
        events.append(_endorsement_event(unsigned, authority_id, signature, len(self.validators)))
        return Block(
            index=block.index,
            previous_hash=block.previous_hash,
            timestamp=block.timestamp,
            events=events,
            nonce=block.nonce,
            creator_id=block.creator_id,
        )

    def assemble_quorum_block(self, block: Block, *endorsed_blocks: Block) -> Block:
        """Combine endorsements from peer-finalized copies onto one block."""
        base = _strip_endorsements(block)
        events = base.to_event_list()
        seen: set[str] = set()
        for endorsed in endorsed_blocks:
            for details in _trailing_endorsements(endorsed):
                leader_id = details.get("leader_id")
                if not isinstance(leader_id, str) or leader_id in seen:
                    continue
                if details.get("block_hash") != base.hash:
                    continue
                seen.add(leader_id)
                finalized_at = details.get("finalized_at")
                events.append({
                    "event": "consensus_finalization",
                    "timestamp": finalized_at if isinstance(finalized_at, (int, float)) else time.time(),
                    "details": details,
                })
        return Block(
            index=base.index,
            previous_hash=base.previous_hash,
            timestamp=base.timestamp,
            events=events,
            nonce=base.nonce,
            creator_id=base.creator_id,
        )

    def configure_validators(self, validators: Mapping[str, Mapping[str, object]]) -> None:
        """Register the configured leader set (id -> metadata with public_key)."""
        for leader_id in sorted(validators):
            public_key = validators[leader_id].get("public_key")
            if isinstance(public_key, str) and public_key:
                self.add_validator(leader_id, {"public_key": public_key})

    def own_leader_id(self) -> str | None:
        """Return this instance's leader id, matched by its signing public key."""
        public_key = self.public_key
        if public_key is None:
            return None
        for leader_id, metadata in self.validator_metadata.items():
            if metadata.get("public_key") == public_key:
                return leader_id
        return None

    def verify_endorsement_proposal(
        self, block: Block, previous_block: Block | None
    ) -> bool:
        """Verify a leader proposal before this node endorses its hash.

        Checks the rotation leader's trailing endorsement signature over the
        unsigned block hash, the previous-hash link against the local chain,
        and per-event certification of every unsigned event. Endorsing is
        refused unless all checks pass.
        """
        if not block.validate_structure():
            return False
        unsigned = _strip_endorsements(block)
        endorsements = _trailing_endorsements(block)
        if not endorsements:
            return False
        if self.config["enforce_rotation"]:
            expected_leader = self.get_current_leader(block.index)
            if expected_leader is None or endorsements[0].get("leader_id") != expected_leader:
                return False
        seen_leaders: set[str] = set()
        for details in endorsements:
            leader_id = details.get("leader_id")
            signature = details.get("signature")
            if (
                not isinstance(leader_id, str)
                or leader_id in seen_leaders
                or details.get("block_hash") != unsigned.hash
                or details.get("round") != block.index
                or not isinstance(signature, str)
                or not signature
            ):
                return False
            public_key = self.validator_metadata.get(leader_id, {}).get("public_key")
            if not isinstance(public_key, str) or not public_key:
                return False
            if not verify_signature(public_key, unsigned.hash.encode("utf-8"), signature):
                return False
            seen_leaders.add(leader_id)

        if block.index == 0:
            if previous_block is not None or block.previous_hash not in {"0", "0" * 64}:
                return False
        elif previous_block is None or previous_block.hash != block.previous_hash:
            return False

        from hierachain.consensus.ordering.certifier import EventCertifier
        from hierachain.consensus.ordering.types import EventStatus, PendingEvent

        certifier = EventCertifier(settings_obj=self._settings)
        for position, event in enumerate(unsigned.to_event_list()):
            if not self.validate_event_for_consensus(event):
                return False
            raw_event_id = event.get("event_id")
            pending = PendingEvent(
                event_id=raw_event_id if isinstance(raw_event_id, str) and raw_event_id
                else f"pof-proposal:{unsigned.index}:{position}",
                event_data=event,
                channel_id="pof-endorsement",
                submitter_org=str(endorsements[0].get("leader_id")),
                received_at=unsigned.timestamp,
                status=EventStatus.PENDING,
                admitted_at=unsigned.timestamp,
            )
            if not certifier.validate(pending, allow_stale_timestamp=True)["valid"]:
                return False
        return True

    def sign_endorsement(
        self, block_hash: str, authority_id: str, round_index: int
    ) -> dict[str, object] | None:
        """Sign an endorsement for block_hash as authority_id, if this instance owns that key."""
        if authority_id not in self.validators or self._signing_key is None:
            return None
        registered = self.validator_metadata.get(authority_id, {}).get("public_key")
        if registered != self.public_key:
            return None
        signature = self._signing_key.sign(block_hash.encode("utf-8")).signature.hex()
        return {
            "consensus_type": "proof_of_federation",
            "leader_id": authority_id,
            "signature": signature,
            "block_hash": block_hash,
            "validators_count": len(self.validators),
            "round": round_index,
            "finalized_at": time.time(),
        }

    def verify_quorum_signatures(
        self,
        message: bytes,
        signatures: list[dict[str, str]],
        required_count: int | None = None
    ) -> bool:
        """Verify that a message is signed by a quorum of validators."""
        if not self.validators:
            return False

        required_count = _get_required_quorum_count(
            len(self.validators), required_count
        )
        if len(signatures) < required_count:
            return False

        valid_count: int = 0
        seen_validators: set[str] = set()

        for sig_entry in signatures:
            validator_id = sig_entry.get("validator_id")
            if _is_signature_valid(
                sig_entry, message, self.validators,
                self.validator_metadata, seen_validators
            ):
                valid_count += 1
                seen_validators.add(validator_id or "")

            if valid_count >= required_count:
                return True

        return False


def _trailing_endorsements(block: Block) -> list[dict[str, object]]:
    """Return details of the contiguous consensus_finalization tail, in order."""
    events = block.to_event_list()
    endorsements: list[dict[str, object]] = []
    for event in reversed(events):
        if event.get("event") != "consensus_finalization":
            break
        details = event.get("details")
        endorsements.append(details if isinstance(details, dict) else {})
    endorsements.reverse()
    return endorsements


def _strip_endorsements(block: Block) -> Block:
    """Return the block without its trailing endorsement events."""
    events = block.to_event_list()
    end: int = len(events)
    while end > 0 and events[end - 1].get("event") == "consensus_finalization":
        end -= 1
    if end == len(events):
        return block
    return Block(
        index=block.index,
        events=events[:end],
        timestamp=block.timestamp,
        previous_hash=block.previous_hash,
        nonce=block.nonce,
        creator_id=block.creator_id,
    )


def _endorsement_event(
    block: Block, leader_id: str, signature: str, validators_count: int
) -> dict[str, object]:
    return {
        "event": "consensus_finalization",
        "timestamp": time.time(),
        "details": {
            "consensus_type": "proof_of_federation",
            "leader_id": leader_id,
            "signature": signature,
            "block_hash": block.hash,
            "validators_count": validators_count,
            "round": block.index,
            "finalized_at": time.time(),
        },
    }


def _extract_signer_id(block: Block) -> str | None:
    """Return the proposing (first) endorsement leader, if any."""
    endorsements = _trailing_endorsements(block)
    if not endorsements:
        return None
    leader_id = endorsements[0].get("leader_id")
    return leader_id if isinstance(leader_id, str) else None


def _create_federation_signature(block: Block, signing_key: SigningKey | None) -> str:
    """Create an Ed25519 federation signature for the block.

    Signs the block hash with the leader's Ed25519 signing key.

    Args:
        block: Block to sign.
        signing_key: Ed25519 signing key of the leader.

    Returns:
        Hex-encoded Ed25519 signature, or empty string if no signing key.
    """
    if signing_key is None:
        logger.warning("No signing key configured for PoF — cannot sign block %d", block.index)
        return ""
    message = block.hash.encode("utf-8")
    signed = signing_key.sign(message)
    return signed.signature.hex()


def _get_required_quorum_count(
    total_validators: int, manually_required: int | None
) -> int:
    """Calculate the required number of signatures for a quorum."""
    if manually_required is not None:
        return manually_required
    return (total_validators * 2) // 3 + 1


def _is_signature_valid(
    sig_entry: dict[str, str],
    message: bytes,
    validators: list[str],
    validator_metadata: Mapping[str, Mapping[str, object]],
    seen_validators: set[str]
) -> bool:
    """Validate a single signature from the signatures list."""
    validator_id = sig_entry.get("validator_id")
    signature = sig_entry.get("signature")

    if not validator_id or not signature:
        return False

    if validator_id not in validators or validator_id in seen_validators:
        return False

    public_key = validator_metadata.get(validator_id, {}).get("public_key")
    if not isinstance(public_key, str) or not public_key:
        return False

    from hierachain.security.security_utils import verify_signature
    return verify_signature(public_key, message, signature)


def _verify_block_quorum(
    block: Block,
    validator_metadata: Mapping[str, Mapping[str, object]],
    signer_id: str | None = None,
    required_count: int | None = None,
) -> bool:
    """Verify trailing leader endorsements form a quorum over the block payload.

    Every trailing endorsement must be a distinct validator's valid signature
    over the pre-endorsement block hash; collected distinct valid endorsements
    must reach required_count (default: 2n/3 + 1 of validator_metadata).
    """
    endorsements = _trailing_endorsements(block)
    if not endorsements:
        logger.warning("Block %d has no federation endorsements — rejecting", block.index)
        return False
    if signer_id is not None and endorsements[0].get("leader_id") != signer_id:
        return False
    required = _get_required_quorum_count(len(validator_metadata), required_count)
    unsigned = _strip_endorsements(block)
    seen: set[str] = set()
    for details in endorsements:
        leader_id = details.get("leader_id")
        signature = details.get("signature")
        block_hash = details.get("block_hash")
        if (
            not isinstance(leader_id, str)
            or leader_id in seen
            or leader_id not in validator_metadata
        ):
            return False
        if not isinstance(signature, str) or not signature:
            return False
        if not isinstance(block_hash, str) or block_hash != unsigned.hash:
            return False
        public_key = validator_metadata.get(leader_id, {}).get("public_key")
        if not isinstance(public_key, str) or not public_key:
            return False
        if not verify_signature(public_key, block_hash.encode("utf-8"), signature):
            return False
        seen.add(leader_id)
    if len(seen) < required:
        logger.warning(
            "Block %d quorum endorsements %d below required %d",
            block.index, len(seen), required,
        )
        return False
    return True


def validators_from_env() -> dict[str, dict[str, str]]:
    """Parse HRC_POF_VALIDATORS: JSON object leader_id -> {public_key, base_url}."""
    raw = os.getenv("HRC_POF_VALIDATORS", "").strip()
    if not raw:
        return {}
    parsed: object = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("HRC_POF_VALIDATORS must be a JSON object")
    result: dict[str, dict[str, str]] = {}
    for leader_id, entry in parsed.items():
        if not isinstance(leader_id, str) or not leader_id or not isinstance(entry, dict):
            raise ValueError("HRC_POF_VALIDATORS entries must be objects keyed by leader id")
        public_key = entry.get("public_key")
        base_url = entry.get("base_url", "")
        if not isinstance(public_key, str) or not public_key or not isinstance(base_url, str):
            raise ValueError(f"HRC_POF_VALIDATORS entry {leader_id!r} requires a public_key string")
        result[leader_id] = {"public_key": public_key, "base_url": base_url}
    return result


def build_configured_pof(name: str, signing_key_hex: str | None = None) -> ProofOfFederation:
    """Build a ProofOfFederation with the validator set from the environment."""
    instance = ProofOfFederation(name, signing_key_hex=signing_key_hex)
    instance.configure_validators(validators_from_env())
    return instance
