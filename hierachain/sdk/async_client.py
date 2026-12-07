"""
HieraChain SDK — Asynchronous HTTP client.

Provides a resilient async client with automatic retry, exponential
backoff, circuit breaker pattern, and aiohttp transport.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping
from http import HTTPStatus
from typing import TypeVar, cast
from urllib.parse import quote

import aiohttp

from hierachain.hierarchical.federation_records import FederatedCopy, Operation, SignedUseDecision
from hierachain.sdk.exceptions import (
    CircuitOpenError,
    HieraChainAPIError,
    LockdownError,
    ServiceUnavailableError,
)
from hierachain.sdk.types import (
    ChainStats,
    CircuitBreaker,
    CircuitState,
    EntityTrace,
    EventResult,
    HieraChainClientConfig,
    NodeStatus,
)
from hierachain.serialization import JSONObject, JSONValue, dumps_json, loads_json, require_json_object

logger = logging.getLogger(__name__)
_PayloadValue = TypeVar("_PayloadValue")


class HieraChainAsyncClient:
    """
    Asynchronous client for HieraChain API.

    Same features as HieraChainClient but with async/await support.

    Example:
        async with HieraChainAsyncClient(config) as client:
            result = await client.submit_event("supply_chain", {"type": "quality_check"})
            status = await client.get_node_status()
    """

    def __init__(self, config: HieraChainClientConfig | None = None) -> None:
        self.config: HieraChainClientConfig = config or HieraChainClientConfig()
        self._circuit: CircuitBreaker = CircuitBreaker(
            failure_threshold=self.config.circuit_failure_threshold,
            recovery_timeout=self.config.circuit_recovery_timeout,
        )
        self._session: aiohttp.ClientSession | None = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None:
            headers = dict(self.config.headers)
            if self.config.api_key:
                headers["X-API-Key"] = self.config.api_key
            self._session = aiohttp.ClientSession(headers=headers)
        if self._session is None:
            raise RuntimeError("Failed to initialize aiohttp ClientSession")
        return self._session

    def _calculate_delay(self, attempt: int) -> float:
        delay = self.config.initial_delay * (self.config.backoff_multiplier ** attempt)
        return min(delay, self.config.max_delay)

    def _check_circuit_breaker(self) -> bool:
        state = self._circuit.acquire_request()
        if state is None:
            raise CircuitOpenError(
                f"Circuit breaker is open. Retry after "
                f"{self.config.circuit_recovery_timeout}s"
            )
        return state == CircuitState.HALF_OPEN

    async def _handle_response(self, response: aiohttp.ClientResponse) -> JSONValue:
        if response.headers.get("X-Lockdown-Mode") == "true":
            raise LockdownError("Node is in lockdown mode", 503)

        if response.status == HTTPStatus.SERVICE_UNAVAILABLE:
            raise ServiceUnavailableError("Service unavailable", 503)

        if not 200 <= response.status < 300:
            raise HieraChainAPIError(f"HTTP {response.status}", status_code=response.status)

        return {} if response.status == HTTPStatus.NO_CONTENT else cast(JSONValue, await response.json(loads=loads_json))

    async def _execute_request(
        self,
        method: str,
        url: str,
        data: dict[str, _PayloadValue] | None,
        params: Mapping[str, str | int | float] | None,
    ) -> JSONValue:
        session = await self._get_session()
        async with session.request(
            method=method,
            url=url,
            data=dumps_json(data).encode("utf-8") if data is not None else None,
            headers=(
                {"Content-Type": session.headers.get("Content-Type", "application/json")}
                if data is not None else None
            ),
            params=params,
            timeout=aiohttp.ClientTimeout(total=self.config.timeout),
            allow_redirects=(
                method.upper() in {"GET", "HEAD", "OPTIONS"}
                and not session.headers.get("X-API-Key")
            ),
        ) as response:
            return await self._handle_response(response)

    async def _handle_request_error(
        self, e: Exception, attempt: int, retries: int, probe: bool
    ) -> None:
        if (
            isinstance(e, HieraChainAPIError)
            and e.status_code is not None
            and e.status_code < 500
        ):
            if probe:
                self._circuit.release_probe()
            raise e

        self._circuit.record_failure(probe=probe)
        if attempt >= retries or self._circuit.state == CircuitState.OPEN:
            if isinstance(e, HieraChainAPIError):
                raise e
            raise HieraChainAPIError(str(e)) from e
        delay = self._calculate_delay(attempt)
        logger.warning(
            "Request failed (%s: %s), retry %d/%d in %.1fs",
            type(e).__name__, e,
            attempt + 1, retries, delay
        )
        await asyncio.sleep(delay)

    async def _request(
        self,
        method: str,
        endpoint: str,
        data: dict[str, _PayloadValue] | None = None,
        params: Mapping[str, str | int | float] | None = None,
    ) -> JSONValue:
        probe = self._check_circuit_breaker()
        url = f"{self.config.base_url}{endpoint}"
        retries = (
            self.config.max_retries
            if method.upper() in {"GET", "HEAD", "OPTIONS"} and not probe
            else 0
        )
        for attempt in range(retries + 1):
            if attempt and self._circuit.state != CircuitState.CLOSED:
                raise CircuitOpenError("Circuit breaker opened during retry")
            try:
                result = await self._execute_request(method, url, data, params)
                self._circuit.record_success(probe=probe)
                return result
            except asyncio.CancelledError:
                if probe:
                    self._circuit.release_probe()
                raise
            except (HieraChainAPIError, aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError) as e:
                await self._handle_request_error(e, attempt, retries, probe)
            except Exception:
                if probe:
                    self._circuit.release_probe()
                raise
        raise HieraChainAPIError(
            f"Request failed after {retries} retries"
        )

    async def authorize_federated_copy(
        self, copy: FederatedCopy, operation: Operation, encrypted_artifact: bytes, issuer_public_key: str,
    ) -> SignedUseDecision:
        grant_id, request = copy.prepare_use(operation, encrypted_artifact, issuer_public_key)
        result = await self._request(
            "POST", f"/api/business/federation/grants/{grant_id}/authorize", data=request.model_dump(mode="json"),
        )
        decision = SignedUseDecision.model_validate(result)
        copy.verify_use(decision, request, issuer_public_key)
        return decision

    async def submit_event(self, chain_name: str, event_data: dict[str, _PayloadValue]) -> EventResult:
        url = f"/api/ledger/chains/{chain_name}/events"
        response = await self._request("POST", url, data=event_data)
        return EventResult.from_response(response)

    async def get_block(
        self,
        chain_name: str,
        index_or_hash: str | int,
        resolve_cid: bool = False
    ) -> JSONObject:
        params = {"resolve_cid": str(resolve_cid).lower()}
        url = f"/api/ledger/chains/{chain_name}/blocks/{index_or_hash}"
        return require_json_object(await self._request("GET", url, params=params))

    async def get_node_status(self) -> NodeStatus:
        response = await self._request("GET", "/api/admin/status")
        return NodeStatus.from_response(response)

    async def get_chain_stats(self, chain_name: str) -> ChainStats:
        response = await self._request("GET", f"/api/ledger/chains/{chain_name}/stats")
        return ChainStats.from_response(response, chain_name)

    async def submit_proof(self, chain_name: str) -> JSONObject:
        return require_json_object(await self._request("POST", f"/api/ledger/chains/{chain_name}/submit-proof"))

    async def trace_entity(
        self,
        entity_id: str,
        chain_name: str | None = None,
        resolve_cid: bool = False
    ) -> EntityTrace:
        params = {"resolve_cid": str(resolve_cid).lower()}
        if chain_name:
            params["chain_name"] = chain_name
        url = f"/api/ledger/entities/{quote(entity_id, safe='')}/trace"
        response = await self._request("GET", url, params=params)
        return EntityTrace.from_response(response, entity_id)

    async def health_check(self) -> bool:
        try:
            response = await self._request("GET", "/api/ledger/health")
            return isinstance(response, dict) and response.get("status") == "healthy"
        except (HieraChainAPIError, CircuitOpenError):
            return False

    async def close(self) -> None:
        if self._session:
            await self._session.close()
            self._session = None

    async def __aenter__(self) -> HieraChainAsyncClient:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()
