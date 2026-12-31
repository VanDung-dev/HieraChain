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

def member_role(members: Mapping[str, object], org_id: str, user_id: str) -> str | None:
    """Resolve a member's role from a members registry, or None if not a valid member."""
    member = members.get(user_id)
    if not isinstance(member, dict):
        return None
    identity = member.get("identity")
    role = member.get("role")
    if (
        isinstance(identity, dict)
        and identity.get("user_id") == user_id
        and identity.get("org_id") == org_id
        and isinstance(role, str) and role
        and identity.get("role") == role
    ):
        return role
    return None
