"""Rotating-leader endorsement layer linking PoA leader nodes."""

import ipaddress
import json
import os
import threading
import time
from collections.abc import Iterable, Mapping
from urllib.parse import urlparse

from nacl.encoding import HexEncoder
from nacl.signing import SigningKey

from hierachain.config.secure_logging import get_security_logger
from hierachain.config.settings import Settings, settings
from hierachain.consensus.base_consensus import BaseConsensus, ConsensusConfig, _verify_block_zk_proof
from hierachain.core.block import Block
from hierachain.core.cryptographic import verify_signature

logger = get_security_logger()


def endorsement_message(block_hash: str, round_index: int) -> bytes:
    return f"hierachain-pof-v1:{round_index}:{block_hash}".encode("utf-8")


def _valid_public_key_bytes(public_key: object) -> bytes | None:
    if not isinstance(public_key, str) or len(public_key) != 64:
        return None
    try:
        decoded = bytes.fromhex(public_key)
    except ValueError:
        return None
    return decoded if len(decoded) == 32 else None


def _signature_matches(
    public_key: str, block_hash: str, round_index: int, signature: str,
    *, settings_obj: Settings | None = None,
) -> bool:
    if verify_signature(public_key, endorsement_message(block_hash, round_index), signature):
        return True
    active_settings = settings_obj or settings
    if not getattr(active_settings, "POF_ALLOW_LEGACY_SIGNATURES", False):
        return False
    logger.warning(
        "PoF accepted a legacy raw-hash signature; migrate to domain-separated endorsements"
    )
    return verify_signature(public_key, block_hash.encode("utf-8"), signature)


class ProofOfFederation(BaseConsensus):
    """
    Legacy Proof of Federation block consensus.

    A Round-Robin based consensus mechanism suitable for semi-trusted consortiums.

    Key Features:
    - Rotating Leader: Authorities take turns creating blocks based on block height.
    - Deterministic Schedule: Leader = (BlockHeight) % (TotalAuthorities).
    """
    __slots__ = (
        '_signing_key', 'validator_metadata', 'validators', '_membership_epochs',
        '_last_seen_height', '_endorsed_hashes', '_lock',
        '_state_storage', '_state_chain_name',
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
            "max_block_gap_seconds": 3600.0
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
        decoded_public_key = _valid_public_key_bytes(public_key)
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
                if _valid_public_key_bytes(existing_key) == decoded_public_key:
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

    def get_current_leader(self, block_index: int) -> str | None:
        """
        Determine the expected leader for a specific block index.
    
        Algorithm: Leader = Validators[ BlockIndex % ValidatorCount ]
    
        Args:
            block_index: The height/index of the block to be created.
        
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
        max_gap_value = self.config.get("max_block_gap_seconds", 3600.0)
        if isinstance(max_gap_value, (int, float)) and not isinstance(max_gap_value, bool):
            max_gap = float(max_gap_value)
        else:
            max_gap = 3600.0
        if time_diff > max_gap:
            return False

        # 3. Federation endorsements: trailing consensus_finalization events
        endorsements = _trailing_endorsements(block)
        if not endorsements:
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
            expected_leader = self.get_current_leader(block.index) if enforce_rotation else None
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
        if not _verify_block_quorum(
            block,
            member_metadata,
            signer_id=expected_leader if enforce_rotation else None,
            required_count=_get_required_quorum_count(len(members), None),
            settings_obj=self._settings,
        ):
            logger.error("Block %d federation quorum verification FAILED", block.index)
            return False

        # 5. ZK Proof Verification (if enabled)
        # Uses shared implementation from BaseConsensus
        zk_valid = _verify_block_zk_proof(
            block,
            previous_block,
            bind_block_merkle_roots=True,
            settings_obj=self._settings,
        )
        if not zk_valid:
            logger.error("Block %d ZK proof verification FAILED", block.index)
            return False
        logger.debug("Block %d ZK proof verified", block.index)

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
                    or _valid_public_key_bytes(metadata.get("public_key")) is None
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

    def finalize_block(self, block: Block, authority_id: str | None = None) -> Block:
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
                expected_leader = self.get_current_leader(block.index)
                if authority_id != expected_leader:
                    raise RuntimeError(
                        f"PoF finalize refused: {authority_id} is not the rotation "
                        f"leader for height {block.index}"
                    )
            unsigned = _strip_endorsements(block)
            endorsed_hash = self._endorsed_hashes.get(block.index)
            if endorsed_hash is not None and endorsed_hash != unsigned.hash:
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
            signature = _create_federation_signature(unsigned, self._signing_key)
            if not signature:
                raise RuntimeError(
                    f"PoF finalize refused: no signature produced for height {block.index}"
                )
            previous_endorsed = self._endorsed_hashes.get(block.index)
            self._endorsed_hashes[block.index] = unsigned.hash
            try:
                self._require_persisted_state_locked("finalize")
            except Exception:
                if previous_endorsed is None:
                    self._endorsed_hashes.pop(block.index, None)
                else:
                    self._endorsed_hashes[block.index] = previous_endorsed
                raise
            events = unsigned.to_event_list()
            events.append(
                _endorsement_event(unsigned, authority_id, signature, len(self.validators))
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
            unsigned = _strip_endorsements(block)
            endorsed_hash = self._endorsed_hashes.get(block.index)
            if endorsed_hash is not None and endorsed_hash != unsigned.hash:
                logger.warning(
                    "PoF endorsement refused: height %d already endorsed with a "
                    "different block hash",
                    block.index,
                )
                return block
            signature = _create_federation_signature(unsigned, self._signing_key)
            if not signature:
                return block
            previous_endorsed = self._endorsed_hashes.get(block.index)
            self._endorsed_hashes[block.index] = unsigned.hash
            if not self._persist_state_locked():
                if previous_endorsed is None:
                    self._endorsed_hashes.pop(block.index, None)
                else:
                    self._endorsed_hashes[block.index] = previous_endorsed
                return block
            events = block.to_event_list()
            events.append(
                _endorsement_event(unsigned, authority_id, signature, len(self.validators))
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
        base = _strip_endorsements(block)
        events = base.to_event_list()
        with self._lock:
            members = self._membership_for_height(base.index)
            member_ids = set(members)
            member_metadata = {
                validator_id: dict(self.validator_metadata[validator_id])
                for validator_id in members
                if validator_id in self.validator_metadata
            }
        seen: set[str] = set()
        for endorsed in endorsed_blocks:
            for details in _trailing_endorsements(endorsed):
                leader_id = details.get("leader_id")
                if not isinstance(leader_id, str) or leader_id in seen:
                    continue
                if not _valid_endorsement_for_block(
                    details, base, member_ids, member_metadata,
                    settings_obj=self._settings,
                ):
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
                and _valid_public_key_bytes(public_key) is not None
            }
            state: dict[str, object] = {
                "membership_epochs": membership_epochs,
                "endorsed_hashes": endorsed_hashes,
            }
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
            decoded = _valid_public_key_bytes(public_key)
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
                decoded = _valid_public_key_bytes(public_key)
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
                    if _valid_public_key_bytes(other_meta.get("public_key")) == decoded:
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

    def rebuild_endorsed_hashes(self, blocks: Iterable[Block]) -> None:
        with self._lock:
            changed = False
            for block in blocks:
                if block.index in self._endorsed_hashes:
                    continue
                for details in _trailing_endorsements(block):
                    if self.verify_endorsement_signature(details, block):
                        self._endorsed_hashes[block.index] = _strip_endorsements(block).hash
                        changed = True
                        break
            if changed:
                self._require_persisted_state_locked("rebuild endorsed hashes")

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
                or details.get("consensus_type") != "proof_of_federation"
                or details.get("block_hash") != unsigned.hash
                or details.get("round") != block.index
                or not isinstance(signature, str)
                or not signature
            ):
                return False
            with self._lock:
                public_key = self.validator_metadata.get(leader_id, {}).get("public_key")
            if not isinstance(public_key, str) or not public_key:
                return False
            if not _signature_matches(public_key, unsigned.hash, block.index, signature, settings_obj=self._settings):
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

    def verify_endorsement_signature(
        self, details: Mapping[str, object], block: Block
    ) -> bool:
        try:
            leader_id = details.get("leader_id")
            if not isinstance(leader_id, str) or not leader_id:
                return False
            with self._lock:
                metadata = self.validator_metadata.get(leader_id)
                if metadata is None:
                    return False
                public_key = metadata.get("public_key")
            unsigned = _strip_endorsements(block)
            if details.get("block_hash") != unsigned.hash:
                return False
            round_value = details.get("round")
            if not isinstance(round_value, int) or isinstance(round_value, bool):
                return False
            if round_value != block.index:
                return False
            signature = details.get("signature")
            if not isinstance(signature, str) or not signature:
                return False
            if not isinstance(public_key, str) or not public_key:
                return False
            return _signature_matches(public_key, unsigned.hash, block.index, signature, settings_obj=self._settings)
        except Exception:
            return False

    def sign_endorsement(
        self, block_hash: str, authority_id: str, round_index: int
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
            endorsed_hash = self._endorsed_hashes.get(round_index)
            if endorsed_hash is not None and endorsed_hash != block_hash:
                logger.warning(
                    "PoF endorsement refused: height %s already endorsed with a "
                    "different block hash",
                    round_index,
                )
                return None
            message = endorsement_message(block_hash, round_index)
            signature = self._signing_key.sign(message).signature.hex()
            previous_endorsed = self._endorsed_hashes.get(round_index)
            self._endorsed_hashes[round_index] = block_hash
            if not self._persist_state_locked():
                if previous_endorsed is None:
                    self._endorsed_hashes.pop(round_index, None)
                else:
                    self._endorsed_hashes[round_index] = previous_endorsed
                return None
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

        required_count = _get_required_quorum_count(
            len(validators_snapshot), required_count
        )
        if len(signatures) < required_count:
            return False

        valid_count: int = 0
        seen_public_keys: set[str] = set()

        for sig_entry in signatures:
            validator_id = sig_entry.get("validator_id")
            if _is_signature_valid(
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

    Signs a domain-separated endorsement message for the block.

    Args:
        block: Block to sign.
        signing_key: Ed25519 signing key of the leader.

    Returns:
        Hex-encoded Ed25519 signature, or empty string if no signing key.
    """
    if signing_key is None:
        logger.warning("No signing key configured for PoF — cannot sign block %d", block.index)
        return ""
    message = endorsement_message(block.hash, block.index)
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
    seen_public_keys: set[str]
) -> bool:
    """Validate a single signature from the signatures list."""
    validator_id = sig_entry.get("validator_id")
    signature = sig_entry.get("signature")

    if not validator_id or not signature:
        return False

    if validator_id not in validators:
        return False

    public_key = validator_metadata.get(validator_id, {}).get("public_key")
    if not isinstance(public_key, str) or not public_key:
        return False

    if public_key in seen_public_keys:
        return False

    return verify_signature(public_key, message, signature)


def _valid_endorsement_for_block(
    details: Mapping[str, object],
    block: Block,
    member_ids: set[str],
    member_metadata: Mapping[str, Mapping[str, object]],
    settings_obj: Settings | None = None,
) -> bool:
    leader_id = details.get("leader_id")
    signature = details.get("signature")
    if not isinstance(leader_id, str) or leader_id not in member_ids:
        return False
    metadata = member_metadata.get(leader_id)
    if metadata is None:
        return False
    public_key = metadata.get("public_key")
    if not isinstance(public_key, str) or not public_key:
        return False
    if details.get("consensus_type") != "proof_of_federation":
        return False
    if details.get("block_hash") != block.hash:
        return False
    round_value = details.get("round")
    if (
        not isinstance(round_value, int)
        or isinstance(round_value, bool)
        or round_value != block.index
    ):
        return False
    if not isinstance(signature, str) or not signature:
        return False
    return _signature_matches(
        public_key, block.hash, block.index, signature, settings_obj=settings_obj
    )


def _verify_block_quorum(
    block: Block,
    validator_metadata: Mapping[str, Mapping[str, object]],
    signer_id: str | None = None,
    required_count: int | None = None,
    settings_obj: Settings | None = None,
) -> bool:
    """Verify trailing leader endorsements form a quorum over the block payload.

    Distinct valid endorsements are counted and invalid endorsements are
    skipped; the collected distinct valid endorsements must reach
    required_count (default: 2n/3 + 1 of validator_metadata).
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
    signer_valid = False
    for details in endorsements:
        leader_id = details.get("leader_id")
        signature = details.get("signature")
        block_hash = details.get("block_hash")
        round_value = details.get("round")
        if (
            not isinstance(leader_id, str)
            or leader_id in seen
            or leader_id not in validator_metadata
        ):
            logger.warning(
                "Block %d skipping invalid federation endorsement from %r",
                block.index, leader_id,
            )
            continue
        if details.get("consensus_type") != "proof_of_federation":
            logger.warning(
                "Block %d skipping endorsement from %s with an invalid consensus type",
                block.index, leader_id,
            )
            continue
        if not isinstance(signature, str) or not signature:
            logger.warning(
                "Block %d skipping federation endorsement from %s without a signature",
                block.index, leader_id,
            )
            continue
        if not isinstance(block_hash, str) or block_hash != unsigned.hash:
            logger.warning(
                "Block %d skipping federation endorsement from %s for another hash",
                block.index, leader_id,
            )
            continue
        if (
            not isinstance(round_value, int)
            or isinstance(round_value, bool)
            or round_value != block.index
        ):
            logger.warning(
                "Block %d skipping federation endorsement from %s for another round",
                block.index, leader_id,
            )
            continue
        public_key = validator_metadata.get(leader_id, {}).get("public_key")
        if not isinstance(public_key, str) or not public_key:
            logger.warning(
                "Block %d skipping federation endorsement from %s without a public key",
                block.index, leader_id,
            )
            continue
        if not _signature_matches(
            public_key, block_hash, block.index, signature, settings_obj=settings_obj
        ):
            logger.warning(
                "Block %d skipping federation endorsement from %s with an invalid signature",
                block.index, leader_id,
            )
            continue
        seen.add(leader_id)
        if leader_id == signer_id:
            signer_valid = True
    if signer_id is not None and not signer_valid:
        logger.warning(
            "Block %d lacks a valid endorsement from scheduled leader %s",
            block.index, signer_id,
        )
        return False
    if len(seen) < required:
        logger.warning(
            "Block %d quorum endorsements %d below required %d",
            block.index, len(seen), required,
        )
        return False
    return True


def validators_from_env() -> dict[str, dict[str, str]]:
    """Parse HRC_POF_VALIDATORS: JSON object leader_id -> {public_key, base_url, transport_token}."""
    raw = os.getenv("HRC_POF_VALIDATORS", "").strip()
    if not raw:
        return {}
    parsed: object = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("HRC_POF_VALIDATORS must be a JSON object")
    result: dict[str, dict[str, str]] = {}
    seen_public_keys: set[bytes] = set()
    for leader_id, entry in parsed.items():
        if not isinstance(leader_id, str) or not leader_id or not isinstance(entry, dict):
            raise ValueError("HRC_POF_VALIDATORS entries must be objects keyed by leader id")
        public_key = entry.get("public_key")
        base_url = entry.get("base_url", "")
        transport_token = entry.get("transport_token", "")
        if not isinstance(public_key, str) or not public_key:
            raise ValueError(f"HRC_POF_VALIDATORS entry {leader_id!r} requires a public_key string")
        decoded_public_key = _valid_public_key_bytes(public_key)
        if decoded_public_key is None:
            raise ValueError(
                f"HRC_POF_VALIDATORS entry {leader_id!r} requires a valid "
                "hex-encoded 32-byte public_key"
            )
        if not isinstance(base_url, str):
            raise ValueError(f"HRC_POF_VALIDATORS entry {leader_id!r} requires a base_url string")
        if not isinstance(transport_token, str):
            raise ValueError(
                f"HRC_POF_VALIDATORS entry {leader_id!r} requires a transport_token string"
            )
        if decoded_public_key in seen_public_keys:
            raise ValueError(
                f"HRC_POF_VALIDATORS duplicate public_key for entry {leader_id!r}"
            )
        seen_public_keys.add(decoded_public_key)
        result[leader_id] = {
            "public_key": public_key,
            "base_url": base_url,
            "transport_token": transport_token,
        }
    return result


def _is_loopback_hostname(hostname: str) -> bool:
    lowered = hostname.strip().lower()
    if lowered in {"localhost", ".localhost"} or lowered.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(lowered).is_loopback
    except ValueError:
        return False


def _validate_production_readiness(
    instance: ProofOfFederation,
    validators: Mapping[str, Mapping[str, str]],
) -> None:
    min_validators = instance.minimum_validators()
    if len(validators) < min_validators:
        raise RuntimeError(
            f"Production PoF requires at least {min_validators} configured validators"
        )
    own_id = instance.own_leader_id()
    if own_id is None:
        raise RuntimeError(
            "Production PoF requires the node signing key to match a configured validator"
        )
    global_transport_token = (
        os.getenv("HRC_POF_TRANSPORT_TOKEN", "").strip()
        or instance._settings.POF_TRANSPORT_TOKEN
    )
    for leader_id in sorted(validators):
        if leader_id == own_id:
            continue
        entry = validators[leader_id]
        base_url = entry.get("base_url", "")
        if not base_url:
            continue
        parsed = urlparse(base_url)
        hostname = parsed.hostname or ""
        if parsed.scheme not in {"http", "https"} or not hostname:
            raise RuntimeError(
                f"Production PoF validator {leader_id!r} requires an http(s) base_url"
            )
        if parsed.scheme == "http" and not _is_loopback_hostname(hostname):
            raise RuntimeError(
                f"Production PoF validator {leader_id!r} requires HTTPS or a loopback base_url"
            )
        if not global_transport_token and not entry.get("transport_token"):
            raise RuntimeError(
                f"Production PoF validator {leader_id!r} requires a transport credential "
                "(HRC_POF_TRANSPORT_TOKEN or per-validator transport_token)"
            )


def build_configured_pof(name: str, signing_key_hex: str | None = None) -> ProofOfFederation:
    """Build a ProofOfFederation with the validator set from the environment."""
    instance = ProofOfFederation(name, signing_key_hex=signing_key_hex)
    validators = validators_from_env()
    instance.configure_validators(validators)
    if instance._settings.env == "production":
        _validate_production_readiness(instance, validators)
    return instance
