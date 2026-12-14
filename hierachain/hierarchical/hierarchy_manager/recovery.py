"""
Replay and verify durable chain history for the hierarchy coordinator.

State and resource ownership remain with HierarchyManager. Bootstrap invokes
these helpers before serving requests and owns cleanup if recovery fails.
"""

from __future__ import annotations

from contextlib import ExitStack

from hierachain.consensus.ordering.storage import (
    _block_from_dict,
    _verify_chain_links,
)
from hierachain.hierarchical.hierarchy_manager.contracts import HierarchyHost
from hierachain.hierarchical.main_chain.proofs import _refresh_durable_proofs
from hierachain.hierarchical.main_chain.registry import restore_registrations


def _restore_main_chain(self: HierarchyHost) -> None:
    """Restore and verify the signed MainChain history before accepting proofs."""

    storage = self.storage
    if storage is None:
        raise RuntimeError("Durable main chain storage is unavailable")
    saved = storage.load_chain(self.main_chain.name)
    if not isinstance(saved, dict):
        raise RuntimeError("Could not load main chain from durable storage")
    rows = saved.get("chain", [])
    main = self.main_chain
    if rows:
        blocks = [_block_from_dict(row, self.main_chain.trusted_public_keys) for row in rows]
        if blocks[0].index != 0 or any(block.index != index for index, block in enumerate(blocks)):
            raise RuntimeError("Main chain block indices are incomplete")
        _verify_chain_links(blocks)
        main.chain = blocks
        main._rebuild_event_indexes()
        _refresh_durable_proofs(main)
        main.proof_sequence = main.proof_count

        # Registration state is an in-memory index over signed MainChain
        # events. Rebuild it before _restore_sub_chains reconnects children;
        # otherwise every restart appends another registration event and can
        # replace the original registration metadata.
        restore_registrations(main)
    main._restore_pending_from_journal()


def _restore_sub_chains(self: HierarchyHost) -> None:
    """Recreate every persisted sub-chain before serving API requests."""
    if self.storage is None:
        return

    with ExitStack() as cleanup:
        for metadata in self.storage.list_chains():
            name = metadata["name"]
            domain_type = metadata.get("domain_type") or "generic"
            chain_type = metadata.get("chain_type", "sub")
            if not isinstance(name, str) or not isinstance(domain_type, str):
                raise RuntimeError("Invalid persisted chain name or domain")
            if chain_type not in {"sub", "domain"}:
                raise RuntimeError(
                    f"Invalid persisted chain type for sub-chain {name}"
                )
            is_domain = chain_type == "domain" or (
                self.transaction_manager.requires_2pc_participant(name)
            )
            kind = "domain" if is_domain else "generic"
            if not self.register_chain(name, kind, domain_type, persist=False):
                raise RuntimeError(f"Duplicate sub-chain {name} during recovery")
            chain = self.sub_chains[name]
            cleanup.callback(chain.shutdown)
        cleanup.pop_all()

