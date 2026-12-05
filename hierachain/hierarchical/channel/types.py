"""
Shared types for the Channel package.
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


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
    certificates: dict[str, Any]
    roles: set[str]
    member_registry: dict[str, dict[str, Any]] = field(
        default_factory=dict, repr=False, compare=False
    )

    def has_role(self, role: str) -> bool:
        return role in self.roles
