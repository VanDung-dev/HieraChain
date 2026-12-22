"""
Ordering storage handler for the HieraChain ordering service.
"""

import asyncio
import threading
import time
from _thread import LockType, RLock
from dataclasses import dataclass
from enum import Enum
from queue import Queue
from typing import Any, Literal, NamedTuple, NotRequired, Protocol, TypedDict

from hierachain.core.block import Block

JOURNAL_ADMITTED_AT = "_ordering_admitted_at"
BLOCK_CUT_EVENT = "$SYSTEM_BLOCK_CUT"
REJECTED_EVENT = "$SYSTEM_EVENT_REJECTED"
RESERVED_EVENT_PREFIX = "$SYSTEM_"
RESERVED_EVENT_TYPES = frozenset({
    "consensus_finalization",
    "proof_submitted",
    "main_chain_connection",
})
INTERNAL_EVENT_TYPES = frozenset({
    "proof_submitted",
    "main_chain_connection",
})


def is_reserved_event_type(event_type: object, *, internal: bool = False) -> bool:
    if not isinstance(event_type, str):
        return False
    if event_type.startswith(RESERVED_EVENT_PREFIX):
        return True
    if event_type in INTERNAL_EVENT_TYPES:
        return not internal
    return event_type in RESERVED_EVENT_TYPES


class EventAdmission(NamedTuple):
    event_id: str
    newly_journaled: bool


class OrderingStatus(Enum):
    """Ordering service status enumeration"""
    ACTIVE = "active"
    MAINTENANCE = "maintenance"
    LOCKDOWN = "lockdown"
    SHUTDOWN = "shutdown"
    ERROR = "error"


class OrderingPausedError(RuntimeError):
    """A durable pending block must wait until ordering leaves lockdown."""


class OrderingUnavailableError(RuntimeError):
    pass


class OrderingBackpressureError(RuntimeError):
    """Enqueue failed; callers can distinguish new submissions from durable retries."""

    def __init__(self, event_id: str, *, journaled: bool) -> None:
        self.event_id: str = event_id
        self.journaled: bool = journaled
        super().__init__(f"Ordering queue is full or unavailable for event {event_id}; journaled={journaled}")


class EventStatus(Enum):
    """Event processing status"""
    PENDING = "pending"
    PROCESSING = "processing"
    CERTIFIED = "certified"
    REJECTED = "rejected"


class CertificationResult(TypedDict):
    event_id: str
    certified_at: float
    valid: bool
    validation_errors: list[str]
    metadata: dict[str, object]
    zk_verified: bool


class EventStatusSnapshot(TypedDict):
    event_id: str
    status: Literal["pending", "processing", "certified", "ordered", "rejected"]
    certification_result: CertificationResult | None
    received_at: NotRequired[float]
    channel_id: NotRequired[str]
    submitter_org: NotRequired[str]


class PendingEventSnapshot(TypedDict):
    event_id: str
    event_data: dict[str, object]
    channel_id: str
    submitter_org: str
    received_at: float
    status: str
    certification_result: CertificationResult | None


@dataclass(slots=True)
class PendingEvent:
    """Event waiting to be ordered"""
    event_id: str
    event_data: dict[str, object]
    channel_id: str
    submitter_org: str
    received_at: float
    status: EventStatus
    certification_result: CertificationResult | None = None
    signature_verified: bool = False
    admitted_at: float | None = None
    
    def to_dict(self) -> PendingEventSnapshot:
        """Convert to dictionary"""
        return {
            "event_id": self.event_id,
            "event_data": self.event_data,
            "channel_id": self.channel_id,
            "submitter_org": self.submitter_org,
            "received_at": self.received_at,
            "status": self.status.value,
            "certification_result": self.certification_result
        }


@dataclass(slots=True)
class OrderingNode:
    """Ordering service node configuration"""
    node_id: str
    endpoint: str
    is_leader: bool
    weight: float
    status: OrderingStatus
    last_heartbeat: float
    
    def is_healthy(self, timeout: float = 30.0) -> bool:
        """Check if node is healthy based on heartbeat"""
        return (time.time() - self.last_heartbeat) < timeout


class ProcessorHandle(Protocol):
    async def run_async(self) -> None:
        ...


class OrderingLifecycleHost(Protocol):
    config: dict[str, object]
    should_stop: threading.Event
    processor: Any
    processing_thread: threading.Thread | None
    loop: asyncio.AbstractEventLoop
    event_pool: Queue[PendingEvent]
    commit_queue: Queue[Block]
    storage_handler: Any
    journal: Any
    rejections: Any
    block_builder: Any
    certifier: Any
    metrics: Any
    pending_events: dict[str, PendingEvent]
    node_identity: Any
    blocks_created: int
    enqueue_timeout: float
    _unconfirmed_block: Block | None
    _bootstrap_blocks: list[Block] | None
    _journal_lookup: Any
    _recovery_blocks: list[Block] | None
    _status: OrderingStatus
    _recovering: bool
    _commit_lock: RLock
    _lifecycle_lock: LockType

    @property
    def status(self) -> OrderingStatus:
        ...

    @status.setter
    def status(self, value: OrderingStatus) -> None:
        ...

    def _reopen_resources(self) -> None:
        ...

    def _close_journals(self) -> None:
        ...

    def compact_journal(self) -> int:
        ...
