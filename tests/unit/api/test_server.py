"""
Test suite for the Hierachain API server module.
"""

import asyncio
import json
import logging
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from starlette.websockets import WebSocketDisconnect

from hierachain.api import create_app, server
from hierachain.config import (
    get_settings,
)
from hierachain.security.key_manager import KeyManager
from hierachain.security.key_store import HashedKeyStorage


def _run_server_lifespan() -> None:
    async def run() -> None:
        with patch.object(server, "_load_production_key_manager", return_value=KeyManager()):
            app = create_app()
        async with server.lifespan(app):
            pass

    asyncio.run(run())


def test_graphql_route_is_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HRC_ENV", "test")
    monkeypatch.setenv("HRC_AUTH_ENABLED", "false")
    app = create_app()
    with TestClient(app) as client:
        assert client.post("/graphql", json={"query": "{ allChains { chainName } }"}).status_code == 404
        assert client.get("/api/ledger/health").status_code == 200


@pytest.mark.parametrize(("setting", "value", "message"), [
    ("ENABLE_ZK_PROOFS", True, "Production ZK proving and verification are unavailable"),
    ("ZK_PROOF_REQUIRED_FOR_MAINCHAIN", True, "Production ZK proving and verification are unavailable"),
])
def test_unsupported_production_modes_fail_before_api_key_loading(
    monkeypatch: pytest.MonkeyPatch, setting: str, value: bool | str, message: str,
) -> None:
    monkeypatch.setenv("HRC_ENV", "production")
    monkeypatch.setenv("HRC_AUTH_ENABLED", "true")
    instance = get_settings()
    monkeypatch.setattr(instance, "MAINCHAIN_CONSENSUS", "proof_of_authority")
    monkeypatch.setattr(instance, "ENABLE_ZK_PROOFS", False)
    monkeypatch.setattr(instance, "ZK_PROOF_REQUIRED_FOR_MAINCHAIN", False)
    monkeypatch.setattr(instance, setting, value)
    with pytest.raises(RuntimeError, match=message):
        create_app()


def test_pof_internal_endorsement_route_registered_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HRC_ENV", "production")
    monkeypatch.setenv("HRC_AUTH_ENABLED", "true")
    instance = get_settings()
    monkeypatch.setattr(instance, "MAINCHAIN_CONSENSUS", "proof_of_authority")
    monkeypatch.setattr(instance, "ENABLE_ZK_PROOFS", False)
    monkeypatch.setattr(instance, "ZK_PROOF_REQUIRED_FOR_MAINCHAIN", False)
    with patch.object(server, "_load_production_key_manager", return_value=KeyManager()):
        app = create_app()
    assert any(route.path == "/internal/pof/endorse" for route in app.routes)
    assert any(route.path == "/internal/pof/append" for route in app.routes)
    assert "/internal/pof/append" in server.EXEMPT_PATHS


def test_run_server_passes_configured_ssl_files(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    from types import SimpleNamespace

    captured: dict[str, object] = {}

    def fake_run(*_args: object, **kwargs: object) -> None:
        captured.update(kwargs)

    monkeypatch.setenv("HRC_ENV", "test")
    monkeypatch.setenv("HRC_API_SSL_CERTFILE", "/run/tls/server.crt")
    monkeypatch.setenv("HRC_API_SSL_KEYFILE", "/run/tls/server.key")
    monkeypatch.setitem(sys.modules, "uvloop", SimpleNamespace(install=lambda: None))
    monkeypatch.setitem(sys.modules, "uvicorn", SimpleNamespace(run=fake_run))
    server.run_server()
    assert captured["ssl_certfile"] == "/run/tls/server.crt"
    assert captured["ssl_keyfile"] == "/run/tls/server.key"

    monkeypatch.delenv("HRC_API_SSL_CERTFILE", raising=False)
    monkeypatch.delenv("HRC_API_SSL_KEYFILE", raising=False)
    captured.clear()
    server.run_server()
    assert captured["ssl_certfile"] is None
    assert captured["ssl_keyfile"] is None


def test_json_responses_preserve_http_and_validation_contracts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HRC_AUTH_ENABLED", "false")
    monkeypatch.setenv("HRC_ENV", "test")
    app = create_app()

    @app.get("/json-probe", response_model=None)
    def probe(reading: int = 1) -> dict[str, object]:
        return {"name": "Thiết bị 🌱", "reading": reading}

    client = TestClient(app)
    try:
        response = client.get("/json-probe")
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/json"
        assert "Thiết bị 🌱".encode("utf-8") in response.content
        assert response.json() == {"name": "Thiết bị 🌱", "reading": 1}
        missing = client.get("/missing-json-probe")
        assert missing.status_code == 404
        assert missing.json() == {"detail": "Not Found"}
        invalid = client.get("/json-probe?reading=invalid")
        assert invalid.status_code == 422
        assert invalid.json()["detail"][0]["loc"] == ["query", "reading"]
        assert client.post("/json-probe").headers["allow"] == "GET"
    finally:
        client.close()


def test_default_json_response_preserves_model_schema_and_large_integers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HRC_AUTH_ENABLED", "false")
    monkeypatch.setenv("HRC_ENV", "test")
    app = create_app()

    class Reading(BaseModel):
        value: int
        name: str

    @app.get("/model-json-probe", response_model=Reading)
    def probe() -> dict[str, object]:
        return {"value": 2**80 + 1, "name": "Thiết bị 🌱"}

    with TestClient(app) as client:
        response = client.get("/model-json-probe")
        assert response.status_code == 200
        assert json.loads(response.content) == {"value": 2**80 + 1, "name": "Thiết bị 🌱"}
        schema = client.get("/openapi.json").json()
    response_schema = schema["paths"]["/model-json-probe"]["get"]["responses"]["200"]
    model_schema = response_schema["content"]["application/json"]["schema"]
    assert model_schema == {"$ref": "#/components/schemas/Reading"}


def test_global_exception_handler_dev_debug(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HRC_ENV", "dev")
    monkeypatch.setattr(get_settings(), "LOG_LEVEL", "DEBUG")
    app = create_app()

    @app.get("/test-error")
    async def throw_error() -> None:
        raise ValueError("Secret database connection string failed!")

    client = TestClient(app, raise_server_exceptions=False)
    response = client.get("/test-error")
    assert response.status_code == 500
    data = response.json()
    assert data["error"] == "Internal server error"
    assert data["message"] == "An unexpected error occurred"
    assert "Secret database connection string" in data["detail"]




def test_global_exception_handler_production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HRC_ENV", "production")
    monkeypatch.setenv("HRC_AUTH_ENABLED", "true")
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "sqlite")
    monkeypatch.setattr(get_settings(), "LOG_LEVEL", "DEBUG")
    monkeypatch.setattr(server, "_load_production_key_manager", lambda: KeyManager())
    app = create_app()
    api_key = app.state.auth_verifier.key_manager.create_key("test_user", ["all"])

    @app.get("/test-error-prod")
    async def throw_error_prod() -> None:
        raise ValueError("Secret database connection string failed!")

    client = TestClient(app, raise_server_exceptions=False)
    response = client.get("/test-error-prod", headers={"X-API-Key": api_key})
    assert response.status_code == 500
    data = response.json()
    assert data["error"] == "Internal server error"
    assert data["message"] == "An unexpected error occurred"
    assert data["detail"] == "Contact system administrator"
    assert "Secret database" not in data["detail"]




def test_global_exception_handler_dev_info(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HRC_ENV", "dev")
    monkeypatch.setattr(get_settings(), "LOG_LEVEL", "INFO")
    app = create_app()

    @app.get("/test-error-info")
    async def throw_error_info() -> None:
        raise ValueError("Secret database connection string failed!")

    client = TestClient(app, raise_server_exceptions=False)
    response = client.get("/test-error-info")
    assert response.status_code == 500
    data = response.json()
    assert data["error"] == "Internal server error"
    assert data["message"] == "An unexpected error occurred"
    assert data["detail"] == "Contact system administrator"
    assert "Secret database" not in data["detail"]




def test_cors_middleware_dev_allow_all(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test CORS in dev: wildcard origins, credentials=False"""
    monkeypatch.setenv("HRC_ENV", "dev")
    monkeypatch.setattr(get_settings(), "CORS_ALLOW_ALL", True)
    app = create_app()
    client = TestClient(app)
    response = client.options("/", headers={
        "Origin": "http://localhost:2661",
        "Access-Control-Request-Method": "GET"
    })

    assert response.status_code == 200
    acao = response.headers.get("access-control-allow-origin")
    assert acao in ("http://localhost:2661", "*")
    acac = response.headers.get("access-control-allow-credentials")
    assert acac is None or acac == "false"




def test_cors_middleware_prod_allow_origins(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test CORS in production: only explicit origins allowed"""
    allowed = ['https://dashboard.hierachain.com']
    monkeypatch.setenv("HRC_ENV", "production")
    monkeypatch.setenv("HRC_AUTH_ENABLED", "true")
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "sqlite")
    instance = get_settings()
    monkeypatch.setattr(instance, "CORS_ALLOW_ALL", False)
    monkeypatch.setattr(instance, "CORS_ORIGINS", allowed)
    monkeypatch.setattr(server, "_load_production_key_manager", lambda: KeyManager())
    app = create_app()
    client = TestClient(app)

    response = client.options("/", headers={
        "Origin": "https://dashboard.hierachain.com",
        "Access-Control-Request-Method": "GET"
    })
    assert response.status_code == 200
    assert (response.headers.get("access-control-allow-origin") == "https://dashboard.hierachain.com")
    assert (response.headers.get("access-control-allow-credentials") == "true")

    response2 = client.options("/", headers={
        "Origin": "https://malicious.com",
        "Access-Control-Request-Method": "GET"
    })
    assert (
        response2.headers.get("access-control-allow-origin")
        is None
        or response2.headers.get("access-control-allow-origin") != "https://malicious.com"
    )




def test_cors_prod_restricted_methods(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test CORS in production: only configured methods allowed"""
    allowed_methods = ["GET", "POST", "OPTIONS"]
    monkeypatch.setenv("HRC_ENV", "production")
    monkeypatch.setenv("HRC_AUTH_ENABLED", "true")
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "sqlite")
    instance = get_settings()
    monkeypatch.setattr(instance, "CORS_ALLOW_ALL", False)
    monkeypatch.setattr(instance, "CORS_ORIGINS", ['https://dashboard.hierachain.com'])
    monkeypatch.setattr(instance, "CORS_ALLOW_METHODS", allowed_methods)
    monkeypatch.setattr(server, "_load_production_key_manager", lambda: KeyManager())
    app = create_app()
    client = TestClient(app)

    response = client.options("/", headers={
        "Origin": "https://dashboard.hierachain.com",
        "Access-Control-Request-Method": "GET"
    })
    assert response.status_code == 200
    methods_header = response.headers.get("access-control-allow-methods", "")
    assert "GET" in methods_header




def test_cors_prod_wildcard_rejected_at_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Production refuses CORS_ALLOW_ALL=True at startup (fail-fast)."""
    monkeypatch.setenv("HRC_ENV", "production")
    monkeypatch.setenv("HRC_AUTH_ENABLED", "true")
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "sqlite")
    monkeypatch.setattr(get_settings(), "CORS_ALLOW_ALL", True)
    monkeypatch.setattr(server, "_load_production_key_manager", lambda: KeyManager())

    with pytest.raises(RuntimeError, match="HRC_CORS_ALLOW_ALL=false"):
        create_app()






def test_cors_prod_empty_origins_warning(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test that production with empty CORS_ORIGINS logs a warning"""
    monkeypatch.setenv("HRC_ENV", "production")
    monkeypatch.setenv("HRC_AUTH_ENABLED", "true")
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "sqlite")
    instance = get_settings()
    monkeypatch.setattr(instance, "CORS_ALLOW_ALL", False)
    monkeypatch.setattr(instance, "CORS_ORIGINS", [])
    monkeypatch.setattr(server, "_load_production_key_manager", lambda: KeyManager())
    app = create_app()
    with caplog.at_level(logging.WARNING, logger="hierachain.api.server"):
        with TestClient(app):
            pass

    assert any(
        "CORS_ORIGINS is empty in production" in msg
        for msg in caplog.messages
    )




def test_production_postgres_startup_requires_explicit_database_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HRC_ENV", "prod")
    monkeypatch.setenv("HRC_AUTH_ENABLED", "true")
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "postgres")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("HRC_DATABASE_URL", raising=False)

    with (
        patch.object(server.ws_manager, "start", new=AsyncMock()) as start,
        patch.object(server.ws_manager, "stop", new=AsyncMock()),
        pytest.raises(RuntimeError, match="requires DATABASE_URL or HRC_DATABASE_URL"),
    ):
        _run_server_lifespan()

    start.assert_not_awaited()


def test_production_rejects_disabled_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HRC_ENV", "production")
    monkeypatch.setenv("HRC_AUTH_ENABLED", "false")

    with pytest.raises(ValueError, match="Production requires HRC_AUTH_ENABLED=true"):
        create_app()


def test_production_requires_provisioned_api_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HRC_ENV", "production")
    monkeypatch.setenv("HRC_AUTH_ENABLED", "true")
    monkeypatch.delenv("HRC_API_KEYS_FILE", raising=False)

    with pytest.raises(RuntimeError, match="requires HRC_API_KEYS_FILE"):
        create_app()


def test_production_key_file_survives_app_restart(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    provisioner = KeyManager()
    api_key = provisioner.create_key("operator", ["chains", "events"])
    key_file = tmp_path / "api_keys.json"
    storage = provisioner.storage
    assert isinstance(storage, HashedKeyStorage)
    key_file.write_text(
        json.dumps({api_key: storage[api_key]}), encoding="utf-8"
    )
    key_file.chmod(0o600)
    monkeypatch.setenv("HRC_ENV", "production")
    monkeypatch.setenv("HRC_AUTH_ENABLED", "true")
    monkeypatch.setenv("HRC_API_KEYS_FILE", str(key_file))

    app = create_app()

    @app.get("/protected")
    async def protected() -> dict[str, bool]:
        return {"ok": True}

    client = TestClient(app)
    assert client.get("/protected").status_code == 401
    assert client.get("/protected", headers={"X-API-Key": "invalid"}).status_code == 401
    assert client.get("/protected", headers={"X-API-Key": api_key}).status_code == 200
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws"):
            pass
    with client.websocket_connect("/ws", headers={"X-API-Key": api_key}) as websocket:
        assert websocket.receive_json()["type"] == "connected"

    restarted_app = create_app()
    assert restarted_app.state.auth_verifier.key_manager.get_user(api_key) == "operator"


def test_production_rejects_empty_key_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    key_file = tmp_path / "api_keys.json"
    key_file.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("HRC_ENV", "production")
    monkeypatch.setenv("HRC_AUTH_ENABLED", "true")
    monkeypatch.setenv("HRC_API_KEYS_FILE", str(key_file))

    with pytest.raises(RuntimeError, match="nonempty key map"):
        create_app()


def test_invalid_storage_backend_prevents_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HRC_ENV", "dev")
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "postgres_typo")

    with (
        patch.object(server.ws_manager, "start", new=AsyncMock()) as start,
        patch.object(server.ws_manager, "stop", new=AsyncMock()),
        pytest.raises(ValueError, match="Unsupported HRC_STORAGE_BACKEND value"),
    ):
        _run_server_lifespan()

    start.assert_not_awaited()


@pytest.mark.parametrize("variable", ["DATABASE_URL", "HRC_DATABASE_URL"])
def test_production_postgres_startup_accepts_explicit_database_url(
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
) -> None:
    monkeypatch.setenv("HRC_ENV", "production")
    monkeypatch.setenv("HRC_AUTH_ENABLED", "true")
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "postgres")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("HRC_DATABASE_URL", raising=False)
    monkeypatch.setenv(variable, "postgresql://node:secret@database/hierachain")

    with (
        patch.object(server.ws_manager, "start", new=AsyncMock()),
        patch.object(server.ws_manager, "stop", new=AsyncMock()),
    ):
        _run_server_lifespan()


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "node.example.internal"])
def test_non_loopback_bind_without_auth_is_rejected(
    monkeypatch: pytest.MonkeyPatch, host: str,
) -> None:
    monkeypatch.setenv("HRC_ENV", "test")
    instance = get_settings()
    monkeypatch.setattr(instance, "API_HOST", host)
    monkeypatch.setattr(instance, "AUTH_ENABLED", False)

    with pytest.raises(RuntimeError, match="non-loopback API host with authentication disabled"):
        create_app()


def test_loopback_bind_without_auth_is_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HRC_ENV", "test")
    instance = get_settings()
    monkeypatch.setattr(instance, "API_HOST", "127.0.0.1")
    monkeypatch.setattr(instance, "AUTH_ENABLED", False)

    assert create_app() is not None


def test_production_memory_storage_is_rejected_at_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HRC_ENV", "production")
    monkeypatch.setenv("HRC_AUTH_ENABLED", "true")
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "memory")
    instance = get_settings()
    monkeypatch.setattr(instance, "CORS_ALLOW_ALL", False)
    monkeypatch.setattr(server, "_load_production_key_manager", lambda: KeyManager())

    with pytest.raises(RuntimeError, match="durable storage, not memory"):
        create_app()


def test_production_env_file_must_be_owner_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("HRC_ENV=production\n")
    env_file.chmod(0o644)
    monkeypatch.setenv("HRC_ENV", "production")
    monkeypatch.setenv("HRC_AUTH_ENABLED", "true")
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "sqlite")
    monkeypatch.setenv("HRC_ENV_FILE", str(env_file))
    instance = get_settings()
    monkeypatch.setattr(instance, "CORS_ALLOW_ALL", False)
    monkeypatch.setattr(server, "_load_production_key_manager", lambda: KeyManager())

    with pytest.raises(RuntimeError, match="owner-only"):
        create_app()
