"""
Shared types for the Channel package.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Literal, TypeAlias, TypedDict

ChannelEventStatus: TypeAlias = Literal["pending", "ordered"]


class ChannelEventStatistics(TypedDict):
    total_events: int
    events_by_type: dict[str, int]
    events_by_org: dict[str, int]


class ChannelStatus(Enum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    CLOSED = "closed"
    MAINTENANCE = "maintenance"


class ChannelEventResult(Enum):
    DENIED = "denied"
    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"


@dataclass
class Organization:
    org_id: str
    name: str
    msp_id: str
    endpoints: list[str]
    certificates: Mapping[str, object]
    roles: set[str]
    member_registry: Mapping[str, Mapping[str, object]] = field(
        default_factory=dict, repr=False, compare=False
    )

    def has_role(self, role: str) -> bool:
        return role in self.roles
