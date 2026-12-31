import json
from pathlib import Path

import pytest

from hierachain.config.settings import settings
from hierachain.security.auth_stores import SQLiteRevocationStore
from hierachain.security.key_file import KeyFile, add_key_to_file
from hierachain.security.key_manager import KeyManager


@pytest.fixture
def keys_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(settings, "API_KEY_REVOCATIONS_DB", str(tmp_path / "revocations.db"))
    return tmp_path / "keys.json"


def _manager(keys_file: Path) -> KeyManager:
    return KeyManager(KeyFile(keys_file), SQLiteRevocationStore(str(keys_file.with_name("revocations.db"))))


def _rewrite(keys_file: Path, content: str) -> None:
    replacement = keys_file.with_suffix(".new")
    replacement.touch(mode=0o600)
    replacement.write_text(content)
    replacement.replace(keys_file)


def test_running_manager_accepts_a_key_added_later(keys_file: Path) -> None:
    first = add_key_to_file(keys_file, "first", ["events"], None)
    manager = _manager(keys_file)
    second = "k" * 40
    assert manager.is_valid(first)
    assert not manager.is_valid(second) and not manager.has_permission(second, "chains")

    records = json.loads(keys_file.read_text())
    records[second] = {"user_id": "second", "permissions": ["chains"]}
    _rewrite(keys_file, json.dumps(records))

    assert manager.is_valid(second) and manager.is_valid(first)
    assert manager.get_user(second) == "second"
    assert manager.has_permission(second, "chains") and not manager.has_permission(second, "events")


def test_removed_key_and_changed_permissions_apply_at_once(keys_file: Path) -> None:
    kept = add_key_to_file(keys_file, "kept", ["events"], None)
    removed = add_key_to_file(keys_file, "removed", ["all"], None)
    manager = _manager(keys_file)
    for api_key in (kept, removed):
        manager.cache_key(api_key)
        assert manager.has_permission(api_key, "events")

    _rewrite(keys_file, json.dumps({kept: {"user_id": "kept", "permissions": ["chains"]}}))

    assert not manager.is_valid(removed) and not manager.has_permission(removed, "events")
    assert manager.has_permission(kept, "chains") and not manager.has_permission(kept, "events")


@pytest.mark.parametrize("content", ["", "{", "{}", '{"short": {"user_id": "x", "permissions": ["all"]}}'])
def test_unusable_file_keeps_the_previous_keys(content: str, keys_file: Path) -> None:
    api_key = add_key_to_file(keys_file, "operator", ["all"], None)
    original = keys_file.read_text()
    manager = _manager(keys_file)

    _rewrite(keys_file, content)
    assert manager.is_valid(api_key)
    keys_file.unlink()
    assert manager.is_valid(api_key)

    _rewrite(keys_file, original)
    added = add_key_to_file(keys_file, "second", ["events"], None)
    assert manager.is_valid(api_key) and manager.is_valid(added)


def test_revoked_key_stays_revoked_after_a_reload(keys_file: Path) -> None:
    api_key = add_key_to_file(keys_file, "operator", ["all"], None)
    manager = _manager(keys_file)
    manager.revoke_key(api_key)

    add_key_to_file(keys_file, "second", ["events"], None)

    assert not manager.is_valid(api_key) and not manager.has_permission(api_key, "events")
