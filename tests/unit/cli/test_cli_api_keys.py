"""API keys created and revoked from the command line work against a running server."""

import stat
from pathlib import Path

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from hierachain.api.server import create_app
from hierachain.cli.key import key_group
from hierachain.config.settings import get_settings
from hierachain.security.key_file import load_key_file


@pytest.fixture
def keys_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "config" / "api-keys.json"
    monkeypatch.setenv("HRC_API_KEYS_FILE", str(path))
    monkeypatch.setattr(get_settings(), "API_KEY_REVOCATIONS_DB", str(tmp_path / "revocations.sqlite3"))
    monkeypatch.setattr(get_settings(), "AUTH_ENABLED", True)
    return path


def _create(*arguments: str) -> str:
    result = CliRunner().invoke(key_group, ["create-api-key", *arguments])
    assert result.exit_code == 0, result.output
    return result.stdout.strip()


def test_created_key_is_accepted_until_it_is_revoked(keys_file: Path) -> None:
    operator = _create("--user-id", "operator", "-p", "events", "-p", "chains", "--expires-in-days", "30")
    auditor = _create("--user-id", "auditor", "-p", "chains")
    assert stat.S_IMODE(keys_file.stat().st_mode) == 0o600
    assert [path.name for path in keys_file.parent.iterdir()] == ["api-keys.json"]
    records = load_key_file(keys_file)
    assert records[operator]["permissions"] == ["events", "chains"]
    assert records[operator]["expires_at"] is not None
    assert records[auditor]["expires_at"] is None

    app = create_app()

    @app.get("/protected")
    def protected() -> str:
        return "ok"

    client = TestClient(app)

    def status(api_key: str) -> int:
        return client.get("/protected", headers={"X-API-Key": api_key}).status_code

    assert (status(operator), status(auditor), status("x" * 40)) == (200, 200, 401)
    revoked = CliRunner().invoke(key_group, ["revoke-api-key", "--user-id", "operator"])
    assert revoked.exit_code == 0, revoked.output
    assert operator not in revoked.output
    assert (status(operator), status(auditor)) == (401, 200)
    entered = CliRunner().invoke(key_group, ["revoke-api-key"], input=f"{auditor}\n")
    assert entered.exit_code == 0, entered.output
    assert auditor not in entered.output
    assert status(auditor) == 401


def test_key_commands_reject_bad_input_and_keep_the_file(keys_file: Path) -> None:
    _create("--user-id", "operator", "-p", "events")
    before = keys_file.read_bytes()
    for arguments in (
        ["create-api-key", "--user-id", "x", "-p", "evnts"],
        ["create-api-key", "--user-id", " ", "-p", "events"],
        ["revoke-api-key", "--user-id", "nobody"],
    ):
        assert CliRunner().invoke(key_group, arguments).exit_code != 0
    assert keys_file.read_bytes() == before
    keys_file.write_text("not json")
    assert CliRunner().invoke(key_group, ["create-api-key", "--user-id", "x", "-p", "events"]).exit_code != 0
    assert keys_file.read_text() == "not json"
