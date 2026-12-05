"""Host contract shared by the responsibility-specific HierarchyManager mixins."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol, TypeVar

if TYPE_CHECKING:
    from hierachain.hierarchical.channel import Channel
    from hierachain.hierarchical.sub_chain import SubChain
    from hierachain.security.identity_loader import NodeIdentity

RegistryResult = TypeVar("RegistryResult")


class HierarchyHost(Protocol):
    """Attributes and collaborators provided by the concrete composition root."""

    main_chain: Any
    sub_chains: dict[str, Any]
    storage: Any
    auto_proof_submission: bool
    proof_submission_interval: int
    system_started_at: float
    system_stats: dict[str, Any]
    cross_level_sync: Any
    organizations: dict[str, Any]
    channels: dict[str, Any]
    chain_access: dict[str, dict[str, list[str]]]
    private_collections: dict[str, Any]
    network: Any
    node_identity: NodeIdentity
    _registry_lock: threading.RLock
    _registry_state: dict[str, Any] | None
    _registry_mutating: bool
    _transaction_manager: Any
    _recovery_ready: bool
    _closed: bool

    @property
    def transaction_manager(self) -> Any: ...

    def _mutate_registry(
        self, change: Callable[[], RegistryResult], failure_message: str
    ) -> RegistryResult: ...

    def _restore_hierarchy_registry(self) -> None: ...

    def _persist_hierarchy_registry(self) -> bool: ...

    def _hierarchy_registry_snapshot(self) -> dict[str, Any]: ...

    def _apply_hierarchy_registry(self, state: dict[str, Any]) -> None: ...

    def _channel_registry_revision(self) -> str | None: ...

    def _bind_channel_ledger(self, channel: Channel) -> None: ...

    def add_sub_chain(self, chain_name: str, sub_chain: SubChain, *, persist: bool = True) -> None: ...

    def get_sub_chain(self, name: str) -> Any: ...

    def submit_proof_to_main_chain(self, sub_chain_name: str) -> bool: ...
