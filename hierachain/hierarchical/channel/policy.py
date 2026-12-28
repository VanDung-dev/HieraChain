"""
ChannelPolicy — access control and endorsement policies for channels.
"""

from collections.abc import Iterable, Mapping
from typing import cast

from hierachain.hierarchical.channel.types import Organization
from hierachain.hierarchical.endorsement import (
    endorsement_satisfied,
    validate_endorsement_policy,
)


class ChannelPolicy:
    def __init__(self, policy_config: Mapping[str, object]) -> None:
        self.read_policy: str = cast(str, policy_config.get("read", "MEMBER"))
        self.write_policy: str = cast(str, policy_config.get("write", "ADMIN"))
        self.endorsement_policy: str = validate_endorsement_policy(
            policy_config.get("endorsement", "MAJORITY")
        )

        self.custom_policies: Mapping[str, Mapping[str, object]] = cast(
            Mapping[str, Mapping[str, object]], policy_config.get("custom_policies", {}),
        )

    def evaluate_read_access(self, organization: Organization, member_role: str | None = None) -> bool:
        return self._evaluate_policy(self.read_policy, organization, member_role)

    def evaluate_write_access(
        self, organization: Organization, member_role: str | None = None
    ) -> bool:
        if member_role is None:
            return False
        return self._evaluate_policy(self.write_policy, organization, member_role)

    def evaluate_endorsement(
        self,
        endorsements: list[str],
        total_orgs: int,
        eligible_org_ids: set[str] | None = None,
    ) -> bool:
        return endorsement_satisfied(
            self.endorsement_policy, endorsements, total_orgs, eligible_org_ids
        )

    def _evaluate_policy(
        self,
        policy: str,
        organization: Organization,
        member_role: str | None = None,
    ) -> bool:
        if policy == "MEMBER":
            return True
        elif policy == "ADMIN":
            return (
                member_role == "admin"
                if member_role is not None
                else organization.has_role("admin")
            )
        elif policy == "OPERATOR":
            if member_role is not None:
                return member_role in {"operator", "admin"}
            return organization.has_role("operator") or organization.has_role("admin")
        elif policy in self.custom_policies:
            custom_policy = self.custom_policies[policy]
            required_roles = cast(Iterable[str], custom_policy.get("required_roles", []))
            if member_role is not None:
                return member_role in required_roles
            return any(organization.has_role(role) for role in required_roles)
        else:
            return False
