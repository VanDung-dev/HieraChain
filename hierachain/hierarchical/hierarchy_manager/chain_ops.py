from __future__ import annotations

import logging
from collections.abc import Mapping
from copy import deepcopy
from typing import TYPE_CHECKING

from hierachain.core.utils import get_block_events
from hierachain.hierarchical.hierarchy_manager.contracts import HierarchyHost

if TYPE_CHECKING:
    from hierachain.cluster.cross_level_sync import _SyncSubChain
    from hierachain.hierarchical.sub_chain import SubChain

logger = logging.getLogger(__name__)


class ChainOperationsMixin(HierarchyHost):
    def register_chain(
        self, name: str, kind: str, domain_type: str = "generic", *,
        persist: bool = True, metadata: Mapping[str, object] | None = None,
    ) -> bool:
        """Single registration entry point: construct by kind, then connect/sync/store."""
        if kind not in {"domain", "generic"}:
            raise ValueError(f"Unknown chain kind {kind!r}")
        with self._registry_lock:
            if name in self.sub_chains:
                return False
        config = {"trusted_public_keys": getattr(self.main_chain, "trusted_public_keys", None)}
        node_identity = getattr(self.main_chain, "node_identity", None)
        chain: SubChain
        if kind == "domain":
            chain = self._domain_chain_factory(
                name, domain_type, metadata=metadata, config=config,
                node_identity=node_identity,
            )
        else:
            chain = self._sub_chain_factory(
                name, domain_type, config=config,
                node_identity=node_identity,
            )
        try:
            self.add_sub_chain(name, chain, persist=persist)
        except Exception:
            chain.shutdown()
            raise
        return True

    def create_sub_chain(
        self, name: str, domain_type: str, metadata: Mapping[str, object] | None = None
    ) -> bool:
        return self.register_chain(name, "domain", domain_type, metadata=metadata)

    def add_sub_chain(self, chain_name: str, sub_chain: SubChain, *, persist: bool = True) -> None:
        with self._registry_lock:
            if chain_name in self.sub_chains:
                raise ValueError(f"Sub-chain {chain_name} already exists")

            main_chain = self.main_chain
            registered_before = chain_name in main_chain.registered_sub_chains
            pending_before = deepcopy(main_chain.pending_events)
            previous_connection: object = getattr(
                sub_chain, "main_chain_connection", None
            )
            sync_before: _SyncSubChain | None = (
                getattr(self.cross_level_sync, "_subchains", {}).get(chain_name)
                if self.cross_level_sync
                else None
            )
            try:
                connected = sub_chain.connect_to_main_chain(main_chain)
            except Exception:
                self._rollback_new_main_chain_registration(
                    chain_name,
                    sub_chain,
                    registered_before,
                    pending_before,
                    previous_connection,
                )
                raise
            if not connected:
                self._rollback_new_main_chain_registration(
                    chain_name,
                    sub_chain,
                    registered_before,
                    pending_before,
                    previous_connection,
                )
                raise RuntimeError(
                    f"Failed to connect sub-chain to main chain: {chain_name}"
                )

            persist_attempted: bool = False
            try:
                if self.cross_level_sync:
                    self.cross_level_sync.connect_subchain(chain_name, sub_chain)
                if persist and self.storage is not None:
                    persist_attempted = True
                    if self.storage.store_chain(sub_chain) is not True:
                        self._rollback_new_main_chain_registration(
                            chain_name,
                            sub_chain,
                            registered_before,
                            pending_before,
                            previous_connection,
                        )
                        self._restore_cross_level_registration(chain_name, sync_before)
                        raise RuntimeError(
                            f"Failed to persist sub-chain metadata: {chain_name}"
                        )
                self.sub_chains[chain_name] = sub_chain
                if hasattr(sub_chain, "auto_proof_submission"):
                    sub_chain.configure_proof_submission(
                        self.proof_submission_interval, self.auto_proof_submission
                    )
            except Exception:
                if self.sub_chains.get(chain_name) is sub_chain:
                    del self.sub_chains[chain_name]
                self._restore_cross_level_registration(chain_name, sync_before)
                if not persist_attempted:
                    self._rollback_new_main_chain_registration(
                        chain_name,
                        sub_chain,
                        registered_before,
                        pending_before,
                        previous_connection,
                    )
                raise

        # A participant retry failure does not invalidate the successfully
        # connected and persisted sub-chain registration.
        try:
            self.transaction_manager.retry_pending()
        except Exception:
            logger.exception(
                "Sub-chain %s was registered, but pending transaction retries failed",
                chain_name,
            )

    def _restore_cross_level_registration(
        self, chain_name: str, previous: _SyncSubChain | None
    ) -> None:
        """Restore the cross-level mapping after a pre-commit registration failure."""
        if not self.cross_level_sync:
            return
        try:
            if previous is None:
                disconnect = getattr(
                    self.cross_level_sync, "disconnect_subchain", None
                )
                if callable(disconnect):
                    disconnect(chain_name)
            else:
                self.cross_level_sync.connect_subchain(chain_name, previous)
        except Exception:
            logger.exception(
                "Could not restore cross-level registration for %s", chain_name
            )

    def _rollback_new_main_chain_registration(
        self,
        chain_name: str,
        sub_chain: SubChain,
        registered_before: bool,
        pending_before: list[dict[str, object]],
        previous_connection: object,
    ) -> None:
        """Undo an unpersisted registration that is still only pending in memory."""
        if registered_before:
            return

        main_chain = self.main_chain
        with main_chain.lock:
            for block in main_chain.chain:
                if any(
                    event.get("event") == "sub_chain_registration"
                    and event.get("entity_id") == chain_name
                    for event in get_block_events(block)
                ):
                    # A concurrent finalization made this registration durable.
                    return

            main_chain.registered_sub_chains.discard(chain_name)
            main_chain.sub_chain_metadata.pop(chain_name, None)
            remove_authority = getattr(main_chain.consensus, "remove_authority", None)
            if callable(remove_authority):
                remove_authority(chain_name)

            new_pending = [
                event
                for event in main_chain.pending_events
                if event not in pending_before
                and event.get("event") == "sub_chain_registration"
                and event.get("entity_id") == chain_name
            ]
            if new_pending:
                main_chain.pending_events[:] = [
                    event
                    for event in main_chain.pending_events
                    if event not in new_pending
                ]
            rollback_connection = getattr(sub_chain, "rollback_main_chain_connection", None)
            if callable(rollback_connection):
                rollback_connection(main_chain, previous_connection)
            elif getattr(sub_chain, "main_chain_connection", None) is main_chain:
                setattr(sub_chain, "main_chain_connection", previous_connection)
