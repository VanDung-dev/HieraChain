"""Transaction coordination behavior for :class:`HierarchyManager`."""

import logging
from collections.abc import Mapping

from hierachain.cluster.cross_level_sync_types import ProofAnchorConflict
from hierachain.hierarchical.hierarchy_manager.contracts import HierarchyHost
from hierachain.hierarchical.transaction_manager import CrossChainTransactionManager

logger = logging.getLogger(__name__)


class TransactionCoordinationMixin(HierarchyHost):
    """Lifecycle plumbing for the single cross-chain coordinator writer."""

    @property
    def transaction_manager(self) -> CrossChainTransactionManager:
        if getattr(self, "_closed", False):
            raise RuntimeError("Hierarchy manager is closed")
        if self._transaction_manager is not None:
            return self._transaction_manager
        with self._registry_lock:
            if self._closed:
                raise RuntimeError("Hierarchy manager is closed")
            if self._transaction_manager is None:
                self._transaction_manager = CrossChainTransactionManager(self)
                if self._recovery_ready:
                    self._transaction_manager.enable_recovery()
            return self._transaction_manager

    @transaction_manager.setter
    def transaction_manager(self, manager: CrossChainTransactionManager) -> None:
        self._transaction_manager = manager

    def _close_transaction_manager(self) -> None:
        if self._transaction_manager is not None:
            self._transaction_manager.close()

    def initiate_cross_chain_transaction(
        self, source_chain_name: str, dest_chain_name: str, payload: Mapping[str, object],
        tx_id: str | None = None,
    ) -> str:
        return self.transaction_manager.initiate_transaction(
            source_chain_name, dest_chain_name, payload, tx_id
        )

    def start_operation(
        self,
        sub_chain_name: str,
        entity_id: str,
        operation_type: str,
        details: Mapping[str, object] | None = None
    ) -> bool:
        chain = self.get_sub_chain(sub_chain_name)
        if not chain:
            return False
        return chain.start_domain_operation(entity_id, operation_type, details)

    def complete_operation(
        self,
        sub_chain_name: str,
        entity_id: str,
        operation_type: str,
        result: Mapping[str, object] | None = None
    ) -> bool:
        chain = self.get_sub_chain(sub_chain_name)
        if not chain:
            return False
        return chain.complete_domain_operation(entity_id, operation_type, result)

    def submit_proof_to_main_chain(self, sub_chain_name: str) -> bool:
        chain = self.get_sub_chain(sub_chain_name)
        if not chain:
            return False

        if self.cross_level_sync:
            sync_result = self.cross_level_sync.sync_to_mainchain(
                sub_chain_name
            )
            if not sync_result.success:
                if getattr(sync_result, "conflicts_found", 0):
                    raise ProofAnchorConflict(sync_result.error_message)
                logger.warning(
                    "Cross-level sync to MainChain failed: %s",
                    sync_result.error_message,
                )
                return False
            return True

        return chain.submit_proof_to_main(self.main_chain) is True
