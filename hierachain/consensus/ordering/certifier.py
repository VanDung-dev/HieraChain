"""
Event certification and validation for the HieraChain ordering service.
"""

import logging
import math
import threading
import time
from _thread import RLock
from collections import OrderedDict
from collections.abc import Callable
from typing import TypedDict

import pyarrow as pa

from hierachain.config.settings import settings
from hierachain.consensus.ordering.types import CertificationResult, PendingEvent
from hierachain.consensus.ordering.utils import verify_event_signature
from hierachain.core.block import EVENT_SCHEMA as _EVENT_SCHEMA
from hierachain.security.verify.zk_verifier import ZKVerifier

logger = logging.getLogger(__name__)


class _ZKProofResult(TypedDict):
    verified: bool
    required: bool
    reason: str


def _verify_zk_proof(event: PendingEvent) -> _ZKProofResult:
    """Verify ZK proof attached to an event."""
    result: _ZKProofResult = {
        "verified": False,
        "required": settings.ZK_PROOF_REQUIRED_FOR_MAINCHAIN,
        "reason": ""
    }

    zk_proof_hex = event.event_data.get("zk_proof")
    if zk_proof_hex is None:
        if settings.ZK_PROOF_REQUIRED_FOR_MAINCHAIN:
            result["reason"] = "ZK proof required but missing"
            return result
        result["verified"] = True
        result["reason"] = "ZK proof not required"
        return result
    if not isinstance(zk_proof_hex, str):
        result["reason"] = "Invalid ZK proof format"
        return result

    try:
        zk_proof = bytes.fromhex(zk_proof_hex)
    except ValueError:
        result["reason"] = "Invalid ZK proof format"
        return result

    details = event.event_data.get("details", {})
    if not isinstance(details, dict):
        result["reason"] = "Invalid ZK proof inputs"
        return result
    public_inputs = {
        "old_state_root": details.get("previous_state", ""),
        "new_state_root": details.get("current_state", ""),
        "block_index": details.get("block_index", 0)
    }
    verified = ZKVerifier(mode=settings.ZK_MODE).verify(zk_proof, public_inputs)
    result["verified"] = verified
    result["reason"] = "ZK proof valid" if verified else "ZK proof invalid"

    return result


def _validate_structure(
    event_data: object, *, allow_stale_timestamp: bool = False, admitted_at: float | None = None,
) -> bool:
    """Validate basic event structure"""
    if isinstance(event_data, (pa.Table, pa.RecordBatch)):
        return event_data.schema.equals(_EVENT_SCHEMA)

    if not isinstance(event_data, dict):
        return False

    timestamp = event_data.get("timestamp")
    if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)):
        return False
    try:
        timestamp_seconds = float(timestamp)
    except OverflowError:
        return False
    if not math.isfinite(timestamp_seconds):
        return False

    age = (time.time() if admitted_at is None else admitted_at) - timestamp_seconds
    if age < -300 or (not allow_stale_timestamp and age > 300):
        return False

    return True


_REQUIRED_FIELDS = ["entity_id", "event", "timestamp"]


def _run_custom_rules(
    rules: list[Callable[[dict[str, object]], bool]],
    event_data: dict[str, object],
    certification: CertificationResult,
) -> None:
    """Run all custom validation rules against event data."""
    for rule in rules:
        try:
            if not rule(event_data):
                certification["valid"] = False
                certification["validation_errors"].append(
                    f"Validation rule failed: {getattr(rule, '__name__', type(rule).__name__)}"
                )
        except Exception as exc:
            raise RuntimeError("Event validation rule could not complete") from exc


def _check_structure_and_fields(
    event_data: dict[str, object], certification: CertificationResult,
    *, allow_stale_timestamp: bool = False, admitted_at: float | None = None,
) -> None:
    """Validate event structure and required fields."""
    if not certification["valid"]:
        return

    if not _validate_structure(
        event_data, allow_stale_timestamp=allow_stale_timestamp, admitted_at=admitted_at,
    ):
        certification["valid"] = False
        certification["validation_errors"].append(
            "Invalid event structure"
        )
        return

    for field_name in _REQUIRED_FIELDS:
        if field_name not in event_data:
            certification["valid"] = False
            certification["validation_errors"].append(
                f"Missing required field: {field_name}"
            )


def _check_zk_proof(
    event: PendingEvent, certification: CertificationResult,
) -> None:
    """Run ZK proof verification if enabled and still valid."""
    if not certification["valid"]:
        return
    if not settings.ENABLE_ZK_PROOFS:
        return

    zk_result = _verify_zk_proof(event)
    certification["zk_verified"] = zk_result["verified"]
    if not zk_result["verified"] and zk_result["required"]:
        certification["valid"] = False
        certification["validation_errors"].append(
            "ZK proof verification failed: "
            f"{zk_result['reason']}"
        )


class EventCertifier:
    """Event certification and validation"""
    
    def __init__(self, max_history: int = 10000) -> None:
        if max_history < 1:
            raise ValueError("Certification history must have a positive capacity")
        self.max_history: int = max_history
        self._history_lock: RLock = threading.RLock()
        self.validation_rules: list[Callable[[dict[str, object]], bool]] = []
        self.certified_events: OrderedDict[str, CertificationResult] = OrderedDict()
        self._setup_default_rules()
        
    def _setup_default_rules(self) -> None:
        """Setup default validation rules"""
        def validate_default_rules(event_data: dict[str, object]) -> bool:
            entity_id = event_data.get("entity_id", "")
            if not (isinstance(entity_id, str) and len(entity_id.strip()) > 0):
                return False
            event_type = event_data.get("event", "")
            if not (isinstance(event_type, str) and len(event_type.strip()) > 0):
                return False
            timestamp = event_data.get("timestamp")
            return isinstance(timestamp, (int, float)) and timestamp > 0
        
        self.add_validation_rule(validate_default_rules)


    def add_validation_rule(self, rule: Callable[[dict[str, object]], bool]) -> None:
        """Add a validation rule for events"""
        self.validation_rules.append(rule)
        
    def validate(
        self, event: PendingEvent, *, allow_stale_timestamp: bool = False
    ) -> CertificationResult:
        """Validate and certify an event."""
        certification: CertificationResult = {
            "event_id": event.event_id,
            "certified_at": time.time(),
            "valid": True,
            "validation_errors": [],
            "metadata": {},
            "zk_verified": False,
        }
        
        # 1. Custom rules
        _run_custom_rules(self.validation_rules, event.event_data, certification)

        # 2. Structure + required fields
        _check_structure_and_fields(
            event.event_data,
            certification,
            allow_stale_timestamp=allow_stale_timestamp,
            admitted_at=event.admitted_at,
        )

        # 3. Signature verification
        if certification["valid"]:
            verify_event_signature(event, certification)

        # 4. ZK verification
        _check_zk_proof(event, certification)

        with self._history_lock:
            self.certified_events[event.event_id] = certification
            self.certified_events.move_to_end(event.event_id)
            while len(self.certified_events) > self.max_history:
                self.certified_events.popitem(last=False)
        return certification

    def get_certification(self, event_id: str) -> CertificationResult | None:
        """Get certification result for an event"""
        with self._history_lock:
            return self.certified_events.get(event_id)
