"""Shared endorsement threshold evaluation for channels and private collections."""

from collections.abc import Iterable

_VALID_ENDORSEMENT_POLICIES = frozenset({
    "MAJORITY", "UNANIMOUS", "ANY", "SPECIFIC_COUNT",
})


def validate_endorsement_policy(policy: object) -> str:
    if not isinstance(policy, str) or policy not in _VALID_ENDORSEMENT_POLICIES:
        raise ValueError(f"Unsupported endorsement policy: {policy!r}")
    return policy


def endorsement_satisfied(
    policy: str,
    endorsements: Iterable[str],
    total_orgs: int,
    eligible_org_ids: set[str] | None = None,
    *,
    min_count: int | None = None,
) -> bool:
    """Return whether distinct endorsements satisfy the named policy."""
    policy = validate_endorsement_policy(policy)
    endorsement_ids = set(endorsements)
    if eligible_org_ids is not None and not endorsement_ids.issubset(eligible_org_ids):
        return False
    count = len(endorsement_ids)
    if policy == "MAJORITY":
        return count > total_orgs // 2
    if policy == "UNANIMOUS":
        return count == total_orgs
    if policy == "ANY":
        return count > 0
    return count >= (min_count if min_count is not None else 1)
