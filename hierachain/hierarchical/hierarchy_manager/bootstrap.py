from __future__ import annotations

import os
from contextlib import ExitStack
from typing import TYPE_CHECKING

from hierachain.cluster.cross_level_sync import CrossLevelSyncManager
from hierachain.cluster.cross_level_sync_types import ConflictResolutionStrategy
from hierachain.config.settings import settings

if TYPE_CHECKING:
    from hierachain.hierarchical.hierarchy_manager.base import HierarchyManager
    from hierachain.hierarchical.main_chain.base import MainChain
    from hierachain.security.identity_loader import NodeIdentity


def _build_cross_level_sync(
    main_chain: MainChain, node_identity: NodeIdentity | None
) -> CrossLevelSyncManager | None:
    if not settings.CROSS_LEVEL_SYNC_ENABLED:
        return None
    sync = CrossLevelSyncManager(
        node_id=getattr(node_identity, "node_id", "main-node"),
        hierarchy_level="mainchain",
        conflict_strategy=ConflictResolutionStrategy.MAINCHAIN_WINS,
        proof_verifier=None,
    )
    sync.connect_mainchain(main_chain)
    return sync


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


def initialize(manager: HierarchyManager, node_identity: NodeIdentity | None) -> None:
    _preflight_data_directory()
    with ExitStack() as cleanup:
        cleanup.callback(manager._close_transaction_manager)
        if os.path.lexists(os.path.join("data", "transactions")):
            _ = manager.transaction_manager

        manager.cross_level_sync = _build_cross_level_sync(
            manager.main_chain, node_identity
        )

        manager.storage = manager._create_storage()
        if manager.storage is not None:
            cleanup.callback(manager.storage.close)
            if not manager.storage.store_chain(manager.main_chain):
                raise RuntimeError("Failed to persist main chain metadata")
            manager.main_chain.proof_storage = manager.storage
            manager._restore_main_chain()
            if manager.cross_level_sync is not None:
                manager.cross_level_sync.storage = manager.storage
            manager._restore_sub_chains()
            for chain in manager.sub_chains.values():
                cleanup.callback(chain.shutdown)
            manager._restore_hierarchy_registry()
            with manager._registry_lock:
                for channel in manager.channels.values():
                    cleanup.callback(channel._stop_finalization)
                    channel._schedule_finalization()
        cleanup.pop_all()
