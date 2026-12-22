"""
HieraChain SDK — Shared types, models, and value objects.

Dataclasses and enums used by both sync and async clients.
"""

from __future__ import annotations

import logging
import threading
import time
from _thread import LockType
from dataclasses import dataclass, field
from enum import Enum
from typing import Self

from hierachain.config.serialization import JSONObject, JSONValue, require_json_object, require_json_string

logger = logging.getLogger(__name__)


class CircuitState(Enum):
    """Circuit breaker states."""
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass
class HieraChainClientConfig:
    """Configuration for HieraChain client."""
    base_url: str = "http://localhost:2661"
    timeout: float = 30.0
    max_retries: int = 5
    initial_delay: float = 1.0
    max_delay: float = 30.0
    backoff_multiplier: float = 2.0
    circuit_failure_threshold: int = 5
    circuit_recovery_timeout: float = 30.0
    api_key: str | None = None
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class CircuitBreaker:
    """
    Circuit breaker for fail-fast behavior.

    States:
    - CLOSED: Normal operation, requests pass through
    - OPEN: Too many failures, reject immediately
    - HALF_OPEN: Testing if service recovered
    """
    failure_threshold: int = 5
    recovery_timeout: float = 30.0
    _state: CircuitState = field(default=CircuitState.CLOSED, repr=False)
    _failure_count: int = field(default=0, repr=False)
    _last_failure_time: float = field(default=0.0, repr=False)
    _probe_in_flight: bool = field(default=False, repr=False)
    _lock: LockType = field(default_factory=threading.Lock, repr=False, compare=False)

    @property
    def state(self) -> CircuitState:
        with self._lock:
            if self._state == CircuitState.OPEN:
                if time.time() - self._last_failure_time >= self.recovery_timeout:
                    self._state = CircuitState.HALF_OPEN
            return self._state

    def record_success(self, probe: bool | None = None) -> None:
        with self._lock:
            if probe is False and self._state != CircuitState.CLOSED:
                return
            self._failure_count = 0
            self._probe_in_flight = False
            self._state = CircuitState.CLOSED

    def record_failure(self, probe: bool | None = None) -> None:
        with self._lock:
            is_probe = self._state == CircuitState.HALF_OPEN if probe is None else probe
            self._failure_count += 1
            self._last_failure_time = time.time()
            if is_probe:
                self._probe_in_flight = False
            if is_probe or self._failure_count >= self.failure_threshold:
                self._state = CircuitState.OPEN
                logger.warning(
                    "Circuit breaker opened after %d failures",
                    self._failure_count
                )

    def acquire_request(self) -> CircuitState | None:
        with self._lock:
            if self._state == CircuitState.OPEN:
                if time.time() - self._last_failure_time >= self.recovery_timeout:
                    self._state = CircuitState.HALF_OPEN
            if self._state == CircuitState.CLOSED:
                return CircuitState.CLOSED
            if self._state == CircuitState.HALF_OPEN and not self._probe_in_flight:
                self._probe_in_flight = True
                return CircuitState.HALF_OPEN
            return None

    def allow_request(self) -> bool:
        return self.acquire_request() is not None

    def release_probe(self) -> None:
        with self._lock:
            self._probe_in_flight = False

    def reset(self) -> None:
        with self._lock:
            self._state = CircuitState.CLOSED
            self._failure_count = 0
            self._last_failure_time = 0.0
            self._probe_in_flight = False


@dataclass
class EventResult:
    """Result of submitting an event."""
    event_id: str
    status: str
    message: str = ""

    @classmethod
    def from_response(cls, data: JSONValue) -> Self:
        fields = require_json_object(data)
        return cls(
            event_id=require_json_string(fields.get("event_id", "")),
            status=require_json_string(fields.get("status", "unknown")),
            message=require_json_string(fields.get("message", "")),
        )


def _response_integer(value: JSONValue) -> int:
    if not isinstance(value, int):
        raise TypeError("Expected an integer in the API response")
    return value


@dataclass
class NodeStatus:
    """Status of the HieraChain node (API admin)."""
    status: str
    version: str
    chains_active: int
    license_active: bool
    uptime: str

    @classmethod
    def from_response(cls, data: JSONValue) -> Self:
        fields = require_json_object(data)
        license_active = fields.get("license_active", False)
        if not isinstance(license_active, bool):
            raise TypeError("Expected a boolean license_active in the API response")
        return cls(
            status=require_json_string(fields.get("status", "unknown")),
            version=require_json_string(fields.get("version", "unknown")),
            chains_active=_response_integer(fields.get("chains_active", 0)),
            license_active=license_active,
            uptime=require_json_string(fields.get("uptime", "unknown")),
        )


@dataclass
class ChainStats:
    """Statistics for a specific chain."""
    chain_name: str
    total_blocks: int
    total_events: int
    unique_entities: int = 0
    proof_count: int | None = None
    registered_sub_chains: int | None = None

    @classmethod
    def from_response(cls, data: JSONValue, chain_name: str) -> Self:
        fields = require_json_object(data)
        proof_count = fields.get("proof_count")
        registered = fields.get("registered_sub_chains")
        return cls(
            chain_name=require_json_string(fields.get("chain_name", chain_name)),
            total_blocks=_response_integer(fields.get("total_blocks", 0)),
            total_events=_response_integer(fields.get("total_events", 0)),
            unique_entities=_response_integer(fields.get("unique_entities", 0)),
            proof_count=_response_integer(proof_count) if proof_count is not None else None,
            registered_sub_chains=_response_integer(registered) if registered is not None else None,
        )


@dataclass
class EntityTrace:
    """Trace result for an entity."""
    entity_id: str
    chains: list[str]
    events: list[JSONObject]

    @classmethod
    def from_response(cls, data: JSONValue, entity_id: str) -> Self:
        fields = require_json_object(data)
        chains = fields.get("chains", [])
        events = fields.get("events", [])
        if not isinstance(chains, list) or not isinstance(events, list):
            raise TypeError("Expected arrays for chains and events in the API response")
        return cls(
            entity_id=require_json_string(fields.get("entity_id", entity_id)),
            chains=[require_json_string(chain) for chain in chains],
            events=[require_json_object(event) for event in events],
        )
