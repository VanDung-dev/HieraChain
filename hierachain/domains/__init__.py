"""
Package root — re-exports chains, events, and utils for backward compatibility.
"""

from hierachain.domains.chains import BaseChain, DomainChain
from hierachain.domains.events import (
    ApprovalEvent,
    BaseEvent,
    ComplianceEvent,
    DomainEvent,
    QualityCheckEvent,
    ResourceAllocationEvent,
    StatusUpdateEvent,
)
from hierachain.domains.utils import EntityTracer

__all__ = [
    "BaseChain",
    "BaseEvent",
    "DomainChain",
    "DomainEvent",
    "EntityTracer",
]
