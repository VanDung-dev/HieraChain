"""
HierarchyManager class — coordinates Main Chain and Sub-Chains.

Behavior is composed from responsibility-specific mixins:
    - ``ChainOperationsMixin``        - sub-chain creation and registration
    - ``OrganizationOperationsMixin`` - organizations, channels, access control
    - ``StateOperationsMixin``        - durable registry and recovery state
    - ``SystemOperationsMixin``       - consistency checks and maintenance
    - ``TransactionCoordinationMixin`` - cross-chain coordinator plumbing
"""

from __future__ import annotations

import os
import threading
import time
from _thread import RLock
from collections.abc import Callable
from contextlib import ExitStack
from typing import TYPE_CHECKING

from hierachain.cluster.cross_level_sync import CrossLevelSyncManager
from hierachain.cluster.cross_level_sync_types import ConflictResolutionStrategy
from hierachain.config.settings import settings
from hierachain.consensus.pof_client import HttpFederationPeers
from hierachain.hierarchical.chain_factory import make_domain_chain, make_sub_chain
from hierachain.hierarchical.federation import Federation
from hierachain.hierarchical.hierarchy_manager import storage_factory
from hierachain.hierarchical.hierarchy_manager.chain_ops import ChainOperationsMixin
from hierachain.hierarchical.hierarchy_manager.contracts import HierarchyRegistrySnapshot
from hierachain.hierarchical.hierarchy_manager.org_ops import (
    OrganizationOperationsMixin,
)
from hierachain.hierarchical.hierarchy_manager.reconciliation import LedgerReconciler, LedgerReconciliation
from hierachain.hierarchical.hierarchy_manager.state_ops import StateOperationsMixin
from hierachain.hierarchical.hierarchy_manager.system_ops import SystemOperationsMixin
from hierachain.hierarchical.hierarchy_manager.transaction_ops import (
    TransactionCoordinationMixin,
)
from hierachain.hierarchical.main_chain import MainChain
from hierachain.hierarchical.main_chain.federation import FederationRounds
from hierachain.hierarchical.multi_org import MultiOrgNetwork
from hierachain.network.remote_anchor import RemoteMainChainClient

if TYPE_CHECKING:
    from hierachain.core.identity_loader import NodeIdentity
    from hierachain.hierarchical.channel import Channel
    from hierachain.hierarchical.hierarchy_manager.storage_factory import StorageBackend
    from hierachain.hierarchical.multi_org import Organization
    from hierachain.hierarchical.sub_chain import SubChain
    from hierachain.hierarchical.transaction_manager import CrossChainTransactionManager


def _build_cross_level_sync(
    main_chain: MainChain, node_identity: NodeIdentity | None
) -> CrossLevelSyncManager | None:
    if not settings.CROSS_LEVEL_SYNC_ENABLED:
        return None
    sync = CrossLevelSyncManager(
        node_id=getattr(node_identity, "node_id", "main-node"),
        hierarchy_level="mainchain",
        conflict_strategy=ConflictResolutionStrategy.MAINCHAIN_WINS,
    )
    sync.connect_mainchain(main_chain)
    return sync


def _configured_witness() -> RemoteMainChainClient | None:
    if not settings.REMOTE_MAINCHAIN_URL:
        return None
    return RemoteMainChainClient(settings.REMOTE_MAINCHAIN_URL, api_key=settings.REMOTE_MAINCHAIN_API_KEY)


def _preflight_data_directory() -> None:
    """Fail fast when the data directory cannot be created or written."""
    data_dir = os.path.join("data")
    try:
        os.makedirs(data_dir, exist_ok=True)
        probe_path = os.path.join(data_dir, ".startup_probe")
        descriptor = os.open(probe_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(descriptor, b"ok")
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        os.unlink(probe_path)
    except OSError as exc:
        raise RuntimeError(
            f"Data directory {data_dir!r} is not writable: {exc.strerror or exc}"
        ) from exc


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
    - Coordination of cross-chain transactions (via TransactionManager)
    """

    def __init__(self, name: str = "MainChain", node_identity: NodeIdentity | None = None) -> None:
        """Initialize main chain."""
        self.main_chain: MainChain = MainChain(name, node_identity=node_identity)
        self.federation_rounds: FederationRounds | None = self.main_chain.join_federation(HttpFederationPeers)
        self.sub_chains: dict[str, SubChain] = {}
        self.system_started_at: float = time.time()
        self.node_identity: NodeIdentity = self.main_chain.node_identity

        self.auto_proof_submission: bool = settings.AUTO_PROOF_SUBMISSION
        self.proof_submission_interval: int = settings.PROOF_SUBMISSION_INTERVAL

        self.organizations: dict[str, Organization] = {}
        self.chain_access: dict[str, dict[str, list[str]]] = {}
        self.network: MultiOrgNetwork | None = None
        self.channels: dict[str, Channel] = {}
        self._registry_lock: RLock = threading.RLock()
        self._registry_state: HierarchyRegistrySnapshot | None = None
        self._registry_mutating: bool = False
        self.federation_channel: str = settings.FEDERATION_CHANNEL
        self.federation: Federation = Federation(self)

        self._transaction_manager: CrossChainTransactionManager | None = None
        self._recovery_ready: bool = False
        self._closed: bool = False
        self._domain_chain_factory: Callable[..., SubChain] = make_domain_chain
        self._sub_chain_factory: Callable[..., SubChain] = make_sub_chain

        self._reconciler: LedgerReconciler = LedgerReconciler(self, _configured_witness())

        self._initialize(node_identity)
        self._recovery_ready = True
        if self._transaction_manager is not None:
            self._transaction_manager.enable_recovery()
        self._reconciler.start()
        if self.federation_rounds is not None:
            self.federation_rounds.start()

    def _initialize(self, node_identity: NodeIdentity | None) -> None:
        _preflight_data_directory()
        with ExitStack() as cleanup:
            cleanup.callback(self._close_transaction_manager)
            if os.path.lexists(os.path.join("data", "transactions")):
                _ = self.transaction_manager

            self.cross_level_sync = _build_cross_level_sync(
                self.main_chain, node_identity
            )

            self.storage = self._create_storage()
            if self.storage is None:
                self.auto_proof_submission = False
            else:
                cleanup.callback(self.storage.close)
                if not self.storage.store_chain(self.main_chain):
                    raise RuntimeError("Failed to persist main chain metadata")
                self.main_chain.bind_proof_storage(self.storage)
                self._restore_main_chain()
                if self.cross_level_sync is not None:
                    self.cross_level_sync.storage = self.storage
                self._restore_sub_chains()
                for chain in self.sub_chains.values():
                    cleanup.callback(chain.shutdown)
                self._restore_hierarchy_registry()
                with self._registry_lock:
                    for channel in self.channels.values():
                        cleanup.callback(channel._stop_finalization)
                        channel._schedule_finalization()
            cleanup.pop_all()

    def close(self) -> None:
        """Release owned orderers, coordinator and storage without opening new resources."""
        with self._registry_lock:
            if self._closed:
                return
            self._closed = True
            for channel in self.channels.values():
                channel._stop_finalization()
            sub_chains = tuple(self.sub_chains.values())
        if self.federation_rounds is not None:
            self.federation_rounds.stop()
        self._reconciler.stop()
        with ExitStack() as cleanup:
            cleanup.callback(self.main_chain._close_journal)
            if self.storage is not None:
                cleanup.callback(self.storage.close)
            for chain in sub_chains:
                cleanup.callback(chain.shutdown)
            self._close_transaction_manager()

    def reconcile_ledger(self) -> LedgerReconciliation:
        return self._reconciler.run_once()

    def latest_reconciliation(self) -> LedgerReconciliation:
        return self._reconciler.latest()

    def get_sub_chain(self, name: str) -> SubChain | None:
        return self.sub_chains.get(name)

    def get_all_sub_chains(self) -> dict[str, SubChain]:
        return dict(self.sub_chains)

    def get_main_chain(self) -> MainChain:
        main_chain = self.main_chain
        if main_chain is None:
            raise RuntimeError("Main chain is not available")
        return main_chain

    @staticmethod
    def _create_storage() -> StorageBackend | None:
        return storage_factory.create_storage_backend()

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
