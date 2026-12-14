"""Regression checks for the implemented P2 input paths."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
import requests
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from hierachain.adapters.database.redis_rate_limiter import RedisRateLimiter
from hierachain.api.middleware import add_rate_limit
from hierachain.config.settings import Settings
from hierachain.core.blockchain import Blockchain
from hierachain.core.utils import sanitize_metadata_for_main_chain
from hierachain.hierarchical.main_chain.base import MainChain
from hierachain.sdk.async_client import HieraChainAsyncClient
from hierachain.sdk.client import HieraChainClient
from hierachain.sdk.exceptions import HieraChainAPIError
from hierachain.sdk.types import CircuitBreaker, CircuitState, HieraChainClientConfig


def test_database_adapter_package_exports_remain_available() -> None:
    from hierachain.adapters.database import PostgresAdapter, SQLBase, SQLiteAdapter

    assert issubclass(PostgresAdapter, SQLBase)
    assert issubclass(SQLiteAdapter, SQLBase)


def test_sdk_sync_exposes_400_without_retry() -> None:
    client = HieraChainClient(HieraChainClientConfig(max_retries=3))
    response = requests.Response()
    response.status_code = 400
    response._content = b'{"detail":"invalid"}'
    client._session = Mock()
    client._session.request.return_value = response

    with pytest.raises(HieraChainAPIError) as exc:
        client.submit_event("chain", {"entity_id": "e"})

    assert exc.value.status_code == 400
    client._session.request.assert_called_once()


def test_sdk_sync_does_not_retry_ambiguous_post_failure() -> None:
    client = HieraChainClient(HieraChainClientConfig(max_retries=3))
    client._session = Mock()
    client._session.request.side_effect = httpx.ConnectError(
        "response lost", request=httpx.Request("POST", "http://test/")
    )

    with pytest.raises(HieraChainAPIError):
        client.submit_event("chain", {"entity_id": "e"})

    client._session.request.assert_called_once()


@pytest.mark.asyncio
async def test_sdk_async_exposes_400_and_does_not_retry_post() -> None:
    client = HieraChainAsyncClient(HieraChainClientConfig(max_retries=3))
    response = Mock(status=400, headers={})
    with pytest.raises(HieraChainAPIError) as exc:
        await client._handle_response(response)
    assert exc.value.status_code == 400

    client._execute_request = AsyncMock(side_effect=asyncio.TimeoutError("response lost"))
    with pytest.raises(HieraChainAPIError):
        await client.submit_event("chain", {"entity_id": "e"})
    client._execute_request.assert_awaited_once()


def test_sdk_half_open_admits_one_concurrent_probe() -> None:
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=0)
    breaker.record_failure()
    with ThreadPoolExecutor(max_workers=16) as executor:
        results = list(executor.map(lambda _: breaker.acquire_request(), range(32)))
    assert results.count(CircuitState.HALF_OPEN) == 1
    assert results.count(None) == 31


def test_invalid_event_never_enters_pending_queue() -> None:
    chain = Blockchain("p2-validation")
    with pytest.raises(ValueError, match="Invalid event structure"):
        chain.add_event({"entity_id": "e", "event": "created", "timestamp": "wrong"})
    assert chain.pending_events == []


def test_main_chain_metadata_sanitizes_nested_lists() -> None:
    metadata = {"summary": [{"safe": 1, "raw_data": "secret"}, [{"internal_data": "secret", "ok": 2}]]}
    assert sanitize_metadata_for_main_chain(metadata) == {"summary": [{"safe": 1}, [{"ok": 2}]]}


def test_main_chain_registration_never_exposes_raw_metadata() -> None:
    chain = MainChain("p2-main")
    metadata = {"summary": [{"safe": 1, "raw_data": "secret"}]}
    assert chain.register_sub_chain("p2-sub", metadata)
    assert chain.get_sub_chain_summary("p2-sub")["metadata"] == {"summary": [{"safe": 1}]}
    details = chain.pending_events[-1]["details"]
    assert isinstance(details, dict) and details["metadata"] == {"summary": [{"safe": 1}]}


@pytest.mark.asyncio
async def test_redis_rate_check_does_not_block_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    entered = threading.Event()
    release = threading.Event()

    def slow_check(_self: RedisRateLimiter, _ip: str) -> tuple[bool, int]:
        entered.set()
        release.wait(timeout=1)
        return True, 1

    monkeypatch.setattr(RedisRateLimiter, "check", slow_check)
    settings = Settings()
    settings.RATE_LIMIT_ENABLED = True
    settings.RATE_LIMIT_BACKEND = "redis"
    settings.RATE_LIMIT_REQUESTS_PER_MINUTE = 2
    settings.REDIS_HOST = "127.0.0.1"
    settings.REDIS_PORT = 1
    settings.REDIS_DB = 0
    settings.TRUSTED_PROXIES = ""
    app = FastAPI()
    add_rate_limit(app, settings, set())

    @app.get("/probe")
    async def probe() -> dict[str, bool]:
        return {"ok": True}

    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        request = asyncio.create_task(client.get("/probe"))
        try:
            assert await asyncio.to_thread(entered.wait, 0.5)
            assert not request.done()
        finally:
            release.set()
        assert (await asyncio.wait_for(request, timeout=1)).status_code == 200






