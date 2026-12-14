"""
Registry, statistics, and integrity report helpers for Main Chain.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from copy import deepcopy
from typing import TYPE_CHECKING, TypedDict, cast

from hierachain.consensus.proof_of_authority import ProofOfAuthority
from hierachain.consensus.proof_of_federation import ProofOfFederation
from hierachain.core.blockchain import BlockchainStats
from hierachain.core.utils import get_block_events
from hierachain.hierarchical.main_chain.proofs import (
    _durable_block_events,
    _get_proofs_by_sub_chain_from_main_chain,
)

if TYPE_CHECKING:
    from hierachain.hierarchical.main_chain.base import MainChain


class SubChainSummary(TypedDict, total=False):
    sub_chain_name: str
    registered: bool
    total_proofs: int
    metadata: dict[str, object]
    latest_proof: dict[str, object] | None
    registration_time: object


class MainChainStats(BlockchainStats):
    role: str
    registered_sub_chains: int
    sub_chains: list[str]
    total_proofs: int
    consensus_type: str
    authorities: int


class _MainChainIntegrity(TypedDict):
    name: str
    blocks: int
    valid: bool
    latest_hash: str


class HierarchicalIntegrityReport(TypedDict):
    main_chain: _MainChainIntegrity
    sub_chains: dict[str, SubChainSummary]
    total_proofs: int
    registered_sub_chains: int
    system_integrity: str


def _get_sub_chain_summary_from_main_chain(
    chain: MainChain, sub_chain_name: str
) -> SubChainSummary:
    """Get summary information about a Sub-Chain from the Main Chain."""
    if sub_chain_name not in chain.registered_sub_chains:
        return {}

    proofs = _get_proofs_by_sub_chain_from_main_chain(chain, sub_chain_name)

    return {
        "sub_chain_name": sub_chain_name,
        "registered": True,
        "total_proofs": len(proofs),
        "metadata": chain.sub_chain_metadata.get(sub_chain_name, {}),
        "latest_proof": proofs[-1] if proofs else None,
        "registration_time": chain.sub_chain_metadata.get(sub_chain_name, {}).get(
            "registered_at"
        ),
    }


def _get_main_chain_stats_for_chain(chain: MainChain) -> MainChainStats:
    """Get comprehensive statistics about the Main Chain."""
    base_stats = chain.get_chain_stats()
    # ponytail: Scan durable blocks for truthful counts; cache a verified tip if this becomes hot.
    proof_count = sum(
        event.get("event") == "proof_submission"
        for block in chain.chain
        for event in _durable_block_events(chain, block)
    )

    return {
        **base_stats,
        "role": "main_chain",
        "registered_sub_chains": len(chain.registered_sub_chains),
        "sub_chains": list(chain.registered_sub_chains),
        "total_proofs": proof_count,
        "consensus_type": chain.consensus.name,
        "authorities": chain.consensus.get_validator_count(),
    }


def _get_hierarchical_integrity_report_for_chain(chain: MainChain) -> HierarchicalIntegrityReport:
    """Generate an integrity report for the entire hierarchical system."""
    sub_chains: dict[str, SubChainSummary] = {}
    for sub_chain_name in chain.registered_sub_chains:
        sub_chains[sub_chain_name] = _get_sub_chain_summary_from_main_chain(
            chain, sub_chain_name,
        )

    return {
        "main_chain": {
            "name": chain.name,
            "blocks": len(chain.chain),
            "valid": chain.is_chain_valid(),
            "latest_hash": chain.get_latest_block().hash,
        },
        "sub_chains": sub_chains,
        "total_proofs": chain.proof_count,
        "registered_sub_chains": len(chain.registered_sub_chains),
        "system_integrity": "healthy"
        if chain.is_chain_valid()
        else "compromised",
    }


def authority_metadata_for(metadata: Mapping[str, object], registered_at: float) -> dict[str, object]:
    return {
        "role": "sub_chain",
        "permissions": ["proof_submission"],
        "registered_at": registered_at,
        "metadata": deepcopy(dict(metadata)),
    }


def restore_registrations(main_chain: MainChain) -> None:
    """Rebuild registration state from signed sub_chain_registration events."""
    registrations: dict[str, tuple[dict[str, object], float]] = {}
    for block in main_chain.chain:
        for event in get_block_events(block):
            if event.get("event") != "sub_chain_registration":
                continue
            name = event.get("entity_id")
            details = event.get("details")
            metadata = details.get("metadata") if isinstance(details, dict) else None
            if (
                not isinstance(name, str)
                or not name
                or not isinstance(details, dict)
                or details.get("sub_chain_name") != name
                or not isinstance(metadata, dict)
                or (
                    "sub_chain_name" in metadata
                    and metadata["sub_chain_name"] != name
                )
                or (
                    "domain_type" in metadata
                    and (
                        not isinstance(metadata["domain_type"], str)
                        or not metadata["domain_type"]
                    )
                )
            ):
                raise RuntimeError("Invalid signed sub-chain registration event")
            event_timestamp = event.get("timestamp")
            try:
                valid_timestamp: bool = (
                    isinstance(event_timestamp, (int, float))
                    and not isinstance(event_timestamp, bool)
                    and math.isfinite(event_timestamp)
                )
            except OverflowError:
                valid_timestamp = False
            if not valid_timestamp:
                raise RuntimeError("Invalid sub-chain registration timestamp")
            previous = registrations.get(name)
            previous_domain = previous[0].get("domain_type") if previous else None
            current_domain = metadata.get("domain_type")
            if (
                previous_domain is not None
                and current_domain is not None
                and previous_domain != current_domain
            ):
                raise RuntimeError(
                    f"Conflicting signed domain types for sub-chain {name}"
                )
            restored_metadata = deepcopy(previous[0]) if previous else {}
            restored_metadata.update(deepcopy(metadata))
            registrations[name] = (restored_metadata, float(cast(int | float, event_timestamp)))

    for name, (metadata, registered_at) in registrations.items():
        consensus = main_chain.consensus
        if isinstance(consensus, ProofOfAuthority):
            authorities: set[str] = consensus.authorities
            authority_metadata: dict[str, dict[str, object]] | None = (
                consensus.authority_metadata
            )
        elif isinstance(consensus, ProofOfFederation):
            authorities = set(consensus.validators)
            authority_metadata = consensus.validator_metadata
        else:
            authorities = getattr(consensus, "authorities", set())
            authority_metadata = getattr(consensus, "authority_metadata", None)
        restored_authority = authority_metadata_for(metadata, registered_at)
        if name in authorities:
            if isinstance(authority_metadata, dict):
                authority_metadata.setdefault(name, restored_authority)
        elif consensus.add_authority(name, restored_authority) is not True:
            raise RuntimeError(
                f"Could not restore sub-chain authority: {name}"
            )

    main_chain.registered_sub_chains = set(registrations)
    main_chain.sub_chain_metadata = {
        name: metadata for name, (metadata, _registered_at) in registrations.items()
    }
