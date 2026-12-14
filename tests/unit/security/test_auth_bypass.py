"""
Unit tests for authentication bypass prevention.
"""

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import pytest
from fastapi import HTTPException

from hierachain.security.key_provider import CryptoError, KeyPair


@pytest.fixture
def mock_missing_identity() -> Iterator[Mock]:
    """Mock identity file as missing."""
    with patch("os.path.exists") as mock_exists:
        mock_exists.return_value = False
        yield mock_exists


@pytest.fixture
def mock_corrupt_identity() -> Iterator[Mock]:
    """Mock identity file as corrupt/unreadable."""
    with patch("os.path.exists") as mock_exists:
        mock_exists.return_value = True
        with patch("hierachain.security.key_provider.LocalKeyProvider.from_file") as mock_load:
            mock_load.side_effect = CryptoError("Invalid identity file")
            yield mock_load


@pytest.fixture
def valid_identity_file(tmp_path: Path) -> str:
    """Create a valid identity file for testing."""
    identity_dir = tmp_path / "config"
    identity_dir.mkdir()
    
    kp = KeyPair.generate()
    
    identity_file = identity_dir / "identity.json"
    import json
    identity_file.write_text(json.dumps({
        "public_key": kp.public_key,
        "private_key": kp.private_key
    }))
    
    return str(identity_file)


def test_ephemeral_key_not_allowed_when_identity_missing(mock_missing_identity: Mock) -> None:
    """Verify that system rejects access when identity file is missing."""
    from hierachain.api.admin import endpoints
    
    with pytest.raises(HTTPException) as exc_info:
        endpoints.get_current_key_provider()
    
    assert exc_info.value.status_code == 401
    assert "identity" in exc_info.value.detail.lower() or "configured" in exc_info.value.detail.lower()


def test_corrupt_identity_file_rejected(mock_corrupt_identity: Mock) -> None:
    """Test that corrupt identity files are rejected with 401."""
    from hierachain.api.admin import endpoints
    
    with pytest.raises(HTTPException) as exc_info:
        endpoints.get_current_key_provider()
    
    assert exc_info.value.status_code == 401


def test_valid_identity_loads_successfully(valid_identity_file: str) -> None:
    """Test that valid identity files are loaded correctly."""
    with patch("hierachain.api.admin.endpoints.get_settings") as mock_settings:
        mock_s = MagicMock()
        mock_s.VALIDATOR_IDENTITY_PATH = valid_identity_file
        mock_settings.return_value = mock_s
        
        from hierachain.api.admin import endpoints
        provider = endpoints.get_current_key_provider()
        
        import json as _json
        from pathlib import Path as _Path

        expected_public_key = _json.loads(_Path(valid_identity_file).read_text())["public_key"]
        assert provider is not None
        assert provider.public_key_hex == expected_public_key


def test_identity_path_not_exists_raises_error(tmp_path: Path) -> None:
    """Test that non-existent identity path properly raises error."""
    fake_path = tmp_path / "nonexistent" / "identity.json"
    
    from hierachain.api.admin import endpoints
    
    with patch.object(endpoints, 'get_settings') as mock_settings:
        mock_s = MagicMock()
        mock_s.VALIDATOR_IDENTITY_PATH = str(fake_path)
        mock_settings.return_value = mock_s
        
        with pytest.raises(HTTPException) as exc_info:
            endpoints.get_current_key_provider()
        
        assert exc_info.value.status_code == 401
