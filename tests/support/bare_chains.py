"""Chains with only the state a test sets, without storage, ordering or threads."""

from __future__ import annotations

import threading

from hierachain.hierarchical.main_chain.base import MainChain
from hierachain.hierarchical.sub_chain.base import SubChain


class _BareSubChain(SubChain):
    pass


class _BareMainChain(MainChain):
    pass


def bare_sub_chain(name: str = "orders", **state: object) -> SubChain:
    chain = object.__new__(_BareSubChain)
    defaults: dict[str, object] = {
        "domain_type": "generic", "lock": threading.RLock(), "_block_processing_lock": threading.RLock(),
        "chain": [], "pending_events": [], "_pending_proof_acknowledgements": {},
        "_next_proof_acknowledgement_attempt": 0.0, "_next_auto_proof_attempt": 0.0,
        "completed_operations": 0, "last_proof_submission": 0.0, "last_proof_block_index": -1,
        "proof_submission_interval": 60.0, "main_chain_connection": None,
    }
    for key, value in {"name": name, **defaults, **state}.items():
        setattr(chain, key, value)
    return chain


def bare_main_chain(name: str = "main", **state: object) -> MainChain:
    chain = object.__new__(_BareMainChain)
    defaults: dict[str, object] = {
        "lock": threading.RLock(), "chain": [], "pending_events": [], "latest_proofs": {},
        "proof_index": {}, "proof_storage": None, "registered_sub_chains": set(), "sub_chain_metadata": {},
    }
    for key, value in {"name": name, **defaults, **state}.items():
        setattr(chain, key, value)
    return chain
