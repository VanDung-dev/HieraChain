"""
HierarchyManager class — coordinates Main Chain and Sub-Chains.

Behavior is composed from responsibility-specific mixins:
    - ``ChainOperationsMixin``        - sub-chain creation and registration
    - ``OrganizationOperationsMixin`` - organizations, channels, access control
    - ``StateOperationsMixin``        - durable registry and recovery state
    - ``SystemOperationsMixin``       - system reports and maintenance
    - ``TransactionCoordinationMixin`` - cross-chain coordinator plumbing
"""

from __future__ import annotations

import threading
import time
from _thread import RLock
from collections.abc import Callable
from contextlib import ExitStack
from typing import TYPE_CHECKING

from hierachain.config.settings import settings
from hierachain.hierarchical.chain_factory import make_domain_chain, make_sub_chain
from hierachain.hierarchical.federation import Federation
from hierachain.hierarchical.hierarchy_manager import bootstrap, storage_factory
from hierachain.hierarchical.hierarchy_manager.chain_ops import ChainOperationsMixin
from hierachain.hierarchical.hierarchy_manager.contracts import HierarchyRegistrySnapshot, SystemStatistics
from hierachain.hierarchical.hierarchy_manager.org_ops import (
    OrganizationOperationsMixin,
)
from hierachain.hierarchical.hierarchy_manager.state_ops import StateOperationsMixin
from hierachain.hierarchical.hierarchy_manager.system_ops import SystemOperationsMixin
from hierachain.hierarchical.hierarchy_manager.transaction_ops import (
    TransactionCoordinationMixin,
)
from hierachain.hierarchical.main_chain import MainChain
from hierachain.hierarchical.multi_org import MultiOrgNetwork

if TYPE_CHECKING:
    from hierachain.domains.chains.domain_chain import DomainChain
    from hierachain.hierarchical.channel import Channel
    from hierachain.hierarchical.hierarchy_manager.storage_factory import StorageBackend
    from hierachain.hierarchical.multi_org import Organization
    from hierachain.hierarchical.private_data import PrivateCollection
    from hierachain.hierarchical.sub_chain import SubChain
    from hierachain.hierarchical.transaction_manager import CrossChainTransactionManager
    from hierachain.security.identity_loader import NodeIdentity


class HierarchyManager(
    ChainOperationsMixin,
    OrganizationOperationsMixin,
    StateOperationsMixin,
    SystemOperationsMixin,
    TransactionCoordinationMixin,
):
    """
    Manages the hierarchy of chains (Main Chain and Sub-Chains).

    This class handles:
    - Creation and registration of sub-chains
    - Routing of inter-chain communication
    - Aggregation of system-wide statistics
    - Coordination of cross-chain transactions (via TransactionManager)
    """

    def __init__(self, name: str = "MainChain", node_identity: NodeIdentity | None = None) -> None:
        """Initialize main chain."""
        self.main_chain: MainChain = MainChain(name, node_identity=node_identity)
        self.sub_chains: dict[str, DomainChain] = {}
        self.system_started_at: float = time.time()
        self.node_identity: NodeIdentity = self.main_chain.node_identity

        self.auto_proof_submission: bool = settings.AUTO_PROOF_SUBMISSION
        self.proof_submission_interval: int = settings.PROOF_SUBMISSION_INTERVAL

        self.system_stats: SystemStatistics = {
            "total_transactions": 0,
            "total_blocks": 0,
            "active_chains": 0,
        }

        self.organizations: dict[str, Organization] = {}
        self.chain_access: dict[str, dict[str, list[str]]] = {}
        self.network: MultiOrgNetwork | None = None
        self.channels: dict[str, Channel] = {}
        self.private_collections: dict[str, PrivateCollection] = {}
        self._registry_lock: RLock = threading.RLock()
        self._registry_state: HierarchyRegistrySnapshot | None = None
        self._registry_mutating: bool = False
        self.federation_channel: str = settings.FEDERATION_CHANNEL
        self.federation: Federation = Federation(self)

        self._transaction_manager: CrossChainTransactionManager | None = None
        self._recovery_ready: bool = False
        self._closed: bool = False
        self._domain_chain_factory: Callable[..., DomainChain] = make_domain_chain
        self._sub_chain_factory: Callable[..., SubChain] = make_sub_chain

        bootstrap.initialize(self, node_identity)
        self._recovery_ready = True
        if self._transaction_manager is not None:
            self._transaction_manager.enable_recovery()

    def close(self) -> None:
        """Release owned orderers, coordinator and storage without opening new resources."""
        with self._registry_lock:
            if self._closed:
                return
            self._closed = True
            for channel in self.channels.values():
                channel._stop_finalization()
            sub_chains = tuple(self.sub_chains.values())
        with ExitStack() as cleanup:
            cleanup.callback(self.main_chain._close_journal)
            if self.storage is not None:
                cleanup.callback(self.storage.close)
            for chain in sub_chains:
                cleanup.callback(chain.shutdown)
            self._close_transaction_manager()

    def get_sub_chain(self, name: str) -> DomainChain | None:
        return self.sub_chains.get(name)

    def get_all_sub_chains(self) -> dict[str, DomainChain]:
        return dict(self.sub_chains)

    def get_main_chain(self) -> MainChain:
        return self.main_chain

    @staticmethod
    def _create_storage() -> StorageBackend | None:
        return storage_factory.create_storage_backend()

    def set_main_chain(self, main_chain: MainChain) -> None:
        self.main_chain = main_chain

    def __str__(self) -> str:
        return (
            f"HierarchyManager(main_chain={self.main_chain.name}, "
            f"sub_chains={len(self.sub_chains)})"
        )

    def __repr__(self) -> str:
        return (f"HierarchyManager(main_chain={self.main_chain.name}, "
                f"sub_chains={list(self.sub_chains.keys())}, "
                f"auto_proof={self.auto_proof_submission}, "
                f"uptime={time.time() - self.system_started_at:.2f}s)")
