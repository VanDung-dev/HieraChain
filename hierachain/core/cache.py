"""
Core caching primitives for HieraChain Ledger.

Provides AdvancedCache with multiple eviction policies (LRU, LFU, FIFO, TTL).
"""

import logging
import threading
import time
from _thread import RLock
from collections import OrderedDict
from collections.abc import Iterator, MutableMapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Generic, TypedDict, TypeVar, cast, overload

_Value = TypeVar("_Value")
_Default = TypeVar("_Default")


class EvictionPolicy(Enum):
    LRU = "lru"
    LFU = "lfu"
    FIFO = "fifo"
    TTL = "ttl"


@dataclass
class CacheEntry(Generic[_Value]):
    key: str
    value: _Value
    access_time: float = field(default_factory=time.time)
    creation_time: float = field(default_factory=time.time)
    access_count: int = 0
    ttl: float | None = None

    def update(self, value: _Value, ttl: float | None) -> None:
        now = time.time()
        self.value = value
        self.access_time = now
        self.creation_time = now
        self.ttl = ttl

    @property
    def is_expired(self) -> bool:
        if self.ttl is None:
            return False
        return time.time() >= self.creation_time + self.ttl


class CacheStats(TypedDict):
    size: int
    max_size: int
    hits: int
    misses: int
    hit_rate: float
    evictions: int
    eviction_policy: str


class AdvancedCache(MutableMapping[str, _Value]):
    def __init__(self, max_size: int = 10000, eviction_policy: str = "lru") -> None:
        super().__init__()
        self.max_size: int = max_size
        self.eviction_policy: EvictionPolicy = EvictionPolicy(eviction_policy)
        self.cache: dict[str, CacheEntry[_Value]] = {}
        self.access_order: OrderedDict[str, None] = OrderedDict()
        self.lock: RLock = threading.RLock()
        self.logger: logging.Logger = logging.getLogger(__name__)
        self.hits: int = 0
        self.misses: int = 0
        self.evictions: int = 0

    @overload
    def get(self, key: object, default: None = None) -> _Value | None:
        ...

    @overload
    def get(self, key: object, default: _Default) -> _Value | _Default:
        ...

    def get(self, key: object, default: _Default | None = None) -> _Value | _Default | None:
        key = str(key)
        with self.lock:
            if key not in self.cache:
                self.misses += 1
                return default
            entry = self.cache[key]
            if entry.is_expired:
                self._remove_key(key)
                self.misses += 1
                return default
            self._update_access(key)
            self.hits += 1
            return entry.value

    def set(self, key: str, value: _Value, ttl: float | None = None) -> None:
        key = str(key)
        with self.lock:
            if key not in self.cache and len(self.cache) >= self.max_size:
                self.cleanup_ttl()
                if len(self.cache) >= self.max_size:
                    self._evict()
            if key in self.cache:
                entry: CacheEntry[_Value] = self.cache[key]
                entry.update(value, ttl)
                self._update_access(key)
            else:
                entry = CacheEntry(key=key, value=value, ttl=ttl)
                self.cache[key] = entry
                self._update_access(key)

    def delete(self, key: str) -> bool:
        key = str(key)
        with self.lock:
            if key in self.cache:
                self._remove_key(key)
                return True
            return False

    def clear(self) -> None:
        with self.lock:
            self.cache.clear()
            self.access_order.clear()
            self.hits = 0
            self.misses = 0
            self.evictions = 0

    def _update_access(self, key: str) -> None:
        entry = self.cache[key]
        entry.access_time = time.time()
        entry.access_count += 1
        if key in self.access_order:
            self.access_order.move_to_end(key)
        else:
            self.access_order[key] = None

    def _evict(self) -> None:
        if not self.cache:
            return
        evict_key = {
            EvictionPolicy.LRU: self._evict_lru,
            EvictionPolicy.LFU: self._evict_lfu,
            EvictionPolicy.FIFO: self._evict_fifo,
            EvictionPolicy.TTL: self._evict_ttl,
        }.get(self.eviction_policy, self._evict_lru)()
        if evict_key is not None:
            self._remove_key(evict_key)
            self.evictions += 1

    def _evict_lru(self) -> str | None:
        if not self.access_order:
            return None
        return next(iter(self.access_order))

    def _evict_lfu(self) -> str | None:
        if not self.cache:
            return None
        return min(
            self.cache.keys(),
            key=lambda k: (self.cache[k].access_count, self.cache[k].access_time),
        )

    def _evict_fifo(self) -> str | None:
        if not self.cache:
            return None
        return min(self.cache.keys(), key=lambda k: self.cache[k].creation_time)

    def _evict_ttl(self) -> str | None:
        for k in self.access_order:
            entry = self.cache.get(k)
            if entry and entry.is_expired:
                return k
        if not self.access_order:
            return None
        return next(iter(self.access_order))

    def _remove_key(self, key: str) -> None:
        if key in self.cache:
            del self.cache[key]
        self.access_order.pop(key, None)

    def cleanup_ttl(self) -> None:
        with self.lock:
            for k in [key for key, entry in self.cache.items() if entry.is_expired]:
                self._remove_key(k)

    def get_stats(self) -> CacheStats:
        with self.lock:
            self.cleanup_ttl()
            total_requests = self.hits + self.misses
            hit_rate = (self.hits / total_requests * 100) if total_requests > 0 else 0
            return {
                "size": len(self.cache),
                "max_size": self.max_size,
                "hits": self.hits,
                "misses": self.misses,
                "hit_rate": round(hit_rate, 2),
                "evictions": self.evictions,
                "eviction_policy": self.eviction_policy.value,
            }

    def get_keys(self) -> list[str]:
        with self.lock:
            self.cleanup_ttl()
            return list(self.cache.keys())

    def contains(self, key: str) -> bool:
        key = str(key)
        with self.lock:
            return key in self.cache and not self.cache[key].is_expired

    def __contains__(self, key: object) -> bool:
        return self.contains(str(key))

    def __getitem__(self, key: object) -> _Value:
        with self.lock:
            missing = object()
            val = self.get(str(key), missing)
            if val is missing:
                raise KeyError(key)
            return cast(_Value, val)

    def __setitem__(self, key: object, value: _Value) -> None:
        self.set(str(key), value)

    def __delitem__(self, key: object) -> None:
        with self.lock:
            if not self.delete(str(key)):
                raise KeyError(key)

    def __len__(self) -> int:
        with self.lock:
            self.cleanup_ttl()
            return len(self.cache)

    def __iter__(self) -> Iterator[str]:
        return iter(self.get_keys())
