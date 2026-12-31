"""Channel changes that take effect once enough organizations endorse them."""

from collections.abc import Callable, Mapping
from typing import Literal, TypeAlias, TypedDict

from hierachain.hierarchical.channel.policy import ChannelPolicy
from hierachain.hierarchical.channel.types import ChannelStatus, Organization
from hierachain.hierarchical.endorsement import validate_endorsement_policy

MAX_PENDING_PROPOSALS = 100

ChannelAction: TypeAlias = Literal[
    "update_policy", "suspend", "resume", "add_organization", "remove_organization"
]
OrganizationLookup: TypeAlias = Callable[[str], Organization]


class ChannelConflict(ValueError):
    pass


class ChannelProposal(TypedDict):
    proposal_id: str
    action: ChannelAction
    parameters: dict[str, object]
    proposed_by: str
    endorsements: dict[str, str]
    created_at: float


def merged_policy(current: ChannelPolicy, changes: Mapping[str, object]) -> dict[str, object]:
    if not changes or not changes.keys() <= {"read", "write", "endorsement"}:
        raise ValueError("A policy change must set read, write or endorsement")
    policy: dict[str, object] = {
        "read": current.read_policy,
        "write": current.write_policy,
        "endorsement": current.endorsement_policy,
        "custom_policies": current.custom_policies,
        **changes,
    }
    known = {"MEMBER", "ADMIN", "OPERATOR", *current.custom_policies}
    for name in ("read", "write"):
        if policy[name] not in known:
            raise ValueError(f"Unknown {name} policy: {policy[name]!r}")
    validate_endorsement_policy(policy["endorsement"])
    return policy


def check_change(
    action: ChannelAction,
    parameters: Mapping[str, object],
    *,
    status: ChannelStatus,
    policy: ChannelPolicy,
    organizations: Mapping[str, Organization],
) -> None:
    if action == "update_policy":
        merged_policy(policy, parameters)
    elif action == "suspend":
        if status is not ChannelStatus.ACTIVE:
            raise ChannelConflict("Only an active channel can be suspended")
    elif action == "resume":
        if status is not ChannelStatus.SUSPENDED:
            raise ChannelConflict("Only a suspended channel can be resumed")
    elif action == "add_organization":
        if parameters["organization_id"] in organizations:
            raise ChannelConflict("The organization is already in the channel")
    elif action == "remove_organization":
        if parameters["organization_id"] not in organizations:
            raise ChannelConflict("The organization is not in the channel")
        if len(organizations) == 1:
            raise ChannelConflict("The last organization cannot leave the channel")
    else:
        raise ValueError(f"Unknown channel action: {action!r}")
