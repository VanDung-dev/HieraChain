"""Regression coverage for environment capture and supported setting aliases."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from hierachain.config.settings import ProductionSettings, Settings, validate_ledger_runtime

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]


def _run_settings_probe(
    working_directory: Path,
    variables: dict[str, str],
    script: str,
) -> subprocess.CompletedProcess[str]:
    """Run a fresh Python process with only task-specific HieraChain env values."""
    env = os.environ.copy()
    for name in tuple(env):
        if name.startswith("HRC_") or name in {
            "ENV", "DATABASE_URL", "NODE_ID", "NODE_PORT", "PEERS",
            "REDIS_HOST", "REDIS_PORT",
        }:
            env.pop(name)
    env.update({"HRC_AUTO_CONFIG": "false", **variables})
    python_path = [str(REPOSITORY_ROOT)]
    if env.get("PYTHONPATH"):
        python_path.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(python_path)
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=working_directory,
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )


def test_dotenv_is_loaded_before_settings_capture(tmp_path: Path) -> None:
    """Settings imported from a fresh working directory must see its .env values."""
    (tmp_path / ".env").write_text(
        "\n".join(
            (
                "HRC_ENV=production",
                "HRC_AUTH_ENABLED=true",
                "DATABASE_URL=postgresql://db.example:5432/ledger",
                "HRC_API_PORT=9011",
                "HRC_CORS_ORIGINS=https://portal.example",
                "HRC_AUTO_CONFIG=false",
            )
        ),
        encoding="utf-8",
    )
    result = _run_settings_probe(
        tmp_path,
        {},
        """
import json
from hierachain.config.settings import get_settings
settings = get_settings()
print(json.dumps({
    'database_url': settings.DATABASE_URL,
    'api_port': settings.API_PORT,
    'cors_origins': settings.CORS_ORIGINS,
}))
""",
    )

    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout.strip().splitlines()[-1])
    assert config == {
        "database_url": "postgresql://db.example:5432/ledger",
        "api_port": 9011,
        "cors_origins": ["https://portal.example"],
    }


def test_kubernetes_environment_aliases_are_read() -> None:
    """Legacy Kubernetes names map to node and Redis settings."""
    result = _run_settings_probe(
        REPOSITORY_ROOT,
        {
            "NODE_ID": "legacy-node-2",
            "HRC_REDIS_HOST": "redis.hierachain.svc",
            "HRC_REDIS_PORT": "6380",
        },
        """
import json
from hierachain.config.settings import ProductionSettings, Settings, validate_ledger_runtime
_config = Settings()
print(json.dumps({
    'node_id': _config.NODE_ID,
    'redis_host': _config.REDIS_HOST,
    'redis_port': _config.REDIS_PORT,
}))
""",
    )

    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout.strip().splitlines()[-1])
    assert config == {
        "node_id": "legacy-node-2",
        "redis_host": "redis.hierachain.svc",
        "redis_port": 6380,
    }






def test_unsupported_master_key_settings_fail_closed() -> None:
    """Unimplemented provider and file selections must be rejected explicitly."""
    unsupported_settings = (
        {"HRC_MASTER_KEY_SOURCE": "vault"},
        {"HRC_MASTER_KEY_SOURCE": "file"},
        {"HRC_MASTER_KEY_FILE": "/tmp/unused-master-key"},
    )
    for variables in unsupported_settings:
        with patch.dict(os.environ, variables, clear=True):
            with pytest.raises(ValueError, match="Unsupported master-key configuration"):
                Settings()


def test_environment_master_key_alias_remains_accepted() -> None:
    """Keep the existing environment-secret behavior while dropping unused metadata."""
    with patch.dict(os.environ, {"HRC_MASTER_KEY_SOURCE": "env"}, clear=True):
        assert "master_key" not in Settings().get_auth_config()


@pytest.mark.parametrize("name", ["HRC_ENABLE_ZK_PROOFS", "HRC_ZK_REQUIRED_MAINCHAIN"])
def test_removed_zero_knowledge_settings_fail_loudly_only_when_enabled(name: str) -> None:
    with patch.dict(os.environ, {name: "false"}, clear=True):
        Settings()
    with patch.dict(os.environ, {name: "true"}, clear=True):
        with pytest.raises(ValueError, match="no zero-knowledge proof system"):
            Settings()


def test_production_allows_pof_with_durable_storage_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HRC_ENV", "production")
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "sqlite")
    validate_ledger_runtime(ProductionSettings(), "proof_of_federation")
    validate_ledger_runtime(ProductionSettings(), "proof_of_authority")
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "memory")
    with pytest.raises(RuntimeError, match="requires durable storage"):
        validate_ledger_runtime(ProductionSettings(), "proof_of_federation")
