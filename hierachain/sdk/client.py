"""HieraChain SDK — Synchronous HTTP client (httpx transport)."""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from typing import TypeVar
from urllib.parse import quote

import httpx

from hierachain.config.serialization import JSONObject, JSONValue, dumps_json, require_json_object
from hierachain.hierarchical.federation_records import FederatedCopy, Operation, SignedUseDecision
from hierachain.sdk.async_client import HieraChainAsyncClient  # noqa: F401
from hierachain.sdk.exceptions import (
    CircuitOpenError,
    HieraChainAPIError,
    LockdownError,
    ServiceUnavailableError,
)
from hierachain.sdk.http_core import ResilientCore
from hierachain.sdk.types import (
    ChainStats,
    CircuitBreaker,
    CircuitState,
    EntityTrace,
    EventResult,
    HieraChainClientConfig,
    NodeStatus,
)

_PayloadValue = TypeVar("_PayloadValue")

__all__ = [
    "ChainStats",
    "CircuitBreaker",
    "CircuitOpenError",
    "CircuitState",
    "EntityTrace",
    "EventResult",
    "HieraChainAPIError",
    "HieraChainClient",
    "HieraChainClientConfig",
    "LockdownError",
    "NodeStatus",
    "ServiceUnavailableError",
]


class HieraChainClient:
    """Synchronous client for the HieraChain API (retry + circuit breaker)."""

    def __init__(self, config: HieraChainClientConfig | None = None) -> None:
        self.config: HieraChainClientConfig = config or HieraChainClientConfig()
        self._core: ResilientCore = ResilientCore(self.config)
        self._circuit: CircuitBreaker = self._core.circuit
        self._session: httpx.Client | None = None

    def _get_session(self) -> httpx.Client:
        if self._session is None:
            headers = dict(self.config.headers)
            if self.config.api_key:
                headers["X-API-Key"] = self.config.api_key
            self._session = httpx.Client(headers=headers)
        return self._session

    def _handle_response(self, response: httpx.Response) -> JSONValue:
        return self._core.handle_response(
            response.status_code, response.headers, response.content
        )

    def _execute_request(
        self,
        method: str,
        url: str,
        data: dict[str, _PayloadValue] | None,
        params: Mapping[str, str | int | float] | None,
    ) -> JSONValue:
        client = self._get_session()
        response = client.request(
            method=method,
            url=url,
            content=dumps_json(data).encode("utf-8") if data is not None else None,
            headers=(
                {"Content-Type": client.headers.get("Content-Type", "application/json")}
                if data is not None
                else None
            ),
            params=params,
            timeout=self.config.timeout,
            follow_redirects=(
                method.upper() in {"GET", "HEAD", "OPTIONS"}
                and not client.headers.get("X-API-Key")
            ),
        )
        return self._handle_response(response)

    def _handle_request_error(
        self, error: Exception, attempt: int, retries: int, probe: bool
    ) -> None:
        delay = self._core.on_error(error, attempt, retries, probe)
        time.sleep(delay)

    def _request(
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
                result = self._execute_request(method, url, data, params)
                self._core.record_success(probe)
                return result
            except (HieraChainAPIError, httpx.RequestError, json.JSONDecodeError) as error:
                self._handle_request_error(error, attempt, retries, probe)
            except Exception:
                if probe:
                    self._core.release_probe()
                raise
        raise HieraChainAPIError(f"Request failed after {retries} retries")

    def authorize_federated_copy(
        self, copy: FederatedCopy, operation: Operation, encrypted_artifact: bytes, issuer_public_key: str,
    ) -> SignedUseDecision:
        grant_id, request = copy.prepare_use(operation, encrypted_artifact, issuer_public_key)
        result = self._request(
            "POST", f"/api/business/federation/grants/{grant_id}/authorize", data=request.model_dump(mode="json"),
        )
        decision = SignedUseDecision.model_validate(result)
        copy.verify_use(decision, request, issuer_public_key)
        return decision

    def submit_event(self, chain_name: str, event_data: dict[str, _PayloadValue]) -> EventResult:
        response = self._request("POST", f"/api/ledger/chains/{chain_name}/events", data=event_data)
        return EventResult.from_response(response)

    def upload_payload(
        self, chain_name: str, details: Mapping[str, object], metadata: Mapping[str, object] | None = None,
    ) -> JSONObject:
        body: dict[str, object] = {"details": details}
        if metadata:
            body["metadata"] = metadata
        return require_json_object(
            self._request("POST", f"/api/ledger/chains/{chain_name}/payloads", data=body)
        )

    def get_block(
        self, chain_name: str, index_or_hash: str | int, resolve_cid: bool = False
    ) -> JSONObject:
        params = {"resolve_cid": str(resolve_cid).lower()}
        url = f"/api/ledger/chains/{chain_name}/blocks/{index_or_hash}"
        return require_json_object(self._request("GET", url, params=params))

    def get_node_status(self) -> NodeStatus:
        return NodeStatus.from_response(self._request("GET", "/api/admin/status"))

    def get_chain_stats(self, chain_name: str) -> ChainStats:
        return ChainStats.from_response(
            self._request("GET", f"/api/ledger/chains/{chain_name}/stats"), chain_name
        )

    def submit_proof(self, chain_name: str) -> JSONObject:
        return require_json_object(
            self._request("POST", f"/api/ledger/chains/{chain_name}/submit-proof")
        )

    def trace_entity(
        self, entity_id: str, chain_name: str | None = None, resolve_cid: bool = False
    ) -> EntityTrace:
        params: dict[str, str] = {"resolve_cid": str(resolve_cid).lower()}
        if chain_name:
            params["chain_name"] = chain_name
        url = f"/api/ledger/entities/{quote(entity_id, safe='')}/trace"
        return EntityTrace.from_response(self._request("GET", url, params=params), entity_id)

    def health_check(self) -> bool:
        try:
            response = self._request("GET", "/api/ledger/health")
            return isinstance(response, dict) and response.get("status") == "healthy"
        except (HieraChainAPIError, CircuitOpenError):
            return False

    def close(self) -> None:
        if self._session:
            self._session.close()
            self._session = None

    def __enter__(self) -> HieraChainClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()
