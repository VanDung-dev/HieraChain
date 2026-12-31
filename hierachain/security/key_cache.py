"""
Cache policy for API key records and resolved permission decisions.
"""

import time
from collections.abc import Callable
from typing import cast

from hierachain.core.cache import AdvancedCache
from hierachain.core.cryptographic import _key_digest


class KeyCacheManager:
    """
    Manages caching of API keys and their permissions.
    Delegates cache lookups, checking expiration, and updates.
    """
    def __init__(
        self,
        key_cache: Callable[[], AdvancedCache[dict[str, object]]],
        permission_cache: Callable[[], AdvancedCache[bool]],
        cache_ttl: Callable[[], int],
        enabled: bool = True,
    ) -> None:
        self._enabled: bool = enabled
        self._key_cache = key_cache
        self._permission_cache = permission_cache
        self._cache_ttl = cache_ttl

    @property
    def key_cache(self) -> AdvancedCache[dict[str, object]]:
        return self._key_cache()

    @property
    def permission_cache(self) -> AdvancedCache[bool]:
        return self._permission_cache()

    @property
    def cache_ttl(self) -> int:
        return self._cache_ttl()

    def get_key(self, api_key: str) -> dict[str, object] | None:
        """
        Get key data from cache if valid.

        Args:
            api_key: The API key

        Returns:
            dict | None: Cached key data or None if not found/expired
        """
        cached = self.key_cache.get(_key_digest(api_key)) if self._enabled else None
        if not cached:
            return None
        # Handle dict wrapper supporting manual expiration for tests
        if isinstance(cached, dict) and 'data' in cached:
            if self._is_expired(cached):
                return None
            return cast(dict[str, object] | None, cached.get('data'))
        return cached

    @staticmethod
    def _is_expired(cached: dict[str, object]) -> bool:
        """Check if cached entry is expired."""
        cached_at = cached.get('cached_at')
        ttl = cached.get('ttl')
        if isinstance(cached_at, (int, float)) and isinstance(ttl, (int, float)):
            return time.time() - cached_at >= ttl
        return False

    def set_key(self, api_key: str, key_data: dict[str, object], ttl: int | None = None) -> None:
        """
        Cache API key data.

        Args:
            api_key: The API key to cache
            key_data: Key details
            ttl: TTL in seconds (optional)
        """
        if not self._enabled:
            return
        ttl = ttl or self.cache_ttl
        self.key_cache.set(_key_digest(api_key), {
            'data': key_data,
            'cached_at': time.time(),
            'ttl': ttl
        }, ttl=ttl)

    def delete_key(self, api_key: str) -> None:
        """
        Remove API key from cache.

        Args:
            api_key: The API key to evict
        """
        if hasattr(self.key_cache, 'delete'):
            if self.key_cache.contains(_key_digest(api_key)):
                self.key_cache.delete(_key_digest(api_key))
        elif _key_digest(api_key) in self.key_cache:
            del self.key_cache[_key_digest(api_key)]

    def get_permission(self, api_key: str, resource: str) -> bool | None:
        """
        Get cached permission for resource.

        Args:
            api_key: The API key
            resource: The resource to check

        Returns:
            bool | None: The permission result or None
        """
        cache_key = f"{_key_digest(api_key)}:{resource}"
        return self.permission_cache.get(cache_key) if self._enabled else None

    def set_permission(self, api_key: str, resource: str, result: bool) -> None:
        """
        Cache permission check result.

        Args:
            api_key: The API key
            resource: The resource checked
            result: The boolean permission result
        """
        if not self._enabled:
            return
        cache_key = f"{_key_digest(api_key)}:{resource}"
        self.permission_cache.set(cache_key, result, ttl=self.cache_ttl)

    def clear_permissions(self, api_key: str) -> None:
        """
        Clear all cached permissions for an API key.

        Args:
            api_key: The API key to clear permissions for
        """
        digest_prefix = f"{_key_digest(api_key)}:"
        keys_to_remove = [
            k for k in self.permission_cache.get_keys() if k.startswith(digest_prefix)
        ]
        for key in keys_to_remove:
            self.permission_cache.delete(key)
