"""
Utility functions for detecting and displaying IPFS CIDs.
"""

from collections.abc import Mapping
from typing import TypedDict, TypeGuard


def is_cid_string(value: object) -> TypeGuard[str]:
    """
    Check if a value is a string that looks like a CID.

    Only checks the typical CID prefixes. Useful for quick detection without
    full validation.

    Args:
        value: Value to check

    Returns:
        True if looks like a CID string

    Examples:
        >>> is_cid_string("QmYwAPJzv5CZsnA625s3Xf2nemtYgPpHdWEz79ojWnPbdG")
        True
        >>> is_cid_string({"data": "value"})
        False
    """
    if not isinstance(value, str):
        return False

    # Quick check for common CID prefixes
    return value.startswith('Qm') or value.startswith('b')


class CIDFields(TypedDict):
    cid: str
    nonce: str | None
    metadata: Mapping[str, object] | None


def format_cid_display(cid: str, max_length: int = 12) -> str:
    """
    Format CID for display (truncate long CIDs).

    Args:
        cid: Full CID
        max_length: Maximum length to show before truncation

    Returns:
        Formatted CID string

    Examples:
        >>> format_cid_display("QmYwAPJzv5CZsnA625s3Xf2nemtYgPpHdWEz79ojWnPbdG", 12)
        'QmYwAPJzv5CZ...dWEz79ojWnPbdG'
    """
    if len(cid) <= max_length * 2:
        return cid

    # Show start and end
    start = cid[:max_length]
    end = cid[-max_length:]
    return f"{start}...{end}"
