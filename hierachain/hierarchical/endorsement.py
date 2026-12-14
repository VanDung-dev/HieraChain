"""Shared endorsement threshold evaluation for channels and private collections."""

from collections.abc import Iterable


def endorsement_satisfied(
    policy: str,
    endorsements: Iterable[str],
    total_orgs: int,
    eligible_org_ids: set[str] | None = None,
    *,
    min_count: int | None = None,
) -> bool:
    """Return whether distinct endorsements satisfy the named policy."""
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
    if policy == "SPECIFIC_COUNT":
        return count >= (min_count if min_count is not None else 1)
    return count >= 1
