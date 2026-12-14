"""
Middleware for HieraChain API server.

Provides rate limiting, security headers, payload size limiting,
and request logging.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from _thread import LockType
from typing import TYPE_CHECKING

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.middleware.base import RequestResponseEndpoint
from starlette.types import Message

from hierachain.adapters.database.redis_rate_limiter import (
    RateLimiterBackendError,
    RedisRateLimiter,
)
from hierachain.security.security_utils import trusted_client_ip
from hierachain.security.verify.api_key_verifier import record_rate_rejection

if TYPE_CHECKING:
    from hierachain.config.settings import Settings

logger = logging.getLogger(__name__)


def _get_csp_for_docs(is_dev: bool) -> str:
    if is_dev:
        return (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "img-src 'self' data: https://fastapi.tiangolo.com"
        )
    return "default-src 'self'; script-src 'self'; style-src 'self'"


def _get_csp_for_api() -> str:
    return "default-src 'none'; frame-ancestors 'none'"


def _is_docs_path(path: str) -> bool:
    return path in ("/docs", "/redoc", "/openapi.json")


def add_security_headers(fast_app: FastAPI, is_dev: bool) -> None:
    @fast_app.middleware("http")
    async def security_headers_middleware(request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)

        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Cache-Control"] = (
            "no-store, no-cache, must-revalidate, private"
        )
        response.headers["Pragma"] = "no-cache"

        if "server" in response.headers:
            del response.headers["server"]

        path = request.url.path
        if _is_docs_path(path):
            response.headers["Content-Security-Policy"] = _get_csp_for_docs(is_dev)
        else:
            response.headers["Content-Security-Policy"] = _get_csp_for_api()

        return response


def add_payload_limit(fast_app: FastAPI) -> None:
    @fast_app.middleware("http")
    async def limit_upload_size(request: Request, call_next: RequestResponseEndpoint) -> Response:
        max_size = 1 * 1024 * 1024

        if request.method in ("POST", "PUT", "PATCH"):
            content_length_header = request.headers.get("content-length")
            if content_length_header:
                try:
                    content_length = int(content_length_header)
                    if content_length > max_size:
                        return JSONResponse(
                            status_code=413,
                            content={
                                "error": "Payload Too Large",
                                "message": f"Request body too large. Limit is {max_size} bytes",
                                "status_code": 413
                            }
                        )
                except ValueError:
                    pass
            else:
                chunks = []
                bytes_read: int = 0
                async for chunk in request.stream():
                    bytes_read += len(chunk)
                    if bytes_read > max_size:
                        return JSONResponse(
                            status_code=413,
                            content={
                                "error": "Payload Too Large",
                                "message": f"Request body too large. Limit is {max_size} bytes",
                                "status_code": 413
                            }
                        )
                    chunks.append(chunk)
                full_body = b"".join(chunks)
                async def receive() -> Message:
                    return {"type": "http.request", "body": full_body, "more_body": False}
                request._receive = receive

        return await call_next(request)


class RateLimiter:
    def __init__(self, requests_per_minute: int) -> None:
        self.store: dict[str, tuple[int, int]] = {}
        self.limit: int = requests_per_minute
        self._lock: LockType = threading.Lock()
        self._last_cleanup: int = int(time.time())

    def _cleanup_expired(self, now: int) -> None:
        """Periodic batch cleanup of expired IP records to keep memory bounded."""
        if now - self._last_cleanup > 60:
            self._last_cleanup = now
            expired = [k for k, v in self.store.items() if now - v[0] > 60]
            for k in expired:
                self.store.pop(k, None)

    def is_allowed(self, ip: str) -> bool:
        now = int(time.time())
        with self._lock:
            self._cleanup_expired(now)
            start, count = self.store.get(ip, (now, 0))

            if now - start > 60:
                self.store[ip] = (now, 1)
                return True

            if count >= self.limit:
                return False

            self.store[ip] = (start, count + 1)
            return True

    def remaining(self, ip: str) -> int:
        now = int(time.time())
        with self._lock:
            start, count = self.store.get(ip, (now, 0))
            if now - start > 60:
                return self.limit
            return max(0, self.limit - count)


def add_rate_limit(fast_app: FastAPI, settings: Settings, exempt_paths: set[str]) -> None:
    if not settings.RATE_LIMIT_ENABLED:
        return

    rpm = settings.RATE_LIMIT_REQUESTS_PER_MINUTE
    backend = getattr(settings, "RATE_LIMIT_BACKEND", "memory")

    if backend == "redis":
        limiter: RateLimiter | RedisRateLimiter = RedisRateLimiter(
            rpm,
            host=settings.REDIS_HOST,
            port=settings.REDIS_PORT,
            db=settings.REDIS_DB,
        )
        logger.info("Rate limiter: Redis backend (%d rpm)", rpm)
    else:
        limiter = RateLimiter(rpm)
        logger.info("Rate limiter: in-memory backend (%d rpm)", rpm)

    @fast_app.middleware("http")
    async def rate_limit_middleware(request: Request, call_next: RequestResponseEndpoint) -> Response:
        if request.url.path in exempt_paths:
            return await call_next(request)

        client = request.client
        client_ip = trusted_client_ip(
            client.host if client is not None else None,
            request.headers.get("x-forwarded-for"),
            getattr(settings, "TRUSTED_PROXIES", "127.0.0.1"),
        )

        if isinstance(limiter, RedisRateLimiter):
            try:
                allowed, remaining = await asyncio.to_thread(limiter.check, client_ip)
            except RateLimiterBackendError:
                return JSONResponse(
                    status_code=503,
                    content={
                        "error": "Service Unavailable",
                        "message": "Rate limiter unavailable. Please try again later.",
                        "status_code": 503,
                    },
                )
        else:
            allowed = limiter.is_allowed(client_ip)
            remaining = limiter.remaining(client_ip)

        if not allowed:
            record_rate_rejection()
            return JSONResponse(
                status_code=429,
                headers={
                    "Retry-After": "60",
                    "X-RateLimit-Limit": str(rpm),
                    "X-RateLimit-Remaining": str(remaining),
                },
                content={
                    "error": "Too Many Requests",
                    "message": "Rate limit exceeded. Please try again later.",
                    "status_code": 429,
                },
            )

        response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(rpm)
        response.headers["X-RateLimit-Remaining"] = str(remaining)
        return response


def add_request_logging(fast_app: FastAPI) -> None:
    @fast_app.middleware("http")
    async def request_logging_middleware(request: Request, call_next: RequestResponseEndpoint) -> Response:
        request_id = uuid.uuid4().hex
        start = time.perf_counter()

        response = await call_next(request)

        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        response.headers["X-Request-ID"] = request_id

        logger.info(
            "%s %s -> %s (%.2f ms) [%s]",
            request.method,
            request.url.path,
            response.status_code,
            latency_ms,
            request_id,
            extra={"request_id": request_id},
        )
        return response
