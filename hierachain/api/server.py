"""
FastAPI server for HieraChain Ledger

This module implements the REST API server for the HieraChain Ledger
The Ledger implements a hierarchical structure where the Main Chain
only stores proofs from Sub-Chains.

The server uses FastAPI for high performance and includes proper
error handling, CORS support, and comprehensive logging.
"""

import asyncio
import ipaddress
import json
import logging
import os
import time
import traceback
import warnings
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from prometheus_client import Gauge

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
from hierachain.api.internal import anchor_router
from hierachain.api.internal import router as internal_router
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
from hierachain.config.serialization import loads_json
from hierachain.config.settings import (
    CORSConfig,
    Settings,
    _configured_database_url,
    get_settings,
    validate_ledger_runtime,
)
from hierachain.security.key_manager import KeyManager
from hierachain.security.verify.api_key_verifier import APIKeyVerifier, require_admin_access

logger = logging.getLogger(__name__)

EXEMPT_PATHS = {
    "/",
    "/api/ledger/health",
    "/api/ledger/ready",
    "/api/business/health",
    "/api/admin/verify-identity",
    "/internal/pof/endorse",
    "/internal/pof/append",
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
    if os.stat(path).st_mode & 0o077:
        raise RuntimeError("HRC_API_KEYS_FILE must be owner-only (0600)")
    settings = get_settings()
    revocation_store = (
        RedisRevocationStore(settings.AUTH_STATE_REDIS_URL)
        if settings.AUTH_STATE_REDIS_URL
        else SQLiteRevocationStore(settings.API_KEY_REVOCATIONS_DB)
    )
    return KeyManager(storage_backend=records, revocation_store=revocation_store)


def _is_loopback_host(host: str) -> bool:
    if host.strip().lower() in {"localhost", ".localhost"} or host.strip().lower().endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host.strip()).is_loopback
    except ValueError:
        return False


def _validate_api_runtime(configuration: Settings) -> None:
    validate_ledger_runtime(configuration, configuration.MAINCHAIN_CONSENSUS)
    if not _is_loopback_host(configuration.API_HOST) and not configuration.AUTH_ENABLED:
        raise RuntimeError(
            "Refusing to bind a non-loopback API host with authentication disabled; "
            "set HRC_AUTH_ENABLED=true or bind HRC_API_HOST to a loopback address"
        )
    if configuration.env == "production" and configuration.CORS_ALLOW_ALL:
        raise RuntimeError(
            "Production API requires HRC_CORS_ALLOW_ALL=false with explicit HRC_CORS_ORIGINS"
        )
    if configuration.env == "production" and configuration.API_KEY_LOCATION == "query":
        raise RuntimeError(
            "Production API forbids API keys via query string; use HRC_API_KEY_LOCATION=header"
        )
    if configuration.env == "production" and "*" in configuration.CORS_ORIGINS:
        raise RuntimeError(
            "Production API forbids wildcard CORS origins; set explicit HRC_CORS_ORIGINS"
        )
    if configuration.env == "production":
        env_file = Path(os.getenv("HRC_ENV_FILE", ".env"))
        if env_file.exists() and env_file.stat().st_mode & 0o077:
            raise RuntimeError("Production .env file must be owner-only (0600)")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    logger.info("Starting HieraChain API server...")

    settings = get_settings()
    _validate_api_runtime(settings)
    from hierachain.core.identity_loader import require_block_identity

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
            await asyncio.to_thread(close_hierarchy_manager)


def _check_cors_config(settings: Settings) -> None:
    if settings.env != "production":
        return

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


_PROMETHEUS_GAUGES: dict[str, "Gauge"] | None = None


def _collect_business_metrics(manager: object) -> list[tuple[str, dict[str, str], float]]:
    import shutil
    from pathlib import Path as _Path

    from hierachain.consensus.ordering.types import OrderingStatus
    from hierachain.security.verify.api_key_verifier import get_security_counters

    series: list[tuple[str, dict[str, str], float]] = []
    counters = get_security_counters()
    series.append(("hierachain_auth_failures_total", {}, float(counters["auth_failures"])))
    series.append(("hierachain_rate_rejections_total", {}, float(counters["rate_rejections"])))
    try:
        series.append(("hierachain_disk_free_bytes", {}, float(shutil.disk_usage(".").free)))
    except OSError:
        pass
    registry = getattr(ws_manager, "_registry", None)
    ws_count = getattr(registry, "count", None)
    if isinstance(ws_count, int):
        series.append(("hierachain_ws_connections", {}, float(ws_count)))

    get_all = getattr(manager, "get_all_sub_chains", None)
    sub_chains = get_all() if callable(get_all) else {}
    if isinstance(sub_chains, dict):
        for chain_name, chain in sub_chains.items():
            ordering = getattr(chain, "ordering_service", None)
            active = 1.0 if getattr(ordering, "status", None) == OrderingStatus.ACTIVE else 0.0
            series.append(("hierachain_ordering_active", {"chain": str(chain_name)}, active))
            pool = getattr(ordering, "event_pool", None)
            pending = pool.qsize() if pool is not None and hasattr(pool, "qsize") else 0
            series.append(
                ("hierachain_event_pool_pending", {"chain": str(chain_name)}, float(pending))
            )
            blocks_created = getattr(ordering, "blocks_created", None)
            if isinstance(blocks_created, int):
                series.append(
                    ("hierachain_blocks_created", {"chain": str(chain_name)}, float(blocks_created))
                )
            journal = getattr(ordering, "journal", None)
            series.append(
                (
                    "hierachain_journal_poisoned", {"chain": str(chain_name)},
                    1.0 if getattr(journal, "_write_poisoned", False) else 0.0,
                )
            )
            storage_path = getattr(journal, "storage_path", None)
            if storage_path is not None:
                journal_bytes: int = 0
                for journal_file in _Path(storage_path).glob("*"):
                    try:
                        if journal_file.is_file():
                            journal_bytes += journal_file.stat().st_size
                    except OSError:
                        continue
                series.append(
                    ("hierachain_journal_bytes", {"chain": str(chain_name)}, float(journal_bytes))
                )
    return series


def _register_metrics_endpoint(fast_app: FastAPI) -> None:
    from fastapi import Response

    from hierachain.api.ledger.depds import get_hierarchy_manager

    @fast_app.get(
        "/metrics", include_in_schema=False,
        dependencies=[Depends(require_admin_access)],
    )
    async def metrics_endpoint(
        manager: object = Depends(get_hierarchy_manager),
    ) -> Response:
        series = _collect_business_metrics(manager)
        try:
            from prometheus_client import CONTENT_TYPE_LATEST, Gauge, generate_latest

            global _PROMETHEUS_GAUGES
            if _PROMETHEUS_GAUGES is None:
                _PROMETHEUS_GAUGES = {
                    "hierachain_ordering_active": Gauge(
                        "hierachain_ordering_active", "Ordering ACTIVE per chain",
                        ["chain"],
                    ),
                    "hierachain_event_pool_pending": Gauge(
                        "hierachain_event_pool_pending", "Pending events per chain", ["chain"],
                    ),
                    "hierachain_blocks_created": Gauge(
                        "hierachain_blocks_created", "Blocks created per chain", ["chain"],
                    ),
                    "hierachain_journal_bytes": Gauge(
                        "hierachain_journal_bytes", "Journal bytes per chain", ["chain"],
                    ),
                    "hierachain_journal_poisoned": Gauge(
                        "hierachain_journal_poisoned", "Journal poisoned per chain", ["chain"],
                    ),
                    "hierachain_disk_free_bytes": Gauge(
                        "hierachain_disk_free_bytes", "Free disk bytes"
                    ),
                    "hierachain_ws_connections": Gauge(
                        "hierachain_ws_connections", "Active WebSocket connections"
                    ),
                    "hierachain_auth_failures_total": Gauge(
                        "hierachain_auth_failures_total", "Authentication failures"
                    ),
                    "hierachain_rate_rejections_total": Gauge(
                        "hierachain_rate_rejections_total", "Rate-limit rejections"
                    ),
                }
            for name, labels, value in series:
                gauge = _PROMETHEUS_GAUGES[name]
                if labels:
                    gauge.labels(**labels).set(value)
                else:
                    gauge.set(value)
            return Response(
                content=generate_latest(),
                media_type=CONTENT_TYPE_LATEST,
            )
        except ImportError:
            quote = chr(34)
            lines = []
            for name, labels, value in series:
                if labels:
                    rendered = ",".join(
                        f"{key}={quote}{label}{quote}" for key, label in labels.items()
                    )
                    lines.append(f"{name}{{{rendered}}} {value:g}")
                else:
                    lines.append(f"{name} {value:g}")
            return Response(
                content="\n".join(lines) + "\n",
                media_type="text/plain; version=0.0.4",
            )

    logger.info("Prometheus /metrics endpoint registered")


def register_routers(fast_app: FastAPI) -> None:
    _register_api_router(fast_app, ledger_router, "ledger")
    _register_api_router(fast_app, business_router, "business")
    _register_api_router(fast_app, admin_router, "admin")
    _register_api_router(fast_app, internal_router, "internal")
    _register_api_router(fast_app, anchor_router, "remote-mainchain")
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
        docs_url=None if settings.env == "production" else "/docs",
        redoc_url=None if settings.env == "production" else "/redoc",
        openapi_url=None if settings.env == "production" else "/openapi.json",
        lifespan=lifespan,
        dependencies=dependencies,
    )
    fast_app.state.auth_verifier = verifier

    cors_config = settings.get_cors_config()
    _add_cors_middleware(fast_app, cors_config)

    add_security_headers(fast_app, settings.env in ("dev", "development"))
    add_request_logging(fast_app)
    add_rate_limit(
        fast_app, settings, EXEMPT_PATHS - {"/internal/pof/endorse", "/internal/pof/append"}
    )
    add_payload_limit(fast_app)

    register_routers(fast_app)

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


def _logging_config_for(configuration: Settings) -> dict[str, object]:
    import copy

    config = copy.deepcopy(LOGGING_CONFIG)
    loggers = config.get("loggers")
    if isinstance(loggers, dict):
        for name in ("hierachain", "uvicorn", "uvicorn.access"):
            logger_config = loggers.get(name)
            if isinstance(logger_config, dict):
                logger_config["level"] = configuration.LOG_LEVEL
    return config


def run_server() -> None:
    import uvloop
    uvloop.install()

    import uvicorn
    settings = get_settings()
    api_config = settings.get_api_config()
    is_debug = settings.LOG_LEVEL == "DEBUG"

    ssl_certfile = os.getenv("HRC_API_SSL_CERTFILE", "").strip()
    ssl_keyfile = os.getenv("HRC_API_SSL_KEYFILE", "").strip()
    uvicorn.run(
        "hierachain.api.server:app",
        host=api_config["host"],
        port=api_config["port"],
        reload=is_debug,
        workers=1,
        log_level=settings.LOG_LEVEL.lower(),
        log_config=_logging_config_for(settings),
        server_header=False,
        timeout_graceful_shutdown=30,
        timeout_keep_alive=int(os.getenv("HRC_API_TIMEOUT_KEEP_ALIVE", "15")),
        limit_concurrency=int(os.getenv("HRC_API_LIMIT_CONCURRENCY", "500")),
        headers=[("Server", "HieraChain")],
        proxy_headers=True,
        ssl_certfile=ssl_certfile or None,
        ssl_keyfile=ssl_keyfile or None,
        forwarded_allow_ips=api_config.get("trusted_proxies", "127.0.0.1")
    )


if __name__ == "__main__":
    run_server()
