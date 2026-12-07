"""
HieraChain SDK — Synchronous HTTP client.

Provides a resilient sync client with automatic retry, exponential
backoff, and circuit breaker pattern.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from http import HTTPStatus
from typing import TypeVar
from urllib.parse import quote

import requests

from hierachain.hierarchical.federation_records import FederatedCopy, Operation, SignedUseDecision

# Backward-compat re-export — docs reference this symbol from client.py
from hierachain.sdk.async_client import HieraChainAsyncClient  # noqa: F401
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
    """
    Synchronous client for HieraChain API.

    Features:
    - Automatic retry with exponential backoff
    - Circuit breaker for fail-fast
    - Handles 503 and lockdown responses

    Example:
        client = HieraChainClient(config)
        result = client.submit_event("supply_chain", {"type": "quality_check", "entity_id": "P-1"})
        status = client.get_node_status()
    """

    def __init__(self, config: HieraChainClientConfig | None = None) -> None:
        self.config: HieraChainClientConfig = config or HieraChainClientConfig()
        self._circuit: CircuitBreaker = CircuitBreaker(
            failure_threshold=self.config.circuit_failure_threshold,
            recovery_timeout=self.config.circuit_recovery_timeout,
        )
        self._session: requests.Session | None = None

    def _get_session(self) -> requests.Session:
        if self._session is None:
            try:
                session = requests.Session()
                session.headers.update(self.config.headers)
                if self.config.api_key:
                    session.headers["X-API-Key"] = self.config.api_key
                self._session = session
            except ImportError:
                raise ImportError("requests library required: pip install requests")
        if self._session is None:
            raise RuntimeError("Failed to initialize requests Session")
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

    def _handle_response(self, response: requests.Response) -> JSONValue:
        if response.headers.get("X-Lockdown-Mode") == "true":
            raise LockdownError("Node is in lockdown mode", status_code=503)

        status_code = response.status_code
        if status_code is None:
            raise HieraChainAPIError("Response has no HTTP status code")
        if status_code == HTTPStatus.SERVICE_UNAVAILABLE:
            raise ServiceUnavailableError("Service unavailable (503)", status_code=503)

        if not 200 <= status_code < 300:
            raise HieraChainAPIError(
                f"HTTP {response.status_code}", status_code=response.status_code
            )

        return {} if response.status_code == HTTPStatus.NO_CONTENT else loads_json(response.content)

    def _execute_request(
        self,
        method: str,
        url: str,
        data: dict[str, _PayloadValue] | None,
        params: Mapping[str, str | int | float] | None,
    ) -> JSONValue:
        session = self._get_session()
        response = session.request(
            method=method,
            url=url,
            data=dumps_json(data).encode("utf-8") if data is not None else None,
            headers=(
                {"Content-Type": session.headers.get("Content-Type", "application/json")}
                if data is not None else None
            ),
            params=params,
            timeout=self.config.timeout,
            allow_redirects=(
                method.upper() in {"GET", "HEAD", "OPTIONS"}
                and not session.headers.get("X-API-Key")
            ),
        )
        return self._handle_response(response)

    def _handle_request_error(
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
        time.sleep(delay)

    def _request(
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
                result = self._execute_request(method, url, data, params)
                self._circuit.record_success(probe=probe)
                return result
            except (HieraChainAPIError, requests.RequestException, json.JSONDecodeError) as e:
                self._handle_request_error(e, attempt, retries, probe)
            except Exception:
                if probe:
                    self._circuit.release_probe()
                raise
        raise HieraChainAPIError(
            f"Request failed after {retries} retries"
        )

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
        url = f"/api/ledger/chains/{chain_name}/events"
        response = self._request("POST", url, data=event_data)
        return EventResult.from_response(response)

    def get_block(
        self,
        chain_name: str,
        index_or_hash: str | int,
        resolve_cid: bool = False
    ) -> JSONObject:
        params = {"resolve_cid": str(resolve_cid).lower()}
        url = f"/api/ledger/chains/{chain_name}/blocks/{index_or_hash}"
        return require_json_object(self._request("GET", url, params=params))

    def get_node_status(self) -> NodeStatus:
        response = self._request("GET", "/api/admin/status")
        return NodeStatus.from_response(response)

    def get_chain_stats(self, chain_name: str) -> ChainStats:
        response = self._request("GET", f"/api/ledger/chains/{chain_name}/stats")
        return ChainStats.from_response(response, chain_name)

    def submit_proof(self, chain_name: str) -> JSONObject:
        return require_json_object(self._request("POST", f"/api/ledger/chains/{chain_name}/submit-proof"))

    def trace_entity(
        self,
        entity_id: str,
        chain_name: str | None = None,
        resolve_cid: bool = False
    ) -> EntityTrace:
        params = {"resolve_cid": str(resolve_cid).lower()}
        if chain_name:
            params["chain_name"] = chain_name
        url = f"/api/ledger/entities/{quote(entity_id, safe='')}/trace"
        response = self._request("GET", url, params=params)
        return EntityTrace.from_response(response, entity_id)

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
