"""
Unit tests for KeyManager module

This module contains unit tests for the KeyManager class functionality,
including key validation, revocation checks, permissions, and key creation.
"""

import sys
from collections.abc import MutableMapping
from pathlib import Path
from unittest.mock import Mock

import pytest

from hierachain.adapters.database.auth_state import SQLiteRevocationStore, _key_digest
from hierachain.security import KeyManager, initialize_default_keys
from hierachain.security.key_manager import HashedKeyStorage

_FIXED_TIMESTAMP = 1_700_000_000.0


def test_key_manager_initialization() -> None:
    """Test KeyManager initialization"""

    def init_key_manager() -> KeyManager:
        return KeyManager()

    km = init_key_manager()

    assert km is not None
    assert isinstance(km.storage, (HashedKeyStorage, MutableMapping))
    assert isinstance(km.revoked_keys, set)
    assert isinstance(km.key_cache, MutableMapping)
    assert dict(km.key_cache) == {}
    assert km.cache_ttl == 300


def test_is_valid_with_valid_key() -> None:
    """Test is_valid method with a valid key"""
    # Mock storage backend with get method (like Redis)
    mock_storage = Mock()
    mock_storage.get.return_value = (
        '{"user_id": "test_user", "permissions": ["events"], '
        '"created_at": 1000, "expires_at": 9999999999}'
    )
    km = KeyManager(storage_backend=mock_storage)
    valid_key = "valid_key_123456789012345"

    result = km.is_valid(valid_key)
    assert result is True
    # Because benchmark runs the function many times, we can't assert specific call count
    # But we can check if it was called at least once with the expected argument
    mock_storage.get.assert_any_call(f"api_key:{_key_digest(valid_key)}")


def test_is_valid_with_invalid_key() -> None:
    """Test is_valid method with an invalid key"""
    km = KeyManager()

    def test_multiple_invalid_keys() -> list[bool]:
        invalid_results = [
            km.is_valid(""),
            km.is_valid("short"),
            km.is_valid("non_existent_key")
        ]
        return invalid_results

    results = test_multiple_invalid_keys()
    assert all(result is False for result in results)


def test_is_valid_with_expired_key() -> None:
    """Test is_valid method with an expired key"""
    # Mock storage backend with get method (like Redis)
    mock_storage = Mock()
    mock_storage.get.return_value = (
        '{"user_id": "test_user", "permissions": ["events"], '
        '"created_at": 1000, "expires_at": 1001}'
    )
    km = KeyManager(storage_backend=mock_storage)
    expired_key = "expired_key_123456789012345"

    result = km.is_valid(expired_key)
    assert result is False


def test_is_revoked_with_revoked_key() -> None:
    """Test is_revoked method with a revoked key"""
    km = KeyManager()
    revoked_key = "revoked_key_123456789012345"
    km.revoked_keys.add(revoked_key)

    result = km.is_revoked(revoked_key)
    assert result is True


def test_is_revoked_with_non_revoked_key() -> None:
    """Test is_revoked method with a non-revoked key"""
    km = KeyManager()
    non_revoked_key = "non_revoked_key_123456789012345"

    result = km.is_revoked(non_revoked_key)
    assert result is False


def test_revocation_digest_cannot_authenticate_and_survives_restart(tmp_path: Path) -> None:
    path = tmp_path / "revocations.db"
    manager = KeyManager(revocation_store=SQLiteRevocationStore(str(path)))
    key = manager.create_key("same-user", ["events"])
    other_key = manager.create_key("same-user", ["events"])
    manager.cache_key(key)
    assert manager.is_valid(key)
    assert manager.has_permission(key, "events")
    digest = _key_digest(key)
    assert not manager.is_valid(digest)
    assert not manager.has_permission(digest, "events")

    worker = KeyManager(storage_backend=manager.storage, revocation_store=SQLiteRevocationStore(str(path)))
    assert worker.has_permission(key, "events")

    manager.revoke_key(key)
    assert not worker.has_permission(key, "events")
    assert worker.has_permission(other_key, "events")

    restarted = KeyManager(storage_backend=manager.storage, revocation_store=SQLiteRevocationStore(str(path)))
    assert restarted.is_revoked(key)
    assert not restarted.is_valid(key)
    assert not restarted.has_permission(key, "events")
    assert restarted.is_valid(other_key)
    assert restarted.has_permission(other_key, "events")
    assert digest.encode() in path.read_bytes()
    assert key.encode() not in path.read_bytes()


def test_has_permission_with_valid_permission() -> None:
    """Test has_permission method with valid permission"""
    # Mock storage backend with get method (like Redis)
    mock_storage = Mock()
    mock_storage.get.return_value = '{"user_id": "test_user", "permissions": ["events", "chains"], "created_at": 1000}'
    km = KeyManager(storage_backend=mock_storage)
    test_key = "test_key_123456789012345"

    def test_multiple_permissions() -> list[bool]:
        return [
            km.has_permission(test_key, 'events'),
            km.has_permission(test_key, 'chains')
        ]

    results = test_multiple_permissions()
    assert all(results)


def test_has_permission_with_wildcard_permission() -> None:
    """Test has_permission method with wildcard 'all' permission"""
    # Mock storage backend with get method (like Redis)
    mock_storage = Mock()
    mock_storage.get.return_value = '{"user_id": "admin_user", "permissions": ["all"], "created_at": 1000}'
    km = KeyManager(storage_backend=mock_storage)
    test_key = "admin_key_123456789012345"

    def test_multiple_permissions() -> list[bool]:
        return [
            km.has_permission(test_key, 'events'),
            km.has_permission(test_key, 'chains'),
            km.has_permission(test_key, 'any_resource')
        ]

    results = test_multiple_permissions()
    assert all(results)


def test_has_permission_without_permission() -> None:
    """Test has_permission method without required permission"""
    # Mock storage backend with get method (like Redis)
    mock_storage = Mock()
    mock_storage.get.return_value = '{"user_id": "limited_user", "permissions": ["events"], "created_at": 1000}'
    km = KeyManager(storage_backend=mock_storage)
    test_key = "limited_key_123456789012345"

    result = km.has_permission(test_key, 'chains')
    assert result is False


def test_get_user_with_valid_key() -> None:
    """Test get_user method with a valid key"""
    # Mock storage backend with get method (like Redis)
    mock_storage = Mock()
    mock_storage.get.return_value = '{"user_id": "specific_user", "permissions": ["events"], "created_at": 1000}'
    km = KeyManager(storage_backend=mock_storage)
    test_key = "user_key_123456789012345"

    result = km.get_user(test_key)
    assert result == 'specific_user'


def test_get_user_with_invalid_key() -> None:
    """Test get_user method with an invalid key"""
    km = KeyManager()
    invalid_key = "invalid_key_123456789012345"

    result = km.get_user(invalid_key)
    assert result is None


def test_get_app_details_with_valid_key() -> None:
    """Test get_app_details method with a valid key"""
    # Mock storage backend with get method (like Redis)
    mock_storage = Mock()
    app_details = {
        'name': 'Test Application',
        'version': '1.0'
    }
    mock_storage.get.return_value = (
        '{"user_id": "test_user", "permissions": ["events"], '
        '"app_details": {"name": "Test Application", "version": "1.0"}, '
        '"created_at": 1000}'
    )
    km = KeyManager(storage_backend=mock_storage)
    test_key = "app_key_123456789012345"

    result = km.get_app_details(test_key)
    assert result == app_details


def test_get_app_details_with_invalid_key() -> None:
    """Test get_app_details method with an invalid key"""
    # Mock storage backend with get method (like Redis)
    mock_storage = Mock()
    mock_storage.get.return_value = None
    km = KeyManager(storage_backend=mock_storage)
    invalid_key = "invalid_key_123456789012345"

    result = km.get_app_details(invalid_key)
    assert result is None


def test_cache_key() -> None:
    """Test cache_key method"""
    # Mock storage backend with get method (like Redis)
    mock_storage = Mock()
    mock_storage.get.return_value = '{"user_id": "cached_user", "permissions": ["events"], "created_at": 1000}'
    km = KeyManager(storage_backend=mock_storage)
    test_key = "cache_key_123456789012345"

    # Cache the key
    km.cache_key(test_key, ttl=60)

    # Check if it's in cache
    assert _key_digest(test_key) in km.key_cache
    # Note: we can't directly compare the data since it's parsed from JSON
    assert km.key_cache[_key_digest(test_key)]['ttl'] == 60


def test_expired_key_cache_reloads_updated_storage_data() -> None:
    """An expired cached identity must not hide newer backend data."""
    manager = KeyManager()
    api_key = manager.create_key("original-user", ["events"])
    manager.cache_key(api_key, ttl=1)
    storage = manager.storage
    assert isinstance(storage, HashedKeyStorage)
    record = storage[api_key]
    assert isinstance(record, dict)
    storage[api_key] = {**record, "user_id": "updated-user"}
    assert manager.get_user(api_key) == "original-user"

    entry = manager.key_cache[_key_digest(api_key)]
    cached_at = entry["cached_at"]
    assert isinstance(cached_at, float)
    entry["cached_at"] = cached_at - 2

    assert manager.get_user(api_key) == "updated-user"


def test_create_key() -> None:
    """Test create_key method"""
    km = KeyManager()
    user_id = "new_user"
    permissions = ["events", "chains"]
    app_details = {"name": "New App", "version": "1.0"}
    
    # Create a new key
    new_key = km.create_key(user_id, permissions, app_details)

    # Check that key was created
    assert new_key is not None
    assert new_key.startswith("hrc_")
    assert len(new_key) > 16
    
    # Check that key data is stored
    storage = km.storage
    assert isinstance(storage, HashedKeyStorage) and new_key in storage
    stored_data = storage[new_key]
    assert isinstance(stored_data, dict)
    assert stored_data['user_id'] == user_id
    assert stored_data['permissions'] == permissions
    assert stored_data['app_details'] == app_details


def test_revoke_key() -> None:
    """Test revoke_key method"""
    km = KeyManager()
    test_key = "revoke_key_123456789012345"
    
    # Add key to storage
    storage = km.storage
    assert isinstance(storage, HashedKeyStorage)
    storage[test_key] = {
        'user_id': 'test_user',
        'permissions': ['events'],
        'created_at': _FIXED_TIMESTAMP
    }
    
    # Revoke the key
    km.revoke_key(test_key)

    # Check that key is revoked
    assert km.is_revoked(test_key) is True
    
    # Check that key is removed from cache if it was there
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(
            km, "key_cache", {_key_digest(test_key): {'data': {}, 'cached_at': _FIXED_TIMESTAMP, 'ttl': 300}}
        )
        km.revoke_key(test_key)
        assert _key_digest(test_key) not in km.key_cache


def test_initialize_default_keys() -> None:
    """Test initialize_default_keys function"""
    result = initialize_default_keys()

    assert "demo_key" in result
    assert "admin_key" in result
    assert "key_manager" in result
    assert isinstance(result["key_manager"], KeyManager)
    assert len(result["demo_key"]) > 16
    assert len(result["admin_key"]) > 16


def test_initialize_default_keys_rejects_legacy_production_alias(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("HRC_ENV", raising=False)
    monkeypatch.setenv("ENV", "production")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delitem(sys.modules, "pytest", raising=False)

    with pytest.raises(RuntimeError, match="Default keys cannot be created in production"):
        initialize_default_keys()


def test_is_valid_with_edge_cases() -> None:
    """Test is_valid method with edge cases"""
    km = KeyManager()

    def test_multiple_edge_cases() -> list[bool]:
        edge_results = [
            km.is_valid(None),
            km.is_valid(""),
            km.is_valid("abc")
        ]
        return edge_results

    results = test_multiple_edge_cases()
    assert all(result is False for result in results[:3])

    # Test with very long key (should be valid if properly formatted)
    long_key = "hrc_" + "a" * 100
    # Add the key to storage first
    storage = km.storage
    assert isinstance(storage, HashedKeyStorage)
    storage[long_key] = {
        'user_id': 'test_user',
        'permissions': ['events'],
        'created_at': _FIXED_TIMESTAMP
    }
    assert km.is_valid(long_key) is True


def test_has_permission_with_special_characters() -> None:
    """Test has_permission with special characters in resource names"""
    # Mock storage backend
    mock_storage = Mock()
    mock_storage.get.return_value = (
        '{"user_id": "test_user", '
        '"permissions": ["event.read", "data/write", "sys_admin"], '
        '"created_at": 1000}'
    )
    km = KeyManager(storage_backend=mock_storage)
    test_key = "special_chars_key_123456789012345"

    def test_multiple_permissions() -> list[bool]:
        return [
            km.has_permission(test_key, 'event.read'),
            km.has_permission(test_key, 'data/write'),
            km.has_permission(test_key, 'sys_admin'),
            km.has_permission(test_key, 'nonexistent_perm')
        ]

    results = test_multiple_permissions()

    assert all(results[:3])  # First three should be True
    assert not results[3]  # Last one should be False




def test_revoke_key_nonexistent() -> None:
    """Test revoke_key with nonexistent key"""
    km = KeyManager()
    # Should not throw exception
    km.revoke_key("nonexistent_key")
    assert km.is_revoked("nonexistent_key") is True












