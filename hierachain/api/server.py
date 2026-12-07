"""
FastAPI server for HieraChain Ledger

This module implements the REST API server for the HieraChain Ledger
The Ledger implements a hierarchical structure where the Main Chain
only stores proofs from Sub-Chains.

The server uses FastAPI for high performance and includes proper
error handling, CORS support, and comprehensive logging.
"""

import asyncio
import json
import logging
import os
import time
import traceback
import warnings
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.requests import HTTPConnection

from hierachain.adapters.database.auth_state import (
    RedisRevocationStore,
    SQLiteRevocationStore,
)
from hierachain.api.admin.endpoints import router as admin_router
from hierachain.api.business.router import business_router
from hierachain.api.context import get_p2p_client, set_p2p_client
from hierachain.api.ledger.depds import close_hierarchy_manager
from hierachain.api.ledger.router import ledger_router
from hierachain.api.middleware import (
    add_payload_limit,
    add_rate_limit,
    add_request_logging,
    add_security_headers,
)
from hierachain.api.websocket.manager import ws_manager
from hierachain.config.logging import LOGGING_CONFIG
from hierachain.config.settings import (
    CORSConfig,
    Settings,
    _configured_database_url,
    get_settings,
    validate_ledger_runtime,
)
from hierachain.network.network_client import NetworkClient, NetworkClientConfig
from hierachain.security.key_manager import KeyManager
from hierachain.security.verify.api_key_verifier import APIKeyVerifier
from hierachain.serialization import loads_json

logger = logging.getLogger(__name__)

p2p_client: NetworkClient | None = None

EXEMPT_PATHS = {
    "/",
    "/api/ledger/health",
    "/api/ledger/ready",
    "/api/business/health",
    "/api/admin/status",
    "/api/admin/verify-identity",
    "/metrics",
    "/docs",
    "/redoc",
    "/openapi.json",
}


def _load_production_key_manager() -> KeyManager:
    path = os.getenv("HRC_API_KEYS_FILE", "").strip()
    if not path:
        raise RuntimeError("Production authentication requires HRC_API_KEYS_FILE")
    try:
        records = loads_json(Path(path).read_bytes())
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("Cannot load HRC_API_KEYS_FILE") from exc
    if not isinstance(records, dict) or not records:
        raise RuntimeError("HRC_API_KEYS_FILE must contain a nonempty key map")
    expirations: list[int | float | None] = []
    for api_key, details in records.items():
        if not isinstance(details, dict):
            raise RuntimeError("HRC_API_KEYS_FILE contains an invalid key record")
        user_id = details.get("user_id")
        permissions = details.get("permissions")
        expires_at = details.get("expires_at")
        if (
            len(api_key) < 32
            or set(details) - {"user_id", "permissions", "app_details", "created_at", "expires_at"}
            or not isinstance(user_id, str)
            or not user_id.strip()
            or not isinstance(permissions, list)
            or not permissions
            or not all(isinstance(scope, str) and scope for scope in permissions)
            or not isinstance(details.get("app_details", {}), dict)
            or (expires_at is not None and not isinstance(expires_at, (int, float)))
        ):
            raise RuntimeError("HRC_API_KEYS_FILE contains an invalid key record")
        expirations.append(expires_at)
    if not any(expires_at is None or expires_at > time.time() for expires_at in expirations):
        raise RuntimeError("HRC_API_KEYS_FILE contains no active API key")
    settings = get_settings()
    revocation_store = (
        RedisRevocationStore(settings.AUTH_STATE_REDIS_URL)
        if settings.AUTH_STATE_REDIS_URL
        else SQLiteRevocationStore(settings.API_KEY_REVOCATIONS_DB)
    )
    return KeyManager(storage_backend=records, revocation_store=revocation_store)


def _validate_api_runtime(configuration: Settings) -> None:
    validate_ledger_runtime(configuration, configuration.MAINCHAIN_CONSENSUS)
    if configuration.env == "production" and configuration.P2P_ENABLED:
        raise RuntimeError("Production API requires HRC_P2P_ENABLED=false. Peer identity verification is unavailable.")


async def _start_p2p_network_layer(settings: Settings) -> None:
    """Helper to initialize and start the P2P network layer if enabled."""
    global p2p_client
    p2p_config = settings.get_p2p_config()

    if not p2p_config["enabled"]:
        logger.info("P2P network layer is DISABLED")
        return

    from hierachain.security.identity_loader import load_node_identity
    node_identity = load_node_identity()

    transport_secret: bytes | None = None
    transport_public: bytes | None = None
    if node_identity:
        transport_secret = node_identity.transport_secret_key
        transport_public = node_identity.transport_public_key
        logger.info("Loaded transport keys for node identity: %s", node_identity.node_id)
    else:
        logger.warning("No fixed node identity found, will use ephemeral transport keys")

    config = NetworkClientConfig(
        enabled=True,
        node_id=settings.NODE_ID,
        host=p2p_config["host"],
        port=p2p_config["port"],
        seed_nodes=p2p_config["seed_nodes"],
        transport_secret_key=transport_secret,
        transport_public_key=transport_public
    )
    client_instance = NetworkClient(config)
    success = await client_instance.start()
    p2p_client = client_instance
    set_p2p_client(client_instance)
    if success:
        logger.info("P2P network layer STARTED for node %s", settings.NODE_ID)
    else:
        logger.error("Failed to start P2P network layer")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    logger.info("Starting HieraChain API server...")

    settings = get_settings()
    _validate_api_runtime(settings)
    from hierachain.security.identity_loader import require_block_identity

    require_block_identity()
    backend = settings.STORAGE_BACKEND
    if (
        settings.env == "production"
        and backend in {"postgres", "postgresql"}
        and not _configured_database_url()
    ):
        raise RuntimeError(
            "Production PostgreSQL storage requires DATABASE_URL or HRC_DATABASE_URL"
        )

    await ws_manager.start()
    logger.info("WebSocket manager started")

    try:
        await _start_p2p_network_layer(settings)

        if settings.AUTH_ENABLED:
            logger.info("Global API Authentication ENFORCED")
        else:
            logger.warning("Global API Authentication DISABLED")

        _check_cors_config(settings)
        yield
    finally:
        logger.info("Shutting down HieraChain API server...")
        try:
            await ws_manager.stop()
            logger.info("WebSocket manager stopped")
        finally:
            try:
                current_p2p = get_p2p_client()
                if current_p2p:
                    try:
                        await current_p2p.stop()
                    finally:
                        set_p2p_client(None)
                    logger.info("P2P network layer stopped")
            finally:
                await asyncio.to_thread(close_hierarchy_manager)


def _check_cors_config(settings: Settings) -> None:
    if settings.env != "production":
        return

    if settings.CORS_ALLOW_ALL:
        logger.warning(
            "SECURITY: CORS_ALLOW_ALL is True in production. "
            "This allows any origin to access the API. "
            "Set HRC_CORS_ALLOW_ALL=false and configure "
            "HRC_CORS_ORIGINS for production."
        )

    if not settings.CORS_ALLOW_ALL and not settings.CORS_ORIGINS:
        logger.warning(
            "SECURITY: CORS_ALLOW_ALL is False but "
            "CORS_ORIGINS is empty in production. "
            "No cross-origin requests will be allowed. "
            "Set HRC_CORS_ORIGINS to your frontend domains."
        )


def register_exception_handlers(fast_app: FastAPI, settings: Settings) -> None:
    @fast_app.exception_handler(Exception)
    async def global_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
        logger.error(f"Unhandled exception: {exc!s}")
        is_debug = (
            settings.LOG_LEVEL == "DEBUG" and
            settings.env != "production"
        )
        return JSONResponse(
            status_code=500,
            content={
                "error": "Internal server error",
                "message": "An unexpected error occurred",
                "detail": str(exc) if is_debug else "Contact system administrator"
            }
        )

    @fast_app.exception_handler(HTTPException)
    async def http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            headers=exc.headers,
            content={
                "error": "HTTP error",
                "message": exc.detail,
                "status_code": exc.status_code
            }
        )

    @fast_app.exception_handler(RecursionError)
    async def recursion_error_handler(_request: Request, _exc: RecursionError) -> JSONResponse:
        logger.warning("RecursionError detected - possible JSON bomb attempt")
        return JSONResponse(
            status_code=422,
            content={
                "error": "Unprocessable Entity",
                "message": "Input data too complex or deeply nested",
                "status_code": 422
            }
        )


def _register_api_router(fast_app: FastAPI, router: APIRouter, version: str) -> None:
    try:
        fast_app.include_router(router)
        logger.debug(f"API {version} router included successfully")
    except ImportError:
        logger.warning(f"API {version} router not available")


def _register_websocket_router(fast_app: FastAPI) -> None:
    try:
        from hierachain.api.websocket.endpoints import router as ws_router
        fast_app.include_router(ws_router)
        logger.info("WebSocket router registered at /ws")
    except ImportError as exc:
        logger.error("WebSocket router registration FAILED: %s\n%s", exc, traceback.format_exc())


def _register_root_endpoint(fast_app: FastAPI) -> None:
    @fast_app.get("/", response_model=None)
    async def root() -> dict[str, str]:
        return {
            "name": "HieraChain Ledger API",
            "description": "REST API for enterprise blockchain applications",
            "docs_url": "/docs",
        }


def _register_metrics_endpoint(fast_app: FastAPI) -> None:
    try:
        from fastapi import Response
        from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

        @fast_app.get("/metrics", include_in_schema=False)
        async def metrics_endpoint() -> Response:
            return Response(
                content=generate_latest(),
                media_type=CONTENT_TYPE_LATEST,
            )

        logger.info("Prometheus /metrics endpoint registered")
    except ImportError:
        logger.warning(
            "prometheus-client not installed. "
            "Install it with: pip install prometheus-client==0.21.1"
        )


def register_routers(fast_app: FastAPI) -> None:
    _register_api_router(fast_app, ledger_router, "ledger")
    _register_api_router(fast_app, business_router, "business")
    _register_api_router(fast_app, admin_router, "admin")
    _register_websocket_router(fast_app)
    _register_root_endpoint(fast_app)


def _add_cors_middleware(fast_app: FastAPI, cors_config: CORSConfig) -> None:
    """Configure CORS middleware on application instance."""
    fast_app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_config.get("allow_origins", ["*"]),
        allow_credentials=cors_config.get("allow_credentials", False),
        allow_methods=cors_config.get("allow_methods", ["*"]),
        allow_headers=cors_config.get("allow_headers", ["*"]),
    )


def create_app() -> FastAPI:
    from hierachain.config.env_manager import init_env_config

    init_env_config(warn_only=True)
    settings = get_settings()
    if settings.env == "production" and not settings.AUTH_ENABLED:
        raise RuntimeError("Production API authentication cannot be disabled")
    _validate_api_runtime(settings)
    api_config = settings.get_api_config()

    key_manager = _load_production_key_manager() if settings.env == "production" else None
    verifier = (
        APIKeyVerifier(settings.get_auth_config(), key_manager=key_manager)
        if settings.AUTH_ENABLED else None
    )

    async def auth_dependency(connection: HTTPConnection) -> dict[str, object] | None:
        if not settings.AUTH_ENABLED:
            return None
        if connection.url.path in EXEMPT_PATHS:
            return {"user_id": "system", "app_details": {"name": "Exempt"}}
        if verifier is None:
            return None
        return await verifier(connection)

    dependencies = [Depends(auth_dependency)] if settings.AUTH_ENABLED else []

    fast_app = FastAPI(
        title="HieraChain Ledger API",
        description=(
            "REST API for the HieraChain Ledger - "
            "A general-purpose blockchain system "
            "for enterprise applications"
        ),
        version=api_config["version"],
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=lifespan,
        dependencies=dependencies,
    )
    fast_app.state.auth_verifier = verifier

    cors_config = settings.get_cors_config()
    _add_cors_middleware(fast_app, cors_config)

    add_security_headers(fast_app, settings.env in ("dev", "development"))
    add_request_logging(fast_app)
    add_rate_limit(fast_app, settings, EXEMPT_PATHS)
    add_payload_limit(fast_app)

    register_routers(fast_app)

    if getattr(settings, "METRICS_ENABLED", False):
        _register_metrics_endpoint(fast_app)

    register_exception_handlers(fast_app, settings)

    return fast_app


warnings.filterwarnings("ignore", category=UserWarning, module="requests")

_app: FastAPI | None = None


def get_app() -> FastAPI:
    global _app
    if _app is None:
        _app = create_app()
    return _app


def __getattr__(name: str) -> FastAPI:
    if name == "app":
        return get_app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def run_server() -> None:
    import uvloop
    uvloop.install()

    import uvicorn
    settings = get_settings()
    api_config = settings.get_api_config()
    is_debug = settings.LOG_LEVEL == "DEBUG"

    uvicorn.run(
        "hierachain.api.server:app",
        host=api_config["host"],
        port=api_config["port"],
        reload=is_debug,
        workers=1,
        log_level="info" if not is_debug else "debug",
        log_config=LOGGING_CONFIG,
        server_header=False,
        timeout_keep_alive=int(os.getenv("HRC_API_TIMEOUT_KEEP_ALIVE", "15")),
        limit_concurrency=int(os.getenv("HRC_API_LIMIT_CONCURRENCY", "500")),
        headers=[("Server", "HieraChain")],
        proxy_headers=True,
        forwarded_allow_ips=api_config.get("trusted_proxies", "127.0.0.1")
    )


if __name__ == "__main__":
    run_server()
