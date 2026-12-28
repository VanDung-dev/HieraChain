"""
Redis Storage Adapter for HieraChain Ledger.

Provides Redis persistence for blockchain data with the same public interface
as SQLBase adapters. Supports store/load chains, blocks, events, and proofs.
"""

import hashlib
import json
import logging
import time
import uuid
from collections.abc import Mapping, Sequence
from typing import cast

import redis as redis_mod

from hierachain.adapters.database.contract import ChainStatistics, ChannelLedgerSuffix
from hierachain.adapters.database.redis_types import (
    RedisClientProvider,
    RedisEventCommands,
    RedisProofCommands,
    RedisTextClient,
)
from hierachain.config.serialization import JSONObject, dumps_json, loads_json, require_json_object, require_json_string
from hierachain.config.settings import settings
from hierachain.core.blockchain import Blockchain

logger = logging.getLogger(__name__)

_KEY_PREFIX = "hierachain"


class RedisStorageError(RuntimeError):
    """Redis query failed or persisted data could not be decoded safely."""


def _k(*parts: str) -> str:
    """Build a colon-delimited Redis key."""
    return f"{_KEY_PREFIX}:{':'.join(parts)}"


def _now() -> float:
    return time.time()


def _escape_redis_glob(value: str) -> str:
    out: list[str] = []
    for char in value:
        if char in ("\\", "*", "?", "["):
            out.append("\\")
        out.append(char)
    return "".join(out)


class RedisChainManager:
    """Manages blockchain structure and blocks operations."""

    def __init__(self, client_provider: RedisClientProvider[RedisTextClient]) -> None:
        self._provider: RedisClientProvider[RedisTextClient] = client_provider

    @property
    def client(self) -> RedisTextClient:
        return self._provider.client

    def store_chain(self, chain: Blockchain) -> bool:
        try:
            chain_kind = getattr(chain, "chain_kind", None)
            chain_type = chain_kind if chain_kind in {"main", "sub", "domain"} else "sub"
            domain_type = getattr(chain, "domain_type", None)
            data = {
                "name": chain.name,
                "chain_type": chain_type,
                "created_at": _now(),
                "updated_at": _now(),
            }
            if domain_type is not None:
                data["domain_type"] = domain_type
            self.client.hset(_k("chain", chain.name), mapping=data)
            return True
        except redis_mod.RedisError as e:
            logger.error("Redis store_chain failed: %s", e)
            return False

    def list_chains(self) -> list[dict[str, object]]:
        """List persisted sub-chain metadata, propagating Redis failures."""
        chains: list[dict[str, object]] = []
        for key in self.client.scan_iter(match=_k("chain", "*")):
            suffix = key.removeprefix(_k("chain", ""))
            if ":" in suffix:
                continue
            data = self.client.hgetall(key)
            if data and data.get("chain_type") in {"sub", "domain"}:
                chains.append({
                    "name": data.get("name", suffix),
                    "chain_type": data["chain_type"],
                    "domain_type": data.get("domain_type"),
                })
        return sorted(chains, key=lambda chain: require_json_string(chain["name"]))

    def load_chain(self, chain_name: str) -> Mapping[str, object] | None:
        try:
            data = self.client.hgetall(_k("chain", chain_name))
            if not data:
                return None
            blocks = self.load_blocks(chain_name)
            return {
                "name": data.get("name", chain_name),
                "chain_type": data.get("chain_type"),
                "domain_type": data.get("domain_type"),
                "chain": blocks,
                "pending_events": [],
            }
        except Exception as e:
            logger.error("Redis load_chain failed: %s", e)
            return None

    def load_blocks(self, chain_name: str) -> list[JSONObject]:
        block_hashes = self.client.lrange(_k("chain", chain_name, "blocks"), 0, -1)
        blocks = []
        for bh in block_hashes:
            raw = self.client.get(_k("block", bh))
            if raw:
                block_dict = require_json_object(loads_json(raw))
                events = self._load_block_events(bh)
                block_dict["events"] = list(events)
                blocks.append(block_dict)
        return blocks

    def _load_block_events(self, block_hash: str) -> list[JSONObject]:
        raw = self.client.get(_k("block", block_hash, "events"))
        if raw:
            decoded = loads_json(raw)
            if not isinstance(decoded, list):
                raise TypeError("Stored Redis block events must be a JSON array")
            return [require_json_object(event) for event in decoded]
        return []


class RedisEventManager:
    """Manages events querying and filtering."""

    def __init__(self, client_provider: RedisClientProvider[RedisEventCommands]) -> None:
        self._provider: RedisClientProvider[RedisEventCommands] = client_provider

    @property
    def client(self) -> RedisEventCommands:
        return self._provider.client

    @staticmethod
    def _event_timestamp(event: JSONObject) -> int | float:
        timestamp = event.get("timestamp", 0)
        if not isinstance(timestamp, (int, float)):
            raise RedisStorageError("Stored Redis event timestamp must be numeric")
        return timestamp

    @staticmethod
    def _parse_and_filter_event(raw: str | bytes | bytearray, chain_name: str | None) -> JSONObject | None:
        try:
            ev = loads_json(raw)
        except (json.JSONDecodeError, TypeError) as exc:
            raise RedisStorageError("Invalid stored Redis event JSON") from exc
        if not isinstance(ev, dict):
            raise RedisStorageError("Stored Redis event must be a JSON object")
        if chain_name and ev.get("chain_name") != chain_name:
            return None
        return ev

    def get_events_by_pattern(self, pattern: str, chain_name: str | None = None) -> list[JSONObject]:
        try:
            keys = list(self.client.scan_iter(match=pattern))
            if not keys:
                return []

            raw_events = self.client.mget(keys)
            results = []
            for raw in raw_events:
                if raw is None:
                    raise RedisStorageError("Redis event index references a missing record")
                ev = self._parse_and_filter_event(raw, chain_name)
                if ev is not None:
                    results.append(ev)
            results.sort(key=self._event_timestamp)
            return results
        except RedisStorageError:
            raise
        except Exception as exc:
            raise RedisStorageError("Redis event query failed") from exc

    def get_entity_events(
        self, entity_id: str, chain_name: str | None = None,
    ) -> list[JSONObject]:
        pattern = _k("event", "entity", _escape_redis_glob(entity_id)) + ":*"
        return self.get_events_by_pattern(pattern, chain_name)

    def get_events_by_type(
        self, event_type: str, chain_name: str | None = None,
    ) -> list[JSONObject]:
        pattern = _k("event", "type", _escape_redis_glob(event_type)) + ":*"
        return self.get_events_by_pattern(pattern, chain_name)


class RedisProofManager:
    """Manages saving and reading proof history."""

    def __init__(self, client_provider: RedisClientProvider[RedisProofCommands]) -> None:
        self._provider: RedisClientProvider[RedisProofCommands] = client_provider

    @property
    def client(self) -> RedisProofCommands:
        return self._provider.client

    def store_proof(
        self,
        main_chain_name: str,
        sub_chain_name: str,
        proof_hash: str,
        block_index: int,
        metadata: Mapping[str, object],
    ) -> bool:
        try:
            data = {
                "main_chain_name": main_chain_name,
                "sub_chain_name": sub_chain_name,
                "proof_hash": proof_hash,
                "block_index": block_index,
                "metadata": dumps_json(metadata),
                "submitted_at": _now(),
                "created_at": _now(),
            }
            history_key = _k("proofs", sub_chain_name)
            # One Redis list operation records the immutable submission itself.
            # A unique ID keeps repeat submissions at one block index distinct.
            entry = {"submission_id": uuid.uuid4().hex, **data}
            self.client.lpush(history_key, dumps_json(entry))
            return True
        except Exception as e:
            logger.error("Redis store_proof failed: %s", e)
            return False

    def get_proof_history(self, sub_chain_name: str) -> list[dict[str, object]]:
        try:
            proof_keys = self.client.lrange(_k("proofs", sub_chain_name), 0, -1)
            proofs: list[dict[str, object]] = []
            for pk in proof_keys:
                if isinstance(pk, bytes):
                    pk_text: str = pk.decode("utf-8")
                else:
                    pk_text = pk
                data: Mapping[str, object]
                if isinstance(pk_text, str) and pk_text.startswith("{"):
                    data = require_json_object(loads_json(pk_text))
                else:
                    # Read proof references written by older adapter versions.
                    data = self.client.hgetall(pk)
                if data:
                    block_index = data.get("block_index", 0)
                    submitted_at = data.get("submitted_at", 0)
                    metadata = data.get("metadata", "{}")
                    if not isinstance(block_index, (str, bytes, bytearray, int, float)) or not isinstance(
                        submitted_at, (str, bytes, bytearray, int, float)
                    ):
                        raise TypeError("Stored Redis proof index and timestamp must be numeric")
                    if not isinstance(metadata, (str, bytes, bytearray)):
                        raise TypeError("Stored Redis proof metadata must be encoded JSON")
                    proofs.append({
                        "main_chain_name": data.get("main_chain_name"),
                        "sub_chain_name": data.get("sub_chain_name"),
                        "proof_hash": data.get("proof_hash"),
                        "block_index": int(block_index),
                        "metadata": loads_json(metadata),
                        "submitted_at": float(submitted_at),
                    })
            return proofs
        except Exception as e:
            logger.error("Redis get_proof_history failed: %s", e)
            return []


class RedisStatsManager:
    """Manages statistics aggregation and old data cleanup."""

    def __init__(self, client_provider: RedisClientProvider[RedisTextClient]) -> None:
        self._provider: RedisClientProvider[RedisTextClient] = client_provider

    @property
    def client(self) -> RedisTextClient:
        return self._provider.client

    @staticmethod
    def _parse_and_accumulate_events(
        raw: str | bytes | bytearray, unique_entities: set[str], event_types: dict[str, int]
    ) -> int:
        """Parses block event data and updates stats. Returns event count."""
        try:
            events = loads_json(raw)
            if not isinstance(events, list):
                return 0
            for entry in events:
                ev = require_json_object(entry)
                eid = ev.get("entity_id")
                if eid:
                    unique_entities.add(require_json_string(eid))
                etype = require_json_string(ev.get("event", "unknown"))
                event_types[etype] = event_types.get(etype, 0) + 1
            return len(events)
        except (json.JSONDecodeError, TypeError, AttributeError):
            return 0

    @classmethod
    def _aggregate_events_stats(
        cls, raw_blocks_events: Sequence[str | bytes | bytearray | None]
    ) -> tuple[int, int, dict[str, int]]:
        total_events: int = 0
        unique_entities: set[str] = set()
        event_types: dict[str, int] = {}

        for raw in raw_blocks_events:
            if raw:
                total_events += cls._parse_and_accumulate_events(raw, unique_entities, event_types)

        return total_events, len(unique_entities), event_types

    def get_chain_statistics(self, chain_name: str) -> ChainStatistics:
        try:
            chain_data = self.client.hgetall(_k("chain", chain_name))
            if not chain_data:
                return {}
            
            block_hashes_list = self.client.lrange(_k("chain", chain_name, "blocks"), 0, -1)
            block_keys = [_k("block", bh, "events") for bh in block_hashes_list]
            raw_blocks_events = self.client.mget(block_keys) if block_keys else []
            
            total_events, unique_entity_count, event_types = self._aggregate_events_stats(raw_blocks_events)
            
            return {
                "chain_name": chain_name,
                "chain_type": chain_data.get("chain_type"),
                "domain_type": chain_data.get("domain_type"),
                "total_blocks": len(block_hashes_list),
                "total_events": total_events,
                "unique_entities": unique_entity_count,
                "event_types": event_types,
                "created_at": chain_data.get("created_at"),
                "updated_at": chain_data.get("updated_at"),
            }
        except Exception as e:
            logger.error("Redis get_chain_statistics failed: %s", e)
            return {}

    def _get_key_timestamp(self, key: str, is_hash: bool, ts_field: str) -> float | None:
        try:
            if is_hash:
                ts = self.client.hget(key, ts_field)
                return float(ts) if ts else None
            raw = self.client.get(key)
            record = loads_json(raw) if raw else None
        except (ValueError, TypeError, redis_mod.RedisError):
            return None
        if not raw:
            return None
        value = require_json_object(record).get(ts_field)
        if value is not None and not isinstance(value, (int, float)):
            raise TypeError("Stored Redis timestamp must be numeric")
        return value

    def _cleanup_keys(
        self, pattern: str, cutoff: float, is_hash: bool = False, ts_field: str = "timestamp"
    ) -> int:
        keys_to_delete = []
        for key in self.client.scan_iter(match=pattern):
            val = self._get_key_timestamp(key, is_hash, ts_field)
            if val is not None and val < cutoff:
                keys_to_delete.append(key)

        if keys_to_delete:
            self.client.delete(*keys_to_delete)
        return len(keys_to_delete)

    def _cleanup_new_proof_history(self, cutoff: float) -> int:
        """Remove expired inline proof entries while retaining recent history."""
        deleted: int = 0
        for history_key in self.client.scan_iter(match=_k("proofs", "*")):
            for raw in self.client.lrange(history_key, 0, -1):
                raw_text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
                if not isinstance(raw_text, str) or not raw_text.startswith("{"):
                    continue  # Legacy entries reference separate proof hashes.
                record = loads_json(raw)
                if not isinstance(record, dict) or "submission_id" not in record:
                    continue
                timestamp = record["submitted_at"]
                if not isinstance(timestamp, (str, int, float)):
                    raise TypeError("Stored Redis proof timestamp must be numeric")
                submitted_at = float(timestamp)
                if submitted_at < cutoff:
                    deleted += self.client.lrem(history_key, 0, raw)
        return deleted

    def cleanup_old_data(self, days_to_keep: int = 30) -> bool:
        try:
            cutoff = _now() - (days_to_keep * 86400)
            deleted: int = 0
            deleted += self._cleanup_keys(_k("event", "*"), cutoff)
            deleted += self._cleanup_new_proof_history(cutoff)
            deleted += self._cleanup_keys(_k("proof", "*"), cutoff, is_hash=True, ts_field="submitted_at")
            deleted += self._cleanup_keys(_k("block", "*"), cutoff)

            logger.info("Redis cleanup completed", extra={"deleted": deleted})
            return True
        except Exception as e:
            logger.error("Redis cleanup failed: %s", e)
            return False


class RedisStorageAdapter:
    """
    Redis-based storage for blockchain data.

    Same public interface as SQLiteAdapter but uses Redis key-value store.
    Designed as a drop-in replacement via DEFAULT_STORAGE_BACKEND setting.
    """

    def __init__(
        self,
        host: str | None = None,
        port: int | None = None,
        db: int | None = None,
    ) -> None:
        self._host: str = host or settings.REDIS_HOST
        self._port: int = port or settings.REDIS_PORT
        self._db: int = db or settings.REDIS_DB
        self._client: redis_mod.Redis | None = None

        # Initialize the helper managers
        self._chain_mgr: RedisChainManager = RedisChainManager(self)
        self._event_mgr: RedisEventManager = RedisEventManager(self)
        self._proof_mgr: RedisProofManager = RedisProofManager(self)
        self._stats_mgr: RedisStatsManager = RedisStatsManager(self)

    @property
    def client(self) -> RedisTextClient:
        if self._client is None:
            self._client = redis_mod.Redis(
                host=self._host,
                port=self._port,
                db=self._db,
                decode_responses=True,
            )
        return cast(RedisTextClient, self._client)

    # --- Chain operations delegated ---

    def store_chain(self, chain: Blockchain) -> bool:
        return self._chain_mgr.store_chain(chain)

    def list_chains(self) -> list[dict[str, object]]:
        return self._chain_mgr.list_chains()

    def load_chain(self, chain_name: str) -> Mapping[str, object] | None:
        return self._chain_mgr.load_chain(chain_name)

    def save_hierarchy_registry(
        self, state: Mapping[str, object], *, expected_revision: str | None = None,
        channel_ledgers: Mapping[str, object] | None = None,
    ) -> bool:
        """Use WATCH/MULTI to reject stale registry writes across workers."""
        if not isinstance(state.get("_revision"), str) or state["_revision"] == expected_revision:
            raise ValueError("Registry writes require a new revision")
        key = _k("hierarchy_registry")
        seeds = {
            self._channel_ledger_key(channel_id): dumps_json({"kind": "snapshot", "data": snapshot})
            for channel_id, snapshot in (channel_ledgers or {}).items()
        }
        try:
            with self.client.pipeline() as pipe:
                pipe.watch(key, *seeds)
                raw = pipe.get(key)
                current = loads_json(raw) if raw is not None else None
                if current is not None and not isinstance(current, dict):
                    raise ValueError("Invalid hierarchy registry snapshot")
                revision = current.get("_revision") if current is not None else None
                if revision != expected_revision:
                    return False
                if any(pipe.exists(ledger_key) for ledger_key in seeds):
                    raise RuntimeError("Channel ledger already exists")
                pipe.multi()
                pipe.set(key, dumps_json(state).encode("utf-8"))
                for ledger_key, seed in seeds.items():
                    pipe.rpush(ledger_key, seed)
                return bool(pipe.execute()[0])
        except redis_mod.WatchError:
            return False

    @staticmethod
    def _channel_ledger_key(channel_id: str) -> str:
        return _k("channel_ledger", hashlib.sha256(channel_id.encode("utf-8")).hexdigest())

    def append_channel_record(
        self, channel_id: str, record: Mapping[str, object], *,
        expected_sequence: int, expected_registry_revision: str | None,
    ) -> bool:
        """Append atomically while both access metadata and ledger head are current."""
        registry_key = _k("hierarchy_registry")
        ledger_key = self._channel_ledger_key(channel_id)
        encoded = dumps_json(record)
        try:
            with self.client.pipeline() as pipe:
                pipe.watch(registry_key, ledger_key)
                raw = pipe.get(registry_key)
                state = loads_json(raw) if raw is not None else None
                channels = state.get("channels") if isinstance(state, dict) else None
                if (
                    expected_registry_revision is None or not isinstance(state, dict)
                    or state.get("_revision") != expected_registry_revision
                    or state.get("_channel_ledger_version") != 1
                    or not isinstance(channels, dict) or channel_id not in channels
                    or expected_sequence < 1 or pipe.llen(ledger_key) != expected_sequence
                ):
                    return False
                pipe.multi()
                pipe.rpush(ledger_key, encoded)
                return pipe.execute()[0] == expected_sequence + 1
        except redis_mod.WatchError:
            return False

    def load_channel_records(self, channel_id: str, *, after_sequence: int = 0) -> ChannelLedgerSuffix:
        """Read the append-only suffix without decoding earlier history."""
        ledger_key = self._channel_ledger_key(channel_id)
        revision = self.client.llen(ledger_key)
        if revision < max(1, after_sequence):
            raise RuntimeError("Persisted channel ledger is missing or truncated")
        raw = self.client.lrange(ledger_key, after_sequence, revision - 1) if revision > after_sequence else []
        if len(raw) != revision - after_sequence:
            raise RuntimeError("Persisted channel ledger has missing records")
        return {"revision": revision, "records": [loads_json(record) for record in raw]}

    def load_hierarchy_registry(self) -> JSONObject | None:
        """Load access state from the configured Redis database."""
        raw = self.client.get(_k("hierarchy_registry"))
        if raw is None:
            return None
        state = loads_json(raw)
        if not isinstance(state, dict):
            raise ValueError("Invalid hierarchy registry snapshot")
        return state

    @staticmethod
    def _consensus_state_key(chain_name: str) -> str:
        if not isinstance(chain_name, str) or not chain_name:
            raise ValueError("Consensus state requires a non-empty chain name")
        return _k("consensus_state", chain_name)

    def save_consensus_state(self, chain_name: str, state: Mapping[str, object]) -> bool:
        if not isinstance(state, Mapping):
            raise ValueError("Consensus state must be a mapping")
        try:
            self.client.set(
                self._consensus_state_key(chain_name), dumps_json(dict(state))
            )
            return True
        except redis_mod.RedisError as exc:
            logger.error("Redis save_consensus_state failed: %s", exc)
            return False

    def load_consensus_state(self, chain_name: str) -> JSONObject | None:
        raw = self.client.get(self._consensus_state_key(chain_name))
        if raw is None:
            return None
        state = loads_json(raw)
        if not isinstance(state, dict):
            raise ValueError("Invalid consensus state snapshot")
        return state

    def get_entity_events(
        self, entity_id: str, chain_name: str | None = None,
    ) -> list[JSONObject]:
        return self._event_mgr.get_entity_events(entity_id, chain_name)

    def get_events_by_type(
        self, event_type: str, chain_name: str | None = None,
    ) -> list[JSONObject]:
        return self._event_mgr.get_events_by_type(event_type, chain_name)

    # --- Proof operations delegated ---

    def store_proof(
        self,
        main_chain_name: str,
        sub_chain_name: str,
        proof_hash: str,
        block_index: int,
        metadata: Mapping[str, object],
    ) -> bool:
        return self._proof_mgr.store_proof(
            main_chain_name, sub_chain_name, proof_hash, block_index, metadata
        )

    def get_proof_history(self, sub_chain_name: str) -> list[dict[str, object]]:
        return self._proof_mgr.get_proof_history(sub_chain_name)

    # --- Statistics & Cleanup delegated ---

    def get_chain_statistics(self, chain_name: str) -> ChainStatistics:
        return self._stats_mgr.get_chain_statistics(chain_name)

    def cleanup_old_data(self, days_to_keep: int = 30) -> bool:
        return self._stats_mgr.cleanup_old_data(days_to_keep)

    def close(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except redis_mod.RedisError:
                pass
            self._client = None

    def __str__(self) -> str:
        return f"RedisStorageAdapter(host={self._host}, port={self._port}, db={self._db})"

    def __repr__(self) -> str:
        return str(self)
