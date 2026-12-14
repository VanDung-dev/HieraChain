"""Recovery checks for API key/cache lifecycle."""


import pytest

from hierachain.security import KeyManager


@pytest.mark.recovery
def test_api_key_revocation_recovery() -> None:
    """
    Test recovery from compromised API key scenarios.
    Validates key revocation and replacement workflow.
    """
    # Using a simple dict as storage backend for testing
    storage_backend = {}
    key_manager = KeyManager(storage_backend)
    
    # Create initial key
    original_key = key_manager.create_key(
        user_id="test_user",
        permissions=["events", "chains"],
        app_details={"name": "Test App"}
    )
    
    # Test initial key is created (not necessarily valid yet)
    assert isinstance(original_key, str) and len(original_key) > 0
    assert key_manager.is_valid(original_key) is True
    
    # Test key storage - the key shouldalready be stored by create_key
    key_data = key_manager._get_key_data(original_key)
    assert key_data is not None # This was failing, let's check why
    
    # Test key revocation
    key_manager.revoke_key(original_key)
    assert key_manager.is_revoked(original_key) is True
    
    # Test replacement key creation
    replacement_key = key_manager.create_key(
        user_id="test_user",
        permissions=["events", "chains"],
        app_details={"name": "Test App -Replacement"}
    )
    
    # Replacement should be valid and different
    assert isinstance(replacement_key, str)
    assert len(replacement_key) > 0
    assert replacement_key != original_key
    assert key_manager.is_valid(original_key) is False
    assert key_manager.is_valid(replacement_key) is True
    assert key_manager.has_permission(replacement_key, "events") is True

