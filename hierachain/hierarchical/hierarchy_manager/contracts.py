"""Host contract shared by the responsibility-specific HierarchyManager mixins."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, NotRequired, Protocol, TypedDict, TypeVar

if TYPE_CHECKING:
    from hierachain.cluster.cross_level_sync import CrossLevelSyncManager
    from hierachain.core.identity_loader import NodeIdentity
    from hierachain.hierarchical.channel import Channel
    from hierachain.hierarchical.hierarchy_manager.storage_factory import StorageBackend
    from hierachain.hierarchical.main_chain.base import MainChain
    from hierachain.hierarchical.multi_org import MSPConfig, MultiOrgNetwork, Organization, OrganizationMember
    from hierachain.hierarchical.private_data import PrivateCollection, PrivateCollectionSnapshot
    from hierachain.hierarchical.sub_chain import SubChain
    from hierachain.hierarchical.transaction_manager import CrossChainTransactionManager

RegistryResult = TypeVar("RegistryResult")


class SystemStatistics(TypedDict):
    total_transactions: int
    total_blocks: int
    active_chains: int
    system_uptime: NotRequired[float]


class RegistryOrganization(TypedDict):
    msp: MSPConfig
    members: dict[str, OrganizationMember]


class RegistryChannel(TypedDict):
    organizations: list[str]
    policy: dict[str, object]
    status: str
    private_collections: dict[str, PrivateCollectionSnapshot]
    ledger: NotRequired[Mapping[str, object]]


class HierarchyRegistrySnapshot(TypedDict):
    organizations: dict[str, RegistryOrganization]
    channels: dict[str, RegistryChannel]
    chain_access: NotRequired[dict[str, dict[str, list[str]]]]
    _revision: NotRequired[str]
    _channel_ledger_version: NotRequired[int]
    _private_collection_key_version: NotRequired[int]


class HierarchyHost(Protocol):
    """Attributes and collaborators provided by the concrete composition root."""

    main_chain: MainChain
    sub_chains: dict[str, SubChain]
    storage: StorageBackend | None
    auto_proof_submission: bool
    proof_submission_interval: int
    system_started_at: float
    system_stats: SystemStatistics
    cross_level_sync: CrossLevelSyncManager | None
    organizations: dict[str, Organization]
    channels: dict[str, Channel]
    chain_access: dict[str, dict[str, list[str]]]
    private_collections: dict[str, PrivateCollection]
    network: MultiOrgNetwork | None
    node_identity: NodeIdentity
    _registry_lock: threading.RLock
    _registry_state: HierarchyRegistrySnapshot | None
    _registry_mutating: bool
    _transaction_manager: CrossChainTransactionManager | None
    _recovery_ready: bool
    _closed: bool

    @property
    def transaction_manager(self) -> CrossChainTransactionManager:
        ...

    def _mutate_registry(
        self, change: Callable[[], RegistryResult], failure_message: str
    ) -> RegistryResult:
        ...

    def _restore_hierarchy_registry(self) -> None:
        ...

    def _persist_hierarchy_registry(self) -> bool:
        ...

    def _hierarchy_registry_snapshot(self) -> HierarchyRegistrySnapshot:
        ...

    def _apply_hierarchy_registry(self, state: Mapping[str, object]) -> None:
        ...

    def _channel_registry_revision(self) -> str | None:
        ...

    def _bind_channel_ledger(self, channel: Channel) -> None:
        ...

    _domain_chain_factory: Callable[..., SubChain]
    _sub_chain_factory: Callable[..., SubChain]

    def register_chain(
        self, name: str, kind: str, domain_type: str = "generic", *,
        persist: bool = True, metadata: Mapping[str, object] | None = None,
    ) -> bool:
        ...

    def add_sub_chain(self, chain_name: str, sub_chain: SubChain, *, persist: bool = True) -> None:
        ...

    def get_sub_chain(self, name: str) -> SubChain | None:
        ...

    def get_organization(self, org_id: str) -> Organization | None:
        ...

    def submit_proof_to_main_chain(self, sub_chain_name: str) -> bool:
        ...
