"""
Revocation checks over an in-memory set plus an optional durable store.
"""

from collections.abc import MutableSet
from typing import Protocol


class RevocationStore(Protocol):
    def is_revoked(self, api_key: str) -> bool:
        ...

    def revoke(self, api_key: str) -> None:
        ...


class RevocationPolicy:
    def __init__(self, revoked_keys: MutableSet[str], store: RevocationStore | None = None) -> None:
        self.revoked_keys: MutableSet[str] = revoked_keys
        self.store: RevocationStore | None = store

    def is_revoked(self, api_key: str) -> bool:
        return api_key in self.revoked_keys or (
            self.store is not None and self.store.is_revoked(api_key)
        )

    def revoke(self, api_key: str) -> None:
        if self.store is not None:
            self.store.revoke(api_key)
        self.revoked_keys.add(api_key)
