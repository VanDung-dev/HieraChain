from __future__ import annotations

from collections.abc import Iterable, Mapping
from contextlib import AbstractContextManager
from typing import Protocol, TypeVar


class RedisPipeline(Protocol):
    def watch(self, *keys: str) -> object:
        ...

    def get(self, key: str, /) -> str | None:
        ...

    def exists(self, key: str, /) -> int:
        ...

    def llen(self, key: str, /) -> int:
        ...

    def lindex(self, key: str, index: int, /) -> str | None:
        ...

    def ttl(self, key: str, /) -> int:
        ...

    def multi(self) -> None:
        ...

    def set(self, key: str, value: str | bytes, /) -> object:
        ...

    def rpush(self, key: str, *values: str) -> object:
        ...

    def execute(self) -> list[object]:
        ...


class RedisEventCommands(Protocol):
    def scan_iter(self, *, match: str) -> Iterable[str]:
        ...

    def mget(self, keys: list[str], /) -> list[str | None]:
        ...


class RedisProofCommands(Protocol):
    def lpush(self, key: str, value: str, /) -> int:
        ...

    def lrange(self, key: str, start: int, stop: int, /) -> list[str]:
        ...

    def hgetall(self, key: str, /) -> dict[str, str]:
        ...


class RedisTextClient(RedisEventCommands, RedisProofCommands, Protocol):
    def scan_iter(self, *, match: str) -> Iterable[str]:
        ...

    def hset(self, key: str, /, *, mapping: Mapping[str, str | float]) -> int:
        ...

    def get(self, key: str, /) -> str | None:
        ...

    def hget(self, key: str, field: str, /) -> str | None:
        ...

    def delete(self, *keys: str) -> int:
        ...

    def lrem(self, key: str, count: int, value: str, /) -> int:
        ...

    def llen(self, key: str, /) -> int:
        ...

    def lindex(self, key: str, index: int, /) -> str | None:
        ...

    def lset(self, key: str, index: int, value: str, /) -> object:
        ...

    def expire(self, key: str, time: int, /) -> bool:
        ...

    def type(self, key: str, /) -> str:
        ...

    def config_get(self, *options: str) -> dict[str, str]:
        ...

    def config_set(self, option: str, value: str, /) -> object:
        ...

    def info(self, section: str, /) -> Mapping[str, object]:
        ...

    def pipeline(self) -> AbstractContextManager[RedisPipeline]:
        ...


_Client_co = TypeVar("_Client_co", covariant=True)


class RedisClientProvider(Protocol[_Client_co]):
    @property
    def client(self) -> _Client_co:
        ...
