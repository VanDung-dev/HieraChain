"""HieraChain SDK — Asynchronous HTTP client (aiohttp transport)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from typing import TypeVar
from urllib.parse import quote

import aiohttp

from hierachain.config.serialization import JSONObject, JSONValue, dumps_json, require_json_object
from hierachain.hierarchical.federation_records import FederatedCopy, Operation, SignedUseDecision
from hierachain.sdk.exceptions import CircuitOpenError, HieraChainAPIError
from hierachain.sdk.http_core import ResilientCore
from hierachain.sdk.types import (
    ChainStats,
    CircuitBreaker,
    EntityTrace,
    EventResult,
    HieraChainClientConfig,
    NodeStatus,
)

_PayloadValue = TypeVar("_PayloadValue")


class HieraChainAsyncClient:
    """Asynchronous client for the HieraChain API (retry + circuit breaker)."""

    def __init__(self, config: HieraChainClientConfig | None = None) -> None:
        self.config: HieraChainClientConfig = config or HieraChainClientConfig()
        self._core: ResilientCore = ResilientCore(self.config)
        self._circuit: CircuitBreaker = self._core.circuit
        self._session: aiohttp.ClientSession | None = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None:
            headers = dict(self.config.headers)
            if self.config.api_key:
                headers["X-API-Key"] = self.config.api_key
            self._session = aiohttp.ClientSession(headers=headers)
        return self._session

    async def _handle_response(self, response: aiohttp.ClientResponse) -> JSONValue:
        # Error/lockdown/empty responses are classified without reading the body.
        if response.status >= 400 or response.headers.get("X-Lockdown-Mode") == "true":
            body: bytes = b""
        elif response.status == 204:
            body = b""
        else:
            body = await response.read()
        return self._core.handle_response(response.status, response.headers, body)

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
                if data is not None
                else None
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
        self, error: Exception, attempt: int, retries: int, probe: bool
    ) -> None:
        delay = self._core.on_error(error, attempt, retries, probe)
        await asyncio.sleep(delay)

    async def _request(
        self,
        method: str,
        endpoint: str,
        data: dict[str, _PayloadValue] | None = None,
        params: Mapping[str, str | int | float] | None = None,
    ) -> JSONValue:
        probe = self._core.check_circuit_breaker()
        url = f"{self.config.base_url}{endpoint}"
        retries = self._core.retries_for(method, probe)
        for attempt in range(retries + 1):
            self._core.ensure_retry_allowed(attempt)
            try:
                result = await self._execute_request(method, url, data, params)
                self._core.record_success(probe)
                return result
            except asyncio.CancelledError:
                if probe:
                    self._core.release_probe()
                raise
            except (HieraChainAPIError, aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError) as error:
                await self._handle_request_error(error, attempt, retries, probe)
            except Exception:
                if probe:
                    self._core.release_probe()
                raise
        raise HieraChainAPIError(f"Request failed after {retries} retries")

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
        response = await self._request("POST", f"/api/ledger/chains/{chain_name}/events", data=event_data)
        return EventResult.from_response(response)

    async def upload_payload(
        self, chain_name: str, details: Mapping[str, object], metadata: Mapping[str, object] | None = None,
    ) -> JSONObject:
        body: dict[str, object] = {"details": details}
        if metadata:
            body["metadata"] = metadata
        return require_json_object(
            await self._request("POST", f"/api/ledger/chains/{chain_name}/payloads", data=body)
        )

    async def get_block(
        self, chain_name: str, index_or_hash: str | int, resolve_cid: bool = False
    ) -> JSONObject:
        params = {"resolve_cid": str(resolve_cid).lower()}
        url = f"/api/ledger/chains/{chain_name}/blocks/{index_or_hash}"
        return require_json_object(await self._request("GET", url, params=params))

    async def get_node_status(self) -> NodeStatus:
        return NodeStatus.from_response(await self._request("GET", "/api/admin/status"))

    async def get_chain_stats(self, chain_name: str) -> ChainStats:
        return ChainStats.from_response(
            await self._request("GET", f"/api/ledger/chains/{chain_name}/stats"), chain_name
        )

    async def submit_proof(self, chain_name: str) -> JSONObject:
        return require_json_object(
            await self._request("POST", f"/api/ledger/chains/{chain_name}/submit-proof")
        )

    async def trace_entity(
        self, entity_id: str, chain_name: str | None = None, resolve_cid: bool = False
    ) -> EntityTrace:
        params: dict[str, str] = {"resolve_cid": str(resolve_cid).lower()}
        if chain_name:
            params["chain_name"] = chain_name
        url = f"/api/ledger/entities/{quote(entity_id, safe='')}/trace"
        return EntityTrace.from_response(
            await self._request("GET", url, params=params), entity_id
        )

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
