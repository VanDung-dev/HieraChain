"""
Unit tests for APIKeyVerifier module

This module contains unit tests for the APIKeyVerifier class, including API key
verification, permission checking, and security event logging.
"""

from collections.abc import Iterator
from unittest.mock import ANY, Mock, patch

import pytest
from fastapi import HTTPException, Request
from pytest_benchmark.fixture import BenchmarkFixture

from hierachain.config.settings import AuthConfig
from hierachain.security.verify import (
    APIKeyVerifier,
)


@pytest.fixture
def mock_key_manager() -> Iterator[Mock]:
    """Mock KeyManager for testing"""
    with patch('hierachain.security.key_manager.KeyManager') as mock_km:
        mock_instance = Mock()
        mock_instance.is_valid.return_value = True
        mock_instance.is_revoked.return_value = False
        mock_instance.get_user.return_value = "test_user"
        mock_instance.get_app_details.return_value = {"name": "Test App"}
        mock_instance.has_permission.return_value = True
        mock_km.return_value = mock_instance
        yield mock_instance


@pytest.fixture
def default_config() -> AuthConfig:
    """Default configuration for APIKeyVerifier"""
    return {
        "enabled": True,
        "key_location": "header",
        "key_name": "x-api-key",
        "cache_ttl": 300,
        "revocation_check": "daily"
    }


@pytest.fixture
def disabled_config() -> AuthConfig:
    """Configuration with verification disabled"""
    return {
        "enabled": False,
        "key_location": "header",
        "key_name": "x-api-key",
        "cache_ttl": 300,
        "revocation_check": "daily"
    }


@pytest.fixture
def mock_request() -> Mock:
    request = Mock(spec=Request)
    request.headers = {}
    return request


@pytest.mark.asyncio
async def test_verify_api_key_success(
    mock_key_manager: Mock, default_config: AuthConfig, benchmark: BenchmarkFixture, mock_request: Mock,
) -> None:
    """Test successful API key verification"""
    verify_key = APIKeyVerifier(default_config)
    verify_key.key_manager = mock_key_manager

    async def verify_key_async() -> dict[str, object]:
        return await verify_key(request=mock_request, api_key="valid_api_key")

    context = await benchmark.pedantic(verify_key_async, iterations=1, rounds=1)

    assert "user_id" in context
    assert "app_details" in context
    assert context["user_id"] == "test_user"
    assert context["app_details"]["name"] == "Test App"
    assert "api_key_prefix" in context
    assert "verified_at" in context
    
    # Check that key manager methods were called
    mock_key_manager.is_valid.assert_called_once_with("valid_api_key")
    mock_key_manager.is_revoked.assert_called_once_with("valid_api_key")
    mock_key_manager.get_user.assert_called_once_with("valid_api_key")
    mock_key_manager.get_app_details.assert_called_once_with("valid_api_key")


@pytest.mark.asyncio
async def test_verify_api_key_missing_key(default_config: AuthConfig, mock_request: Mock) -> None:
    """Test verification with missing API key"""
    verify_key = APIKeyVerifier(default_config)
    
    with pytest.raises(HTTPException) as exc_info:
        await verify_key(request=mock_request, api_key=None)
    
    assert exc_info.value.status_code == 401
    assert "API key missing" in str(exc_info.value.detail)


@pytest.mark.asyncio
async def test_verify_api_key_invalid_key(
    mock_key_manager: Mock, default_config: AuthConfig, mock_request: Mock
) -> None:
    """Test verification with invalid API key"""
    mock_key_manager.is_valid.return_value = False
    verify_key = APIKeyVerifier(default_config)
    verify_key.key_manager = mock_key_manager
    
    with pytest.raises(HTTPException) as exc_info:
        await verify_key(request=mock_request, api_key="invalid_api_key")
    
    assert exc_info.value.status_code == 401
    assert "Invalid API key" in str(exc_info.value.detail)
    
    mock_key_manager.is_valid.assert_called_once_with("invalid_api_key")


@pytest.mark.asyncio
async def test_verify_api_key_revoked_key(
    mock_key_manager: Mock, default_config: AuthConfig, mock_request: Mock
) -> None:
    """Test verification with revoked API key"""
    mock_key_manager.is_valid.return_value = True
    mock_key_manager.is_revoked.return_value = True
    verify_key = APIKeyVerifier(default_config)
    verify_key.key_manager = mock_key_manager
    
    with pytest.raises(HTTPException) as exc_info:
        await verify_key(request=mock_request, api_key="revoked_api_key")
    
    assert exc_info.value.status_code == 401
    assert "API key revoked" in str(exc_info.value.detail)
    
    mock_key_manager.is_revoked.assert_called_once_with("revoked_api_key")
    mock_key_manager.is_valid.assert_not_called()


@pytest.mark.asyncio
async def test_verify_api_key_disabled(disabled_config: AuthConfig, mock_request: Mock) -> None:
    """Test verification when disabled"""
    verify_key = APIKeyVerifier(disabled_config)
    
    context = await verify_key(request=mock_request, api_key="any_key")
    
    assert context["user_id"] == "system"
    app_details = context["app_details"]
    assert isinstance(app_details, dict)
    assert app_details["name"] == "System Access"


@pytest.mark.asyncio
async def test_verify_api_key_cache_enabled(
    mock_key_manager: Mock, default_config: AuthConfig, benchmark: BenchmarkFixture, mock_request: Mock
) -> None:
    """Test that caching is used when enabled"""
    verify_key = APIKeyVerifier(default_config)
    verify_key.key_manager = mock_key_manager

    async def verify_key_async() -> dict[str, object]:
        return await verify_key(request=mock_request, api_key="valid_api_key")

    await benchmark.pedantic(verify_key_async, iterations=1, rounds=1)

    mock_key_manager.cache_key.assert_called_once_with("valid_api_key", ttl=300)












# New test cases as requested

@pytest.mark.asyncio
async def test_verify_api_key_cache_zero_ttl(mock_key_manager: Mock, mock_request: Mock) -> None:
    """Test cache behavior with TTL=0"""
    config: AuthConfig = {
        "enabled": True,
        "key_location": "header",
        "key_name": "x-api-key",
        "cache_ttl": 0,
        "revocation_check": "daily"
    }
    verify_key = APIKeyVerifier(config)
    verify_key.key_manager = mock_key_manager
    
    await verify_key(request=mock_request, api_key="valid_api_key")
    
    # With TTL=0, cache_key should not be called
    mock_key_manager.cache_key.assert_not_called()






@pytest.mark.asyncio
async def test_verify_api_key_security_logging(
    mock_key_manager: Mock, default_config: AuthConfig, mock_request: Mock,
) -> None:
    """Test security event logging"""
    verify_key = APIKeyVerifier(default_config)
    verify_key.key_manager = mock_key_manager
    
    # Mock the _log_security_event method to track calls
    with patch.object(APIKeyVerifier, '_log_security_event') as mock_log:
        # Test successful verification logs
        await verify_key(request=mock_request, api_key="valid_api_key")
        mock_log.assert_called_with("successful_verification", {
            "user_id": "test_user",
            "app_name": "Test App",
            "timestamp": ANY
        })
        
        # Reset mock
        mock_log.reset_mock()
        
        # Test invalid key logs
        mock_key_manager.is_valid.return_value = False
        try:
            await verify_key(request=mock_request, api_key="invalid_api_key")
        except HTTPException:
            pass
        
        mock_log.assert_called_with("invalid_api_key", {
            "key_prefix": "invalid_",
            "timestamp": ANY
        })




# Integration test between APIKeyVerifier and ResourcePermissionChecker


# Test cases for invalid configurations




    # Note: The actual fallback behavior depends on implementation
