"""
Private Data Collections for HieraChain Ledger.

This module implements private data collections that allow organizations to share
sensitive data within a channel while keeping it hidden from other channel participants.
This significantly enhances data privacy in enterprise collaborations.
"""

import hashlib
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from enum import Enum
from typing import NotRequired, TypedDict, cast

from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from hierachain.config.serialization import JSONValue, dumps_canonical_json, loads_json
from hierachain.config.settings import settings
from hierachain.hierarchical.endorsement import endorsement_satisfied

logger = logging.getLogger(__name__)


def _collection_key_cipher() -> AESGCM:
    try:
        raw_key = settings.PRIVATE_COLLECTION_KEY
        key = bytes.fromhex(raw_key)
        if len(raw_key) == 64 and len(key) == 32:
            return AESGCM(key)
    except ValueError as exc:
        raise RuntimeError("HRC_PRIVATE_COLLECTION_KEY must be a 32-byte hex key") from exc
    raise RuntimeError("HRC_PRIVATE_COLLECTION_KEY must be a 32-byte hex key")


def _wrap_collection_key(key: bytes, channel_id: str, name: str) -> str:
    nonce = os.urandom(12)
    context = dumps_canonical_json([channel_id, name])
    return (nonce + _collection_key_cipher().encrypt(nonce, key, context)).hex()


def _unwrap_collection_key(wrapped: str, channel_id: str, name: str) -> bytes:
    try:
        encoded = bytes.fromhex(wrapped)
        context = dumps_canonical_json([channel_id, name])
        return _collection_key_cipher().decrypt(encoded[:12], encoded[12:], context)
    except (InvalidTag, TypeError, ValueError) as exc:
        raise RuntimeError("Could not authenticate the stored private collection key") from exc


class CollectionStatus(Enum):
    """Private collection status enumeration"""
    ACTIVE = "active"
    DISABLED = "disabled"
    PURGING = "purging"


class EndorsementPolicy(Enum):
    """Endorsement policy types for private collections"""
    MAJORITY = "MAJORITY"
    UNANIMOUS = "UNANIMOUS"
    ANY = "ANY"
    SPECIFIC_COUNT = "SPECIFIC_COUNT"


class CollectionConfiguration(TypedDict):
    block_to_purge: int
    endorsement_policy: EndorsementPolicy
    min_endorsements: int
    max_peer_count: int
    require_peer_count: int
    member_only_read: bool
    member_only_write: bool


class CollectionStatistics(TypedDict):
    total_entries: int
    entries_by_org: dict[str, int]
    purged_entries: int
    failed_endorsements: int


class PrivateEntrySnapshot(TypedDict):
    key: str
    encrypted_value: str
    metadata: dict[str, object]
    timestamp: float
    block_height: int
    endorsements: list[str]
    hash_value: str


class PrivateValue(TypedDict):
    value: JSONValue
    value_hash: str
    submitted_by: str
    endorsements: list[str]
    timestamp: float


class PrivateDataRecord(TypedDict):
    key: str
    committed: PrivateValue | None
    pending: list[PrivateValue]


class PrivateCollectionSnapshot(TypedDict):
    config: dict[str, object]
    status: str
    created_at: float
    last_activity: float
    current_block_height: int
    data_store: dict[str, PrivateEntrySnapshot]
    statistics: CollectionStatistics
    organizations: list[str]
    pending: NotRequired[list[PrivateEntrySnapshot]]
    encryption_key: NotRequired[str]
    wrapped_key: NotRequired[str]


@dataclass
class PrivateDataEntry:
    """Private data entry with metadata"""
    key: str
    encrypted_value: bytes
    metadata: dict[str, object]
    timestamp: float
    block_height: int
    endorsements: list[str]
    hash_value: str

    def submitted_by(self, org_id: object) -> bool:
        return self.metadata.get("submitter_org") == org_id

    def to_dict(self) -> PrivateEntrySnapshot:
        """Convert to dictionary for storage"""
        return {
            "key": self.key,
            "encrypted_value": self.encrypted_value.hex(),
            "metadata": self.metadata,
            "timestamp": self.timestamp,
            "block_height": self.block_height,
            "endorsements": self.endorsements,
            "hash_value": self.hash_value
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> 'PrivateDataEntry':
        """Create from dictionary"""
        entry = cast(PrivateEntrySnapshot, data)
        return cls(
            key=entry["key"],
            encrypted_value=bytes.fromhex(entry["encrypted_value"]),
            metadata=entry["metadata"],
            timestamp=entry["timestamp"],
            block_height=entry["block_height"],
            endorsements=entry["endorsements"],
            hash_value=entry["hash_value"]
        )


class PrivateCollection:
    """
    Private data collection for sensitive information sharing.

    Allows organizations within a channel to share sensitive data while keeping
    it hidden from other channel participants. Supports encryption, endorsement
    policies, and automatic data purging.
    """

    def __init__(
        self, name: str, organizations: Mapping[str, object], config: Mapping[str, object]
    ) -> None:
        """
        Initialize private data collection.

        Args:
            name: Collection name
            organizations: Organizations participating in this collection
            config: Collection configuration including block-to-purge and endorsements
        """
        self._lock: threading.RLock = threading.RLock()
        self.name: str = name
        self.organizations: dict[str, object] = (
            organizations if isinstance(organizations, dict) else dict(organizations)
        )
        self.config: Mapping[str, object] = config
        self.status: CollectionStatus = CollectionStatus.ACTIVE

        # Private data store
        self.data_store: dict[str, PrivateDataEntry] = {}
        self.pending: list[PrivateDataEntry] = []

        # Collection metadata
        self.created_at: float = time.time()
        self.last_activity: float = time.time()
        self.current_block_height: int = 0

        # Configuration settings
        self.metadata: CollectionConfiguration = {
            "block_to_purge": cast(int, config.get("block_to_purge", 1000)),
            "endorsement_policy": EndorsementPolicy(
                config.get("endorsement_policy", "MAJORITY")
            ),
            "min_endorsements": cast(int, config.get("min_endorsements", 2)),
            "max_peer_count": cast(int, config.get("max_peer_count", len(organizations))),
            "require_peer_count": cast(int, config.get("require_peer_count", 1)),
            "member_only_read": cast(bool, config.get("member_only_read", True)),
            "member_only_write": cast(bool, config.get("member_only_write", True))
        }

        # Generate encryption key for this collection
        self.encryption_key: bytes = Fernet.generate_key()
        self.cipher_suite: Fernet = Fernet(self.encryption_key)
        self._persist: Callable[[], bool] | None = None
        self._persist_guard: Callable[[], AbstractContextManager[None]] = nullcontext

        # Statistics
        self.statistics: CollectionStatistics = {
            "total_entries": 0,
            "entries_by_org": {org_id: 0 for org_id in organizations},
            "purged_entries": 0,
            "failed_endorsements": 0
        }

    def bind_persistence(
        self, persist: Callable[[], bool], guard: Callable[[], AbstractContextManager[None]] = nullcontext,
    ) -> None:
        if not callable(persist):
            raise TypeError("Persistence hook must be callable")
        self._persist = persist
        self._persist_guard = guard

    def add_data(
        self,
        key: str,
        value: object,
        event_metadata: Mapping[str, object],
        submitter_org_id: str,
    ) -> bool:
        with self._persist_guard(), self._lock:
            """
            Add private data with proper endorsement verification.

            Args:
                key: Data key identifier
                value: Data value to store privately
                event_metadata: Event metadata including endorsements
                submitter_org_id: Organization submitting the data

            Returns:
                True if data was successfully added
            """
            previous: PrivateDataEntry | None = None
            previous_activity: float = self.last_activity
            previous_statistics: CollectionStatistics | None = None
            mutated: bool = False
            try:
                # Verify submitter is a collection member
                if submitter_org_id not in self.organizations:
                    return False

                # Verify endorsements
                endorsements = cast(list[str], event_metadata.get("endorsements", []))
                if not self._verify_endorsements(endorsements):
                    self.statistics["failed_endorsements"] += 1
                    return False

                # Encrypt the data
                value_bytes = dumps_canonical_json(value)
                encrypted_value = self.cipher_suite.encrypt(value_bytes)

                # Calculate hash for integrity
                hash_value = hashlib.sha256(value_bytes).hexdigest()

                # Create private data entry
                entry = PrivateDataEntry(
                    key=key,
                    encrypted_value=encrypted_value,
                    metadata={
                        **event_metadata,
                        "submitter_org": submitter_org_id,
                        "collection_name": self.name
                    },
                    timestamp=time.time(),
                    block_height=self.current_block_height,
                    endorsements=endorsements,
                    hash_value=hash_value
                )

                previous = self.data_store.get(key)
                previous_activity = self.last_activity
                previous_statistics = {
                    "total_entries": self.statistics["total_entries"],
                    "entries_by_org": dict(self.statistics["entries_by_org"]),
                    "purged_entries": self.statistics["purged_entries"],
                    "failed_endorsements": self.statistics["failed_endorsements"],
                }

                if previous is None:
                    self.statistics["total_entries"] += 1
                else:
                    old_org = previous.metadata.get("submitter_org")
                    if isinstance(old_org, str) and old_org in self.statistics["entries_by_org"]:
                        self.statistics["entries_by_org"][old_org] = max(
                            0, self.statistics["entries_by_org"][old_org] - 1
                        )
                org_counts = self.statistics["entries_by_org"]
                org_counts[submitter_org_id] = org_counts.get(submitter_org_id, 0) + 1
                self.data_store[key] = entry
                self.last_activity = time.time()
                mutated = True

                if callable(self._persist) and not self._persist():
                    raise RuntimeError("Private collection persistence failed")

                return True

            except Exception as e:
                if mutated and previous_statistics is not None:
                    if previous is None:
                        self.data_store.pop(key, None)
                    else:
                        self.data_store[key] = previous
                    self.statistics["total_entries"] = previous_statistics["total_entries"]
                    self.statistics["entries_by_org"] = previous_statistics["entries_by_org"]
                    self.statistics["purged_entries"] = previous_statistics["purged_entries"]
                    self.statistics["failed_endorsements"] = previous_statistics["failed_endorsements"]
                    self.last_activity = previous_activity
                # Log error but don't expose details
                logger.error("Failed to add private data: %s", e)
                return False

    def propose(self, key: str, value: object, org_id: str, user_id: str) -> PrivateDataRecord:
        with self._persist_guard(), self._lock:
            value_bytes = dumps_canonical_json(value)
            value_hash = hashlib.sha256(value_bytes).hexdigest()
            entry = self._pending_entry(key, value_hash) or PrivateDataEntry(
                key=key,
                encrypted_value=self.cipher_suite.encrypt(value_bytes),
                metadata={"submitter_org": org_id, "collection_name": self.name, "endorsed_by": {}},
                timestamp=time.time(),
                block_height=self.current_block_height,
                endorsements=[],
                hash_value=value_hash,
            )
            others = [
                item for item in self.pending
                if item.key != key or (item.hash_value != value_hash and not item.submitted_by(org_id))
            ]
            return self._endorse_entry(entry, others, org_id, user_id)

    def endorse(self, key: str, value_hash: str, org_id: str, user_id: str) -> PrivateDataRecord:
        with self._persist_guard(), self._lock:
            entry = self._pending_entry(key, value_hash)
            if entry is None:
                raise KeyError(key)
            return self._endorse_entry(entry, [item for item in self.pending if item is not entry], org_id, user_id)

    def read(self, key: str) -> PrivateDataRecord:
        with self._lock:
            stored = self.data_store.get(key)
            committed = stored if stored is not None and not self._should_purge_entry(stored) else None
            pending = [item for item in self.pending if item.key == key]
            if committed is None and not pending:
                raise KeyError(key)
            return {
                "key": key,
                "committed": self._reveal(committed) if committed is not None else None,
                "pending": [self._reveal(item) for item in pending],
            }

    def _pending_entry(self, key: str, value_hash: str) -> PrivateDataEntry | None:
        return next((item for item in self.pending if item.key == key and item.hash_value == value_hash), None)

    def _endorse_entry(
        self, entry: PrivateDataEntry, others: list[PrivateDataEntry], org_id: str, user_id: str,
    ) -> PrivateDataRecord:
        endorsers = {**cast(dict[str, str], entry.metadata["endorsed_by"]), org_id: user_id}
        endorsed_by = {org: user for org, user in endorsers.items() if org in self.organizations}
        endorsed = replace(
            entry, endorsements=list(endorsed_by), metadata={**entry.metadata, "endorsed_by": endorsed_by},
        )
        before = self.pending
        saved: bool
        if self._verify_endorsements(endorsed.endorsements):
            self.pending = [item for item in others if item.key != endorsed.key]
            saved = self.add_data(
                endorsed.key,
                loads_json(self.cipher_suite.decrypt(endorsed.encrypted_value)),
                {**endorsed.metadata, "endorsements": endorsed.endorsements},
                str(endorsed.metadata["submitter_org"]),
            )
        else:
            self.pending = [*others, endorsed]
            saved = self._persist is None or self._persist()
        if not saved:
            self.pending = before
            raise RuntimeError("Private data could not be persisted")
        return self.read(entry.key)

    def _reveal(self, entry: PrivateDataEntry) -> PrivateValue:
        return {
            "value": loads_json(self.cipher_suite.decrypt(entry.encrypted_value)),
            "value_hash": entry.hash_value,
            "submitted_by": str(entry.metadata.get("submitter_org")),
            "endorsements": entry.endorsements,
            "timestamp": entry.timestamp,
        }

    def get_data(self, key: str, requester_org_id: str) -> JSONValue:
        with self._lock:
            """
            Retrieve private data if requester has access.

            Args:
                key: Data key to retrieve
                requester_org_id: Organization requesting the data

            Returns:
                Decrypted data if authorized, None otherwise
            """
            # Verify requester is a collection member
            if requester_org_id not in self.organizations:
                return None

            # Check if data exists
            if key not in self.data_store:
                return None

            entry = self.data_store[key]

            # Check if data should be purged
            if self._should_purge_entry(entry):
                self._purge_entry(key)
                return None

            try:
                # Decrypt and return data
                decrypted_bytes = self.cipher_suite.decrypt(entry.encrypted_value)
                return loads_json(decrypted_bytes)

            except (InvalidToken, UnicodeDecodeError, json.JSONDecodeError):
                return None

    def get_data_hash(self, key: str, _requester_org_id: str) -> str | None:
        with self._lock:
            """
            Get hash of private data without revealing the data itself.

            Args:
                key: Data key
                _requester_org_id: Organization requesting the hash

            Returns:
                Hash value if authorized, None otherwise
            """
            # Even non-members can get hashes for verification purposes
            if key not in self.data_store:
                return None

            entry = self.data_store[key]

            # Check if data should be purged
            if self._should_purge_entry(entry):
                return None

            return entry.hash_value

    def update_block_height(self, new_height: int) -> None:
        with self._lock:
            """Update current block height for purging calculations"""
            self.current_block_height = new_height
            self._purge_expired_data()

    def add_organization(self, org_id: str, organization: object) -> bool:
        with self._lock:
            """
            Add organization to the private collection.

            Args:
                org_id: Organization ID
                organization: Organization object

            Returns:
                True if successfully added
            """
            if org_id in self.organizations:
                return False

            self.organizations[org_id] = organization
            self.statistics["entries_by_org"][org_id] = 0

            return True

    def remove_organization(self, org_id: str) -> bool:
        with self._lock:
            """
            Remove organization from the private collection.

            Args:
                org_id: Organization ID to remove

            Returns:
                True if successfully removed
            """
            if org_id not in self.organizations:
                return False

            # Remove organization
            self.organizations.pop(org_id)
            self.pending = [item for item in self.pending if not item.submitted_by(org_id)]

            # Clean up statistics
            if org_id in self.statistics["entries_by_org"]:
                del self.statistics["entries_by_org"][org_id]

            return True

    def _verify_endorsements(self, endorsements: list[str]) -> bool:
        """
        Verify that endorsements meet the collection policy.

        Args:
            endorsements: List of endorsing organization IDs

        Returns:
            True if endorsements are sufficient
        """
        if any(
            not isinstance(org_id, str) or org_id not in self.organizations
            for org_id in endorsements
        ):
            return False
        valid_endorsements = set(endorsements)

        policy = self.metadata["endorsement_policy"]
        return endorsement_satisfied(
            policy.value,
            valid_endorsements,
            len(self.organizations),
            min_count=self.metadata["min_endorsements"],
        )

    def _should_purge_entry(self, entry: PrivateDataEntry) -> bool:
        """
        Check if a data entry should be purged based on block height.

        Args:
            entry: Private data entry to check

        Returns:
            True if entry should be purged
        """
        block_to_purge = self.metadata["block_to_purge"]
        if block_to_purge <= 0:
            return False  # No purging configured
 
        blocks_since_creation = self.current_block_height - entry.block_height
        return blocks_since_creation >= block_to_purge

    def _purge_entry(self, key: str) -> bool:
        """
        Purge a specific data entry.

        Args:
            key: Key of entry to purge

        Returns:
            True if entry was purged
        """
        if key not in self.data_store:
            return False
        del self.data_store[key]
        self.statistics["purged_entries"] += 1
        return True

    def _purge_expired_data(self) -> int:
        """
        Purge all expired data entries.

        Returns:
            Number of entries purged
        """
        if self.metadata["block_to_purge"] <= 0:
            return 0

        keys_to_purge = [
            key for key, entry in self.data_store.items()
            if self._should_purge_entry(entry)
        ]
        for key in keys_to_purge:
            del self.data_store[key]
        self.pending = [item for item in self.pending if not self._should_purge_entry(item)]
        self.statistics["purged_entries"] += len(keys_to_purge)
        return len(keys_to_purge)

    def snapshot(self, *, channel_id: str | None = None) -> PrivateCollectionSnapshot:
        with self._lock:
            """Serialize collection state, wrapping the key for persistent channels."""
            state: PrivateCollectionSnapshot = {
                "config": dict(self.config),
                "status": self.status.value,
                "created_at": self.created_at,
                "last_activity": self.last_activity,
                "current_block_height": self.current_block_height,
                "data_store": {
                    key: entry.to_dict() for key, entry in self.data_store.items()
                },
                "statistics": self.statistics.copy(),
                "organizations": list(self.organizations),
                "pending": [entry.to_dict() for entry in self.pending],
            }
            if channel_id is None:
                state["encryption_key"] = self.encryption_key.decode("ascii")
            else:
                state["wrapped_key"] = _wrap_collection_key(self.encryption_key, channel_id, self.name)
            return state

    @classmethod
    def restore(
        cls, name: str, organizations: Mapping[str, object], state: Mapping[str, object],
        *, channel_id: str | None = None,
    ) -> "PrivateCollection":
        snapshot = cast(PrivateCollectionSnapshot, state)
        collection = cls(name, organizations, snapshot.get("config", {}))
        collection.status = CollectionStatus(snapshot.get("status", CollectionStatus.ACTIVE.value))
        collection.created_at = snapshot.get("created_at", collection.created_at)
        collection.last_activity = snapshot.get("last_activity", collection.last_activity)
        collection.current_block_height = snapshot.get("current_block_height", 0)
        wrapped_key = state.get("wrapped_key")
        legacy_key = state.get("encryption_key")
        if isinstance(wrapped_key, str) and channel_id is not None and "encryption_key" not in state:
            key: bytes = _unwrap_collection_key(wrapped_key, channel_id, name)
        elif isinstance(legacy_key, str) and "wrapped_key" not in state:
            key = legacy_key.encode("ascii")
        else:
            raise RuntimeError("Invalid stored private collection key")
        collection.data_store = {
            key: PrivateDataEntry.from_dict(entry)
            for key, entry in snapshot.get("data_store", {}).items()
        }
        collection.pending = [PrivateDataEntry.from_dict(entry) for entry in snapshot.get("pending", [])]
        collection.pending = [
            entry for entry in collection.pending if entry.metadata.get("submitter_org") in collection.organizations
        ]
        if channel_id is not None and wrapped_key is None:
            _collection_key_cipher()
            legacy_cipher = Fernet(key)
            for entry in (*collection.data_store.values(), *collection.pending):
                entry.encrypted_value = collection.cipher_suite.encrypt(legacy_cipher.decrypt(entry.encrypted_value))
        else:
            collection.encryption_key = key
            collection.cipher_suite = Fernet(key)
        statistics = snapshot.get("statistics")
        if isinstance(statistics, dict):
            collection.statistics = statistics
        return collection

    def __str__(self) -> str:
        """String representation of private collection"""
        return (
            f"PrivateCollection(name={self.name}, "
            f"members={len(self.organizations)}, "
            f"entries={len(self.data_store)})"
        )

    def __repr__(self) -> str:
        """Detailed string representation"""
        return (
            f"PrivateCollection(name='{self.name}', "
            f"members={len(self.organizations)}, "
            f"entries={len(self.data_store)}, "
            f"status='{self.status.value}')"
        )
