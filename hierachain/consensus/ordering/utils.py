"""
Ordering storage handler for the HieraChain ordering service.
"""

import hashlib
import logging
import time
from collections.abc import Mapping
from queue import Queue
from typing import TypeVar, overload

from hierachain.config.serialization import dumps_json
from hierachain.consensus.ordering.types import CertificationResult, PendingEvent

logger = logging.getLogger(__name__)
_Value = TypeVar("_Value")


@overload
def make_serializable(obj: dict[str, _Value]) -> dict[str, object]:
    ...


@overload
def make_serializable(obj: object) -> object:
    ...


def make_serializable(obj: object) -> object:
    """Recursively make object JSON serializable"""
    if isinstance(obj, bytes):
        return obj.hex()
    if isinstance(obj, dict):
        return {k: make_serializable(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [make_serializable(v) for v in obj]
    # Basic JSON types
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    # Fallback
    return str(obj)


def _json_default(obj: object) -> str:
    if isinstance(obj, bytes):
        return obj.hex()
    return str(obj)


def generate_event_id(event_data: Mapping[str, object], channel_id: str) -> str:
    """Derive a stable event ID from the routed payload for retry-safe deduplication."""
    json_bytes = dumps_json(event_data, default=_json_default).encode("utf-8")
    h = hashlib.sha256()
    h.update(channel_id.encode('utf-8'))
    h.update(json_bytes)
    return h.hexdigest()[:32]


def verify_event_signature(event: PendingEvent, certification: CertificationResult) -> None:
    """Verify event signature if sender and signature are provided."""
    if getattr(event, 'signature_verified', False):
        return

    signature = event.event_data.get("signature")
    sender = event.event_data.get("sender")

    if "signature_content" in event.event_data:
        if not _verify_canonical_event(event.event_data):
            certification["valid"] = False
            certification["validation_errors"].append("Invalid signature")
        return

    sender_value = sender if isinstance(sender, str) and sender else None
    signature_value = signature if isinstance(signature, str) and signature else None

    if sender_value is None and signature_value is not None:
        certification["valid"] = False
        certification["validation_errors"].append("Invalid signature")
        return

    if sender_value is None:
        return

    if signature_value is None:
        certification["valid"] = False
        certification["validation_errors"].append("Invalid signature")
        return

    details = event.event_data.get("details", {})
    payload = details.get("payload") if isinstance(details, dict) else None
    if not isinstance(payload, str) or not payload:
        certification["valid"] = False
        certification["validation_errors"].append("Invalid signature")
        return

    from hierachain.core.cryptographic import verify_signature

    try:
        verified: bool = verify_signature(
            sender_value.removeprefix("0x"),
            payload.encode("utf-8"),
            signature_value.removeprefix("0x"),
        )
    except Exception:
        logger.exception("Signature verification failed for a submitted event")
        verified = False
    if not verified:
        certification["valid"] = False
        certification["validation_errors"].append("Invalid signature")


def _verify_canonical_event(data: dict[str, object]) -> bool:
    """Bind the ordered business fields to the original signed API content."""
    from hierachain.security.verify.signature_verifier import SignatureVerifier, normalize_ledger_event_fields

    content = data.get("signature_content")
    if not isinstance(content, dict) or not {"entity_id", "event_type"} <= content.keys():
        return False
    sender = data.get("sender")
    signature = data.get("signature")
    if not isinstance(sender, str) or not isinstance(signature, str):
        return False
    expected = content if "nonce" in content else normalize_ledger_event_fields(content)
    if data.get("event") != expected["event_type"]:
        return False
    runtime_fields = {
        "event", "event_id", "channel_id", "timestamp", "signature_content",
        "sender", "signature", "submitted_by",
    }
    if "details" not in content and "details_cid" not in content and data.get("details") == {}:
        runtime_fields.add("details")
    if data.keys() - content.keys() - runtime_fields:
        return False
    for key, value in expected.items():
        if key == "timestamp" and value is None:
            continue
        if key == "details_metadata" and value == {} and "details_cid" in content and key not in data:
            continue
        if key not in data or data[key] != value:
            return False
    signed_event = {**content, "sender": sender, "signature": signature}
    return SignatureVerifier().verify_event_signature(signed_event, sender)


def dump_forensic_data(
    pending_events: dict[str, PendingEvent], event_pool: Queue[PendingEvent]
) -> None:
    """Dump event pool summary for forensic analysis."""
    try:
        from hierachain.core.parquet_log import write_parquet_log
        sample_ids = list(pending_events.keys())[:100]
        dump_data = {
            "timestamp": time.time(),
            "total_pending": len(pending_events),
            "event_pool_size": event_pool.qsize(),
            "sample_event_ids": sample_ids
        }
        write_parquet_log("log/quarantine_dump.parquet", dump_data)
        logger.info("Forensic data dumped to %s", "log/quarantine_dump.parquet")
    except Exception as e:
        logger.error("Failed to dump forensic data: %s", e)
