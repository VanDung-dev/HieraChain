"""Sub-chain registrations as signed events and as consensus authorities."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from copy import deepcopy

from hierachain.consensus.proof_of_authority import ProofOfAuthority
from hierachain.consensus.proof_of_federation import ProofOfFederation
from hierachain.core.block import Block


def add_sub_chain_authority(
    consensus: ProofOfAuthority | ProofOfFederation,
    name: str,
    metadata: Mapping[str, object],
    registered_at: float,
) -> bool:
    if isinstance(consensus, ProofOfFederation):
        return False
    return consensus.add_authority(name, _authority_metadata(metadata, registered_at))


def restore_sub_chain_authority(
    consensus: ProofOfAuthority | ProofOfFederation,
    name: str,
    metadata: Mapping[str, object],
    registered_at: float,
) -> None:
    if isinstance(consensus, ProofOfFederation):
        return
    try:
        added = consensus.restore_authority(name, _authority_metadata(metadata, registered_at))
    except ValueError as exc:
        raise RuntimeError(f"Could not restore sub-chain authority: {name}") from exc
    if added is not True:
        raise RuntimeError(f"Could not restore sub-chain authority: {name}")


def signed_registrations(blocks: Iterable[Block]) -> dict[str, tuple[dict[str, object], float]]:
    """Collect the metadata and latest time of each sub_chain_registration event."""
    registrations: dict[str, tuple[dict[str, object], float]] = {}
    for block in blocks:
        for event in block.to_event_list():
            if event.get("event") != "sub_chain_registration":
                continue
            name, metadata = registration_from_event(event)
            _require_consistent_metadata(name, metadata)
            registered_at = _registration_time(event.get("timestamp"))
            merged = dict(registrations[name][0]) if name in registrations else {}
            previous_domain = merged.get("domain_type")
            current_domain = metadata.get("domain_type")
            if None not in (previous_domain, current_domain) and previous_domain != current_domain:
                raise RuntimeError(f"Conflicting signed domain types for sub-chain {name}")
            merged.update(deepcopy(metadata))
            registrations[name] = (merged, registered_at)
    return registrations


def registration_from_event(event: Mapping[str, object]) -> tuple[str, dict[str, object]]:
    name = event.get("entity_id")
    details = event.get("details")
    metadata = details.get("metadata") if isinstance(details, dict) else None
    if (
        not isinstance(name, str)
        or not name
        or not isinstance(details, dict)
        or details.get("sub_chain_name") != name
        or not isinstance(metadata, dict)
    ):
        raise RuntimeError("Invalid sub-chain registration event")
    return name, metadata


def _require_consistent_metadata(name: str, metadata: Mapping[str, object]) -> None:
    domain_type = metadata.get("domain_type", "generic")
    if metadata.get("sub_chain_name", name) != name or not isinstance(domain_type, str) or not domain_type:
        raise RuntimeError("Invalid sub-chain registration event")


def _registration_time(value: object) -> float:
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            return float(value)
    except OverflowError:
        pass
    raise RuntimeError("Invalid sub-chain registration timestamp")


def _authority_metadata(metadata: Mapping[str, object], registered_at: float) -> dict[str, object]:
    authority_metadata: dict[str, object] = {
        "role": "sub_chain",
        "permissions": ["proof_submission"],
        "registered_at": registered_at,
        "metadata": deepcopy(dict(metadata)),
    }
    public_key = metadata.get("public_key")
    if isinstance(public_key, str) and public_key:
        authority_metadata["public_key"] = public_key
    return authority_metadata
