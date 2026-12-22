"""Shared retry, circuit-breaker and response policy for the SDK clients."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from http import HTTPStatus

from hierachain.config.serialization import JSONValue, loads_json
from hierachain.sdk.exceptions import (
    CircuitOpenError,
    HieraChainAPIError,
    LockdownError,
    ServiceUnavailableError,
)
from hierachain.sdk.types import CircuitBreaker, CircuitState, HieraChainClientConfig

logger = logging.getLogger(__name__)


class ResilientCore:
    """Transport-independent request policy shared by sync and async clients."""

    def __init__(self, config: HieraChainClientConfig) -> None:
        self.config: HieraChainClientConfig = config
        self.circuit: CircuitBreaker = CircuitBreaker(
            failure_threshold=config.circuit_failure_threshold,
            recovery_timeout=config.circuit_recovery_timeout,
        )

    def calculate_delay(self, attempt: int) -> float:
        delay = self.config.initial_delay * (self.config.backoff_multiplier ** attempt)
        return min(delay, self.config.max_delay)

    def check_circuit_breaker(self) -> bool:
        state = self.circuit.acquire_request()
        if state is None:
            raise CircuitOpenError(
                f"Circuit breaker is open. Retry after "
                f"{self.config.circuit_recovery_timeout}s"
            )
        return state == CircuitState.HALF_OPEN

    def handle_response(
        self, status_code: int, headers: Mapping[str, str], body: bytes
    ) -> JSONValue:
        if headers.get("X-Lockdown-Mode") == "true":
            raise LockdownError("Node is in lockdown mode", status_code=503)
        if status_code == HTTPStatus.SERVICE_UNAVAILABLE:
            raise ServiceUnavailableError("Service unavailable (503)", status_code=503)
        if not 200 <= status_code < 300:
            raise HieraChainAPIError(f"HTTP {status_code}", status_code=status_code)
        return {} if status_code == HTTPStatus.NO_CONTENT else loads_json(body)

    def retries_for(self, method: str, probe: bool) -> int:
        if method.upper() in {"GET", "HEAD", "OPTIONS"} and not probe:
            return self.config.max_retries
        return 0

    def ensure_retry_allowed(self, attempt: int) -> None:
        if attempt and self.circuit.state != CircuitState.CLOSED:
            raise CircuitOpenError("Circuit breaker opened during retry")

    def record_success(self, probe: bool) -> None:
        self.circuit.record_success(probe=probe)

    def release_probe(self) -> None:
        self.circuit.release_probe()

    def on_error(self, error: Exception, attempt: int, retries: int, probe: bool) -> float:
        """Classify a failed attempt; raise or return the delay before retrying."""
        if (
            isinstance(error, HieraChainAPIError)
            and error.status_code is not None
            and error.status_code < 500
        ):
            if probe:
                self.circuit.release_probe()
            raise error

        self.circuit.record_failure(probe=probe)
        if attempt >= retries or self.circuit.state == CircuitState.OPEN:
            if isinstance(error, HieraChainAPIError):
                raise error
            raise HieraChainAPIError(str(error)) from error

        delay = self.calculate_delay(attempt)
        logger.warning(
            "Request failed (%s: %s), retry %d/%d in %.1fs",
            type(error).__name__,
            error,
            attempt + 1,
            retries,
            delay,
        )
        return delay
