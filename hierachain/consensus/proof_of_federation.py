"""Rotating-leader endorsement layer linking PoA leader nodes."""

import threading
import time
from collections.abc import Mapping

from nacl.encoding import HexEncoder
from nacl.signing import SigningKey

from hierachain.config.secure_logging import get_security_logger
from hierachain.config.settings import Settings, settings
from hierachain.consensus.base_consensus import BaseConsensus, ConsensusConfig
from hierachain.consensus.endorsements import (
    create_federation_signature,
    endorsement_defect,
    endorsement_event,
    endorsement_message,
    endorsement_view,
    is_signature_valid,
    required_quorum,
    strip_endorsements,
    trailing_endorsements,
    verify_block_quorum,
)
from hierachain.consensus.pof_votes import RoundState
from hierachain.core.block import Block

logger = get_security_logger()


def valid_public_key_bytes(public_key: object) -> bytes | None:
    if not isinstance(public_key, str) or len(public_key) != 64:
        return None
    try:
        decoded = bytes.fromhex(public_key)
    except ValueError:
        return None
    return decoded if len(decoded) == 32 else None


def _endorsed_views(raw: object) -> dict[int, int]:
    if not isinstance(raw, Mapping):
        raise ValueError("PoF endorsed_views must be a mapping")
    views: dict[int, int] = {}
    for height, view in raw.items():
        if not isinstance(height, str) or not height.isdecimal() or type(view) is not int or view < 0:
            raise ValueError("PoF endorsed_views entries must map a height to a view")
        views[int(height)] = view
    return views


class ProofOfFederation(BaseConsensus):
    """
    Legacy Proof of Federation block consensus.

    A Round-Robin based consensus mechanism suitable for semi-trusted consortiums.

    Key Features:
    - Rotating Leader: Authorities take turns creating blocks based on block height.
    - Deterministic Schedule: Leader = (BlockHeight + View) % (TotalAuthorities).
    - Failover: the view grows with the time since the previous block, so another leader takes over.
    """
    __slots__ = (
        '_signing_key', 'validator_metadata', 'validators', '_membership_epochs',
        '_last_seen_height', '_endorsed_hashes', '_endorsed_views', '_lock',
        '_round_state', '_state_storage', '_state_chain_name',
    )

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
        self._lock = threading.RLock()
        self._endorsed_hashes: dict[int, str] = {}
        self._endorsed_views: dict[int, int] = {}
        self._round_state: RoundState = RoundState()
        self.validators: list[str] = []  # Ordered list of validator IDs
        self.validator_metadata: dict[str, dict[str, object]] = {}
        self._membership_epochs: list[tuple[int, tuple[str, ...]]] = []
        self._last_seen_height: int = -1
        self._state_storage: object | None = None
        self._state_chain_name: str | None = None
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
            "enforce_rotation": True,
            "max_clock_drift_seconds": 300.0,
            "view_seconds": 10.0,
        }

    @property
    def public_key(self) -> str | None:
        """Hex-encoded public key derived from the node's signing key."""
        if self._signing_key is None:
            return None
        return self._signing_key.verify_key.encode(HexEncoder).decode()

    def get_validator_count(self) -> int:
        """Get the number of active validators."""
        with self._lock:
            return len(self.validators)

    def _note_height(self, block_index: int) -> None:
        is_height = isinstance(block_index, int) and not isinstance(block_index, bool)
        if is_height and block_index > self._last_seen_height:
            self._last_seen_height = block_index

    def _resolve_effective_height(self, effective_height: int | None) -> int:
        if effective_height is not None:
            if (
                not isinstance(effective_height, int)
                or isinstance(effective_height, bool)
                or effective_height < 0
            ):
                raise ValueError("effective_height must be a non-negative integer")
            return effective_height
        return self._last_seen_height + 1

    def _record_membership(self, effective_height: int | None = None) -> None:
        with self._lock:
            resolved_height = self._resolve_effective_height(effective_height)
            snapshot = tuple(self.validators)
            epochs = self._membership_epochs
            for position, (existing_height, existing_snapshot) in enumerate(epochs):
                if existing_height == resolved_height:
                    if existing_snapshot != snapshot:
                        self._membership_epochs[position] = (resolved_height, snapshot)
                    return
                if existing_height > resolved_height:
                    self._membership_epochs.insert(position, (resolved_height, snapshot))
                    return
            self._membership_epochs.append((resolved_height, snapshot))

    def _membership_for_height(self, block_index: int) -> tuple[str, ...]:
        with self._lock:
            if not self._membership_epochs:
                return tuple(self.validators)
            members: tuple[str, ...] = ()
            for effective_height, snapshot in self._membership_epochs:
                if effective_height > block_index:
                    break
                members = snapshot
            return members

    def add_validator(
        self,
        validator_id: str,
        metadata: Mapping[str, object] | None = None,
        effective_height: int | None = None,
    ) -> bool:
        """
        Add a validator to the federation.

        Args:
            validator_id: Unique identifier for the validator node.
            metadata: Info about the organization (e.g., "Hospital A", "University B").
                Must carry a hex-encoded 32-byte public_key.
            effective_height: Height at which this membership takes effect.
                None is accepted only before any chain height has been
                observed, and records the initial height 0 membership.

        Returns:
            True if added, False if already exists or the public key is
            already registered under a different validator id.

        Raises:
            ValueError: If public_key is missing or invalid, or if
                effective_height is omitted after chain history is observed.
        """
        meta = dict(metadata) if metadata is not None else {}
        public_key = meta.get("public_key")
        decoded_public_key = valid_public_key_bytes(public_key)
        if decoded_public_key is None:
            raise ValueError(
                f"validator {validator_id!r} requires a valid "
                "hex-encoded 32-byte public_key"
            )
        with self._lock:
            if validator_id in self.validators:
                return False
            if validator_id in self.validator_metadata:
                existing_key = self.validator_metadata[validator_id].get("public_key")
                if existing_key != public_key:
                    return False
            for existing_id, existing_meta in self.validator_metadata.items():
                if existing_id == validator_id:
                    continue
                existing_key = existing_meta.get("public_key")
                if valid_public_key_bytes(existing_key) == decoded_public_key:
                    return False
                if isinstance(existing_key, str) and isinstance(public_key, str) and existing_key == public_key:
                    return False
            previous_validators = list(self.validators)
            previous_metadata = dict(self.validator_metadata)
            previous_epochs = list(self._membership_epochs)
            self.validators.append(validator_id)
            # Keep list sorted to ensure deterministic order across all nodes
            self.validators.sort()
            self.validator_metadata[validator_id] = meta
            try:
                self._record_membership(effective_height)
                self._require_persisted_state_locked("add validator")
            except Exception:
                self.validators = previous_validators
                self.validator_metadata = previous_metadata
                self._membership_epochs = previous_epochs
                raise
            return True

    def remove_validator(
        self, validator_id: str, effective_height: int | None = None
    ) -> bool:
        """
        Remove a validator from the federation.

        Args:
            validator_id: ID to remove.
            effective_height: Height at which the removal takes effect.

        Returns:
            True if removed, False if not found.
        """
        with self._lock:
            if validator_id in self.validators:
                previous_validators = list(self.validators)
                previous_epochs = list(self._membership_epochs)
                self.validators.remove(validator_id)
                try:
                    self._record_membership(effective_height)
                    self._require_persisted_state_locked("remove validator")
                except Exception:
                    self.validators = previous_validators
                    self._membership_epochs = previous_epochs
                    raise
                return True
            return False

    @property
    def authorities(self) -> set[str]:
        with self._lock:
            return set(self.validators)

    def add_authority(
        self,
        authority_id: str,
        metadata: Mapping[str, object] | None = None,
        effective_height: int | None = None,
    ) -> bool:
        """Alias for add_validator for compatibility."""
        return self.add_validator(authority_id, metadata, effective_height)

    def remove_authority(
        self, authority_id: str, effective_height: int | None = None
    ) -> bool:
        """Alias for remove_validator for compatibility."""
        return self.remove_validator(authority_id, effective_height=effective_height)

    def is_authority(self, authority_id: str) -> bool:
        """Check if an ID is an active authority/validator."""
        with self._lock:
            return authority_id in self.validators

    def get_current_leader(self, block_index: int, view: int = 0) -> str | None:
        """
        Determine the expected leader for a specific block index.
    
        Algorithm: Leader = Validators[ (BlockIndex + View) % ValidatorCount ]
    
        Args:
            block_index: The height/index of the block to be created.
            view: How many leader slots have passed since the previous block.
        
        Returns:
            The validator_id of the expected leader, or None if no validators.
        """
        with self._lock:
            if not self.validators:
                return None
            self._note_height(block_index)
            members = self._membership_for_height(block_index)
            if not members:
                return None
            leader_idx = (block_index + view) % len(members)
            return members[leader_idx]

    def view_at(self, previous_block: Block, now: float) -> int | None:
        started = 0.0 if previous_block.index == 0 else previous_block.timestamp + self.block_spacing()
        return None if now < started else int((now - started) // self.config["view_seconds"])

    def is_timely(self, block: Block, now: float) -> bool:
        return block.timestamp <= now + self.config["view_seconds"]

    def quorum_at(self, block_index: int) -> int:
        return required_quorum(len(self._membership_for_height(block_index)), None)

    def public_key_at(self, block_index: int, validator_id: str) -> str | None:
        with self._lock:
            if validator_id not in self._membership_for_height(block_index):
                return None
            public_key = self.validator_metadata.get(validator_id, {}).get("public_key")
        return public_key if isinstance(public_key, str) else None

    def can_create_block(self, authority_id: str | None = None) -> bool:
        """
        Check if the authority can create a block.
    
        Args:
            authority_id: The ID of the authority attempting to create a block.
        
        Returns:
            True if the authority can create a block, False otherwise.
        """
        with self._lock:
            # 1. Check if we have enough validators
            min_validators = self.config.get("min_validators", 3)
            if len(self.validators) < min_validators:
                return False

            # 2. If authority_id provided, check if it's a valid validator
            if authority_id and authority_id not in self.validators:
                return False

            return True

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
        if block.previous_hash != previous_block.hash:
            return False
        if block.index != previous_block.index + 1:
            return False

        # 2. Timing check
        time_diff = block.timestamp - previous_block.timestamp
        # Allow slight leniency (drifting clocks), e.g., 80% of interval
        if time_diff < self.config["block_interval"] * 0.8:
            return False
        max_drift = self.config.get("max_clock_drift_seconds", 300.0)
        if not isinstance(max_drift, (int, float)) or block.timestamp > time.time() + max_drift:
            return False

        # 3. Federation endorsements: trailing consensus_finalization events
        endorsements = trailing_endorsements(block)
        view = endorsement_view(endorsements[0]) if endorsements else None
        if view is None:
            return False
        with self._lock:
            self._note_height(block.index)
            members = self._membership_for_height(block.index)
            min_validators = self.config.get("min_validators", 3)
            enforce_rotation = bool(self.config.get("enforce_rotation", True))
            has_missing_metadata = any(
                vid not in self.validator_metadata for vid in members
            )
            member_metadata = {
                vid: dict(self.validator_metadata[vid])
                for vid in members
                if vid in self.validator_metadata
            }
            expected_leader = self.get_current_leader(block.index, view) if enforce_rotation else None
        if not members:
            return False
        if len(members) < min_validators:
            return False
        if has_missing_metadata:
            logger.error("Block %d membership is missing validator metadata", block.index)
            return False
        if enforce_rotation and not expected_leader:
            return False

        # 4. Quorum verification over the membership epoch for this height
        if not verify_block_quorum(
            block,
            member_metadata,
            signer_id=expected_leader if enforce_rotation else None,
            required_count=required_quorum(len(members), None),
            settings_obj=self._settings,
        ):
            logger.error("Block %d federation quorum verification FAILED", block.index)
            return False

        return True

    def bind_consensus_storage(self, storage: object, chain_name: str) -> None:
        if not isinstance(chain_name, str) or not chain_name:
            raise ValueError("PoF consensus storage requires a non-empty chain name")
        loader = getattr(storage, "load_consensus_state", None)
        saver = getattr(storage, "save_consensus_state", None)
        if not callable(loader) or not callable(saver):
            raise ValueError(
                "PoF consensus storage must implement save/load_consensus_state"
            )
        with self._lock:
            if self._state_storage is storage and self._state_chain_name == chain_name:
                return
            saved = loader(chain_name)
            if saved is not None:
                if not isinstance(saved, Mapping):
                    raise ValueError("Persisted PoF consensus state must be a mapping")
                self.import_state(saved)
                self._validate_restored_membership_locked()
            previous_storage = self._state_storage
            previous_name = self._state_chain_name
            self._state_storage = storage
            self._state_chain_name = chain_name
            try:
                if saved is None or self.export_state() != dict(saved):
                    self._require_persisted_state_locked("initialization")
            except Exception:
                self._state_storage = previous_storage
                self._state_chain_name = previous_name
                raise

    def _validate_restored_membership_locked(self) -> None:
        for _, members in self._membership_epochs:
            for validator_id in members:
                metadata = self.validator_metadata.get(validator_id)
                if (
                    not isinstance(metadata, Mapping)
                    or valid_public_key_bytes(metadata.get("public_key")) is None
                ):
                    raise ValueError(
                        f"Persisted PoF membership for {validator_id!r} is missing validator metadata"
                    )
        if self._membership_epochs:
            self.validators = sorted(self._membership_epochs[-1][1])

    def _persist_state_locked(self) -> bool:
        storage = self._state_storage
        chain_name = self._state_chain_name
        if storage is None or chain_name is None:
            return True
        saver = getattr(storage, "save_consensus_state", None)
        if not callable(saver):
            logger.error("PoF consensus storage does not support state persistence")
            return False
        try:
            saved = saver(chain_name, self.export_state())
        except Exception as exc:
            logger.error("PoF consensus state persistence failed: %s", exc)
            return False
        if saved is not True:
            logger.error("PoF consensus state persistence was rejected")
            return False
        return True

    def _require_persisted_state_locked(self, action: str) -> None:
        if not self._persist_state_locked():
            raise RuntimeError(
                f"PoF {action} refused: consensus state could not be persisted"
            )

    def load_round_state(self) -> RoundState:
        with self._lock:
            return self._round_state

    def save_round_state(self, state: RoundState) -> bool:
        with self._lock:
            previous = (self._round_state, self._endorsed_hashes, self._endorsed_views)
            final_height = -1 if state.finality is None else state.finality.height
            self._round_state = state
            self._endorsed_hashes = {
                height: value for height, value in self._endorsed_hashes.items() if height > final_height
            }
            self._endorsed_views = {
                height: value for height, value in self._endorsed_views.items() if height > final_height
            }
            if self._persist_state_locked():
                return True
            self._round_state, self._endorsed_hashes, self._endorsed_views = previous
            return False

    def sign_vote(self, message: bytes) -> str | None:
        if self._signing_key is None or self.own_leader_id() is None:
            return None
        return self._signing_key.sign(message).signature.hex()

    def _may_endorse_locked(self, height: int, block_hash: str, view: int) -> bool:
        endorsed_hash = self._endorsed_hashes.get(height)
        if endorsed_hash is None:
            return True
        endorsed_view = self._endorsed_views.get(height, 0)
        return view > endorsed_view or (view == endorsed_view and block_hash == endorsed_hash)

    def _record_endorsement_locked(self, height: int, block_hash: str, view: int) -> bool:
        previous = (dict(self._endorsed_hashes), dict(self._endorsed_views))
        self._endorsed_hashes[height] = block_hash
        self._endorsed_views[height] = view
        if self._persist_state_locked():
            return True
        self._endorsed_hashes, self._endorsed_views = previous
        return False

    def finalize_block(self, block: Block, authority_id: str | None = None, view: int = 0) -> Block:
        """Finalize block by attaching the rotating leader's endorsement."""
        with self._lock:
            if not authority_id:
                raise RuntimeError("PoF finalize refused: authority_id is required")
            if not self.can_create_block(authority_id):
                raise RuntimeError(
                    f"PoF finalize refused: {authority_id} cannot create blocks "
                    f"at height {block.index}"
                )
            if self.config.get("enforce_rotation", True):
                expected_leader = self.get_current_leader(block.index, view)
                if authority_id != expected_leader:
                    raise RuntimeError(
                        f"PoF finalize refused: {authority_id} is not the rotation "
                        f"leader for height {block.index}"
                    )
            unsigned = strip_endorsements(block)
            if not self._may_endorse_locked(block.index, unsigned.hash, view):
                raise RuntimeError(
                    f"PoF finalize refused: height {block.index} already endorsed "
                    "with a different block hash"
                )
            if self._signing_key is None:
                raise RuntimeError(
                    f"PoF finalize refused: no signature produced for height {block.index}"
                )
            registered = self.validator_metadata.get(authority_id, {}).get("public_key")
            if registered != self.public_key:
                raise RuntimeError(
                    f"PoF finalize refused: instance key does not match {authority_id}"
                )
            signature = create_federation_signature(unsigned, self._signing_key, view)
            if not signature:
                raise RuntimeError(
                    f"PoF finalize refused: no signature produced for height {block.index}"
                )
            if not self._record_endorsement_locked(block.index, unsigned.hash, view):
                raise RuntimeError(
                    "PoF finalize refused: consensus state could not be persisted"
                )
            events = unsigned.to_event_list()
            events.append(
                endorsement_event(unsigned, authority_id, signature, len(self.validators), view)
            )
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
        with self._lock:
            if authority_id not in self.validators:
                return block
            if len(self.validators) < self.minimum_validators():
                logger.warning(
                    "PoF endorsement refused: federation has fewer than %d validators",
                    self.minimum_validators(),
                )
                return block
            registered = self.validator_metadata.get(authority_id, {}).get("public_key")
            if self.public_key is None or registered != self.public_key:
                logger.warning(
                    "PoF endorsement refused: instance key does not match %s", authority_id
                )
                return block
            unsigned = strip_endorsements(block)
            if not self._may_endorse_locked(block.index, unsigned.hash, 0):
                logger.warning(
                    "PoF endorsement refused: height %d already endorsed with a "
                    "different block hash",
                    block.index,
                )
                return block
            signature = create_federation_signature(unsigned, self._signing_key)
            if not signature:
                return block
            if not self._record_endorsement_locked(block.index, unsigned.hash, 0):
                return block
            events = block.to_event_list()
            events.append(
                endorsement_event(unsigned, authority_id, signature, len(self.validators))
            )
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
        base = strip_endorsements(block)
        events = base.to_event_list()
        with self._lock:
            members = self._membership_for_height(base.index)
            member_metadata = {
                validator_id: dict(self.validator_metadata[validator_id])
                for validator_id in members
                if validator_id in self.validator_metadata
            }
        seen: set[str] = set()
        for endorsed in endorsed_blocks:
            for details in trailing_endorsements(endorsed):
                leader_id = details.get("leader_id")
                if not isinstance(leader_id, str) or leader_id in seen:
                    continue
                if endorsement_defect(details, base, member_metadata, settings_obj=self._settings) is not None:
                    logger.warning(
                        "PoF assembly dropped invalid endorsement from %r for height %d",
                        leader_id, base.index,
                    )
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
                self.add_validator(
                    leader_id, {"public_key": public_key}, effective_height=0
                )

    def minimum_validators(self) -> int:
        configured = self.config.get("min_validators", 3)
        if isinstance(configured, int) and not isinstance(configured, bool):
            return configured
        return 3

    def own_leader_id(self) -> str | None:
        """Return this instance's leader id, matched by its signing public key."""
        public_key = self.public_key
        if public_key is None:
            return None
        with self._lock:
            for leader_id in self.validators:
                metadata = self.validator_metadata.get(leader_id, {})
                if metadata.get("public_key") == public_key:
                    return leader_id
            return None

    def export_state(self) -> dict[str, object]:
        with self._lock:
            membership_epochs: list[list[object]] = [
                [height, list(snapshot)]
                for height, snapshot in sorted(self._membership_epochs)
            ]
            endorsed_hashes = {
                str(height): block_hash
                for height, block_hash in sorted(self._endorsed_hashes.items())
            }
            validator_public_keys = {
                validator_id: public_key
                for validator_id, metadata in sorted(self.validator_metadata.items())
                if isinstance(public_key := metadata.get("public_key"), str)
                and valid_public_key_bytes(public_key) is not None
            }
            state: dict[str, object] = {
                "membership_epochs": membership_epochs,
                "endorsed_hashes": endorsed_hashes,
            }
            endorsed_views = {str(height): view for height, view in sorted(self._endorsed_views.items()) if view}
            if endorsed_views:
                state["endorsed_views"] = endorsed_views
            if self._round_state != RoundState():
                state["round"] = self._round_state.to_dict()
            if validator_public_keys:
                state["validator_public_keys"] = validator_public_keys
            return state

    def import_state(self, state: Mapping[str, object]) -> None:
        if not isinstance(state, Mapping):
            raise ValueError("PoF state must be a mapping")
        if "membership_epochs" not in state or "endorsed_hashes" not in state:
            raise ValueError("PoF state requires membership_epochs and endorsed_hashes")
        raw_epochs = state["membership_epochs"]
        raw_endorsed = state["endorsed_hashes"]
        endorsed_views = _endorsed_views(state.get("endorsed_views", {}))
        round_state = RoundState.from_dict(state.get("round"))
        raw_validator_keys = state.get("validator_public_keys", {})
        if not isinstance(raw_epochs, (list, tuple)):
            raise ValueError("PoF membership_epochs must be a list")
        if not isinstance(raw_endorsed, Mapping):
            raise ValueError("PoF endorsed_hashes must be a mapping")
        if not isinstance(raw_validator_keys, Mapping):
            raise ValueError("PoF validator_public_keys must be a mapping")
        epochs_by_height: dict[int, tuple[str, ...]] = {}
        for entry in raw_epochs:
            if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                raise ValueError("PoF membership_epochs entries must be [height, members]")
            raw_height, raw_members = entry
            if not isinstance(raw_height, int) or isinstance(raw_height, bool):
                raise ValueError("PoF membership epoch height must be an integer")
            if not isinstance(raw_members, (list, tuple)):
                raise ValueError("PoF membership epoch members must be a list")
            if any(not isinstance(member, str) for member in raw_members):
                raise ValueError("PoF membership epoch members must be strings")
            epochs_by_height[raw_height] = tuple(raw_members)
        endorsed_hashes: dict[int, str] = {}
        for raw_height, block_hash in raw_endorsed.items():
            if isinstance(raw_height, bool):
                raise ValueError("PoF endorsed_hashes height must be an integer")
            if isinstance(raw_height, int):
                height = raw_height
            elif isinstance(raw_height, str):
                try:
                    height = int(raw_height)
                except ValueError:
                    raise ValueError(
                        "PoF endorsed_hashes height must be an integer"
                    ) from None
                if raw_height.strip() != raw_height or not raw_height:
                    raise ValueError("PoF endorsed_hashes height must be an integer")
            else:
                raise ValueError("PoF endorsed_hashes height must be an integer")
            if not isinstance(block_hash, str) or not block_hash:
                raise ValueError("PoF endorsed_hashes values must be non-empty strings")
            endorsed_hashes[height] = block_hash
        validator_keys: dict[str, str] = {}
        seen_keys: dict[bytes, str] = {}
        for raw_validator_id, public_key in raw_validator_keys.items():
            if not isinstance(raw_validator_id, str) or not raw_validator_id:
                raise ValueError("PoF validator_public_keys ids must be non-empty strings")
            decoded = valid_public_key_bytes(public_key)
            if decoded is None:
                raise ValueError(
                    f"PoF validator {raw_validator_id!r} requires a valid public key"
                )
            if decoded in seen_keys:
                raise ValueError("PoF validator_public_keys contains duplicate keys")
            seen_keys[decoded] = raw_validator_id
            validator_keys[raw_validator_id] = public_key
        with self._lock:
            for validator_id, public_key in validator_keys.items():
                own_key = valid_public_key_bytes(public_key)
                existing = self.validator_metadata.get(validator_id)
                if existing is not None:
                    existing_key = existing.get("public_key")
                    if existing_key is not None and existing_key != public_key:
                        raise ValueError(
                            f"PoF validator {validator_id!r} conflicts with existing key"
                        )
                for other_id, other_meta in self.validator_metadata.items():
                    if other_id == validator_id:
                        continue
                    if valid_public_key_bytes(other_meta.get("public_key")) == own_key:
                        raise ValueError(
                            f"PoF validator {validator_id!r} duplicates {other_id!r} public key"
                        )
            for validator_id, public_key in validator_keys.items():
                metadata = dict(self.validator_metadata.get(validator_id, {}))
                metadata["public_key"] = public_key
                self.validator_metadata[validator_id] = metadata
                if validator_id not in self.validators:
                    self.validators.append(validator_id)
            self.validators.sort()
            self._membership_epochs = [
                (height, epochs_by_height[height]) for height in sorted(epochs_by_height)
            ]
            if self._membership_epochs:
                self.validators = sorted(self._membership_epochs[-1][1])
            self._endorsed_hashes = endorsed_hashes
            self._endorsed_views = endorsed_views
            self._round_state = round_state

    def verify_endorsement_proposal(
        self, block: Block, previous_block: Block | None, view: int = 0
    ) -> bool:
        """Verify a leader proposal before this node endorses its hash.

        Checks the rotation leader's trailing endorsement signature over the
        unsigned block hash, the previous-hash link against the local chain,
        and per-event certification of every unsigned event. Endorsing is
        refused unless all checks pass.
        """
        if not block.validate_structure():
            return False
        unsigned = strip_endorsements(block)
        endorsements = trailing_endorsements(block)
        if not endorsements:
            return False
        if self.config["enforce_rotation"]:
            expected_leader = self.get_current_leader(block.index, view)
            if expected_leader is None or endorsements[0].get("leader_id") != expected_leader:
                return False
        with self._lock:
            member_metadata = {leader: dict(metadata) for leader, metadata in self.validator_metadata.items()}
        seen_leaders: set[object] = set()
        for details in endorsements:
            leader_id = details.get("leader_id")
            if leader_id in seen_leaders or endorsement_view(details) != view or endorsement_defect(
                details, unsigned, member_metadata, settings_obj=self._settings
            ) is not None:
                return False
            seen_leaders.add(leader_id)

        if block.index == 0:
            if previous_block is not None or block.previous_hash not in {"0", "0" * 64}:
                return False
        elif previous_block is None or previous_block.hash != block.previous_hash:
            return False

        from hierachain.consensus.ordering.certifier import EventCertifier
        from hierachain.consensus.ordering.types import EventStatus, PendingEvent

        certifier = EventCertifier()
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

    def verify_endorsement_signature(
        self, details: Mapping[str, object], block: Block
    ) -> bool:
        leader_id = details.get("leader_id")
        with self._lock:
            metadata = {leader_id: dict(self.validator_metadata[leader_id])} if (
                isinstance(leader_id, str) and leader_id in self.validator_metadata
            ) else {}
        return endorsement_defect(
            details, strip_endorsements(block), metadata, settings_obj=self._settings
        ) is None

    def sign_endorsement(
        self, block_hash: str, authority_id: str, round_index: int, view: int = 0
    ) -> dict[str, object] | None:
        """Sign an endorsement for block_hash as authority_id, if this instance owns that key."""
        with self._lock:
            if authority_id not in self.validators or self._signing_key is None:
                return None
            if len(self.validators) < self.minimum_validators():
                logger.warning(
                    "PoF endorsement refused: federation has fewer than %d validators",
                    self.minimum_validators(),
                )
                return None
            registered = self.validator_metadata.get(authority_id, {}).get("public_key")
            if registered != self.public_key:
                return None
            if not self._may_endorse_locked(round_index, block_hash, view):
                logger.warning(
                    "PoF endorsement refused: height %s already endorsed with a "
                    "different block hash",
                    round_index,
                )
                return None
            message = endorsement_message(block_hash, round_index, view)
            signature = self._signing_key.sign(message).signature.hex()
            if not self._record_endorsement_locked(round_index, block_hash, view):
                return None
            details: dict[str, object] = {
                "consensus_type": "proof_of_federation",
                "leader_id": authority_id,
                "signature": signature,
                "block_hash": block_hash,
                "validators_count": len(self.validators),
                "round": round_index,
                "finalized_at": time.time(),
            }
            if view:
                details["view"] = view
            return details

    def verify_quorum_signatures(
        self,
        message: bytes,
        signatures: list[dict[str, str]],
        required_count: int | None = None,
        block_index: int | None = None,
    ) -> bool:
        """Verify that a message is signed by a quorum of validators."""
        if block_index is not None and (
            not isinstance(block_index, int)
            or isinstance(block_index, bool)
            or block_index < 0
        ):
            raise ValueError("block_index must be a non-negative integer")
        with self._lock:
            if block_index is None:
                validators_snapshot = list(self.validators)
            else:
                validators_snapshot = list(self._membership_for_height(block_index))
            metadata_snapshot = {
                validator_id: dict(self.validator_metadata[validator_id])
                for validator_id in validators_snapshot
                if validator_id in self.validator_metadata
            }
        if not validators_snapshot:
            return False

        required_count = required_quorum(
            len(validators_snapshot), required_count
        )
        if len(signatures) < required_count:
            return False

        valid_count: int = 0
        seen_public_keys: set[str] = set()

        for sig_entry in signatures:
            validator_id = sig_entry.get("validator_id")
            if is_signature_valid(
                sig_entry, message, validators_snapshot,
                metadata_snapshot, seen_public_keys
            ):
                valid_count += 1
                public_key = metadata_snapshot.get(validator_id or "", {}).get("public_key")
                if isinstance(public_key, str):
                    seen_public_keys.add(public_key)

            if valid_count >= required_count:
                return True

        return False
