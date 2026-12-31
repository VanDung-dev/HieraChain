"""Recovery and bootstrap contract for persisted sub-chain metadata."""

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest

from hierachain.config.settings import settings
from hierachain.config.storage import DEFAULT_POSTGRES_URL
from hierachain.consensus.proof_of_authority import ProofOfAuthority
from hierachain.core.block import Block
from hierachain.core.identity_loader import NodeIdentity, load_node_identity
from hierachain.hierarchical.hierarchy_manager.base import HierarchyManager
from hierachain.hierarchical.main_chain.base import MainChain
from hierachain.hierarchical.sub_chain import base as sub_chain_base
from tests.support.bare_chains import bare_main_chain, bare_sub_chain


@pytest.fixture(autouse=True)
def isolated_manager_journals(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> Generator[None, None, None]:
    monkeypatch.chdir(tmp_path)
    created: list[HierarchyManager] = []
    original_init = HierarchyManager.__init__

    def tracked_init(
        manager: HierarchyManager, name: str = "MainChain", node_identity: NodeIdentity | None = None
    ) -> None:
        original_init(manager, name, node_identity)
        created.append(manager)

    monkeypatch.setattr(HierarchyManager, "__init__", tracked_init)
    yield
    for manager in reversed(created):
        manager.close()


class _MetadataStorage:
    def __init__(self, chains: list[dict[str, str]]) -> None:
        self.chains: list[dict[str, str]] = chains
        self.stored: list[object] = []

    def store_chain(self, chain: object) -> bool:
        self.stored.append(chain)
        return True

    def list_chains(self) -> list[dict[str, str]]:
        return self.chains

    def load_chain(self, name: str) -> dict[str, object]:
        return {"name": name, "chain": []}

    def close(self) -> None:
        pass


def test_registry_workers_acquire_coordinator_only_when_needed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(lambda: None))
    first = HierarchyManager()
    second = HierarchyManager()
    assert not (tmp_path / "data" / "transactions").exists()
    first.create_organization("first", "First")
    second.create_organization("second", "Second")
    assert not (tmp_path / "data" / "transactions").exists()
    coordinator = first.transaction_manager
    with pytest.raises(RuntimeError, match="owning writer"):
        _ = second.transaction_manager
    with pytest.raises(RuntimeError, match="owning writer"):
        HierarchyManager()
    assert coordinator.journal.log_event({"entity_id": "probe", "event": "probe"})
    first.close()
    assert second.transaction_manager.journal.log_event({"entity_id": "after-close", "event": "probe"})
    second.close()
    with pytest.raises(RuntimeError, match="closed"):
        _ = second.transaction_manager


def test_close_idle_manager_does_not_create_coordinator(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(lambda: None))
    manager = HierarchyManager()
    manager.close()
    manager.close()
    assert not (tmp_path / "data" / "transactions").exists()


class _CreatedSubChain:
    def __init__(self, name: str, domain_type: str, calls: list[str]) -> None:
        self.name: str = name
        self.domain_type: str = domain_type
        self.calls: list[str] = calls

    def connect_to_main_chain(self, _main_chain: object) -> bool:
        self.calls.append("connect")
        return True

    def shutdown(self) -> None:
        self.calls.append("shutdown")


@pytest.mark.parametrize("stage", ["_restore_main_chain", "_restore_sub_chains", "_restore_hierarchy_registry"])
def test_failed_bootstrap_closes_storage_journal_and_started_chains(
    monkeypatch: pytest.MonkeyPatch, stage: str, tmp_path: Path,
) -> None:
    # Existing coordinator history must recover eagerly and release on failure.
    (tmp_path / "data" / "transactions").mkdir(parents=True)
    storage = Mock()
    coordinator = Mock()
    chain = Mock()
    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(lambda: storage))
    monkeypatch.setattr(
        "hierachain.hierarchical.hierarchy_manager.transaction_ops.CrossChainTransactionManager",
        lambda _manager: coordinator,
    )
    monkeypatch.setattr(HierarchyManager, "_restore_main_chain", lambda _self: None)
    monkeypatch.setattr(
        HierarchyManager, "_restore_sub_chains", lambda manager: manager.sub_chains.update({"restored": chain}),
    )

    def fail(_self: HierarchyManager) -> None:
        raise RuntimeError("broken persisted chain")

    monkeypatch.setattr(HierarchyManager, stage, fail)
    with pytest.raises(RuntimeError, match="broken persisted chain"):
        HierarchyManager()
    storage.close.assert_called_once()
    coordinator.close.assert_called_once()
    coordinator.enable_recovery.assert_not_called()
    assert chain.shutdown.call_count == (1 if stage == "_restore_hierarchy_registry" else 0)


@pytest.mark.parametrize("injected", [False, True])
def test_transaction_recovery_failure_closes_only_owned_journal(
    monkeypatch: pytest.MonkeyPatch, injected: bool,
) -> None:
    from hierachain.hierarchical import transaction_manager as transactions

    journal = Mock()
    monkeypatch.setattr(transactions, "TransactionJournal", lambda **_kwargs: journal)
    monkeypatch.setattr(
        transactions.CrossChainTransactionManager, "_load_journal",
        Mock(side_effect=RuntimeError("broken journal")),
    )
    with pytest.raises(RuntimeError, match="broken journal"):
        transactions.CrossChainTransactionManager(Mock(), journal=journal if injected else None)
    assert journal.close.call_count == (0 if injected else 1)


def test_manager_restores_persisted_subchains(monkeypatch: pytest.MonkeyPatch) -> None:
    storage = _MetadataStorage([
        {"name": "payments", "chain_type": "sub", "domain_type": "finance"}
    ])
    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(lambda: storage))

    class RestoredSubChain:
        def __init__(
            self, name: str, domain_type: str, **kwargs: object
        ) -> None:
            node_identity = kwargs.get("node_identity")
            self.name: str = name
            self.domain_type: str = domain_type
            self.node_identity: object = node_identity

        def connect_to_main_chain(self, _main_chain: object) -> bool:
            return True

        def shutdown(self) -> None:
            pass

    monkeypatch.setattr(
        "hierachain.hierarchical.chain_factory.SubChain", RestoredSubChain
    )
    identity = load_node_identity()
    assert identity is not None

    manager = HierarchyManager(node_identity=identity)

    restored = manager.get_sub_chain("payments")
    assert isinstance(restored, RestoredSubChain)
    assert restored.domain_type == "finance"
    assert restored.node_identity is identity
    assert manager.get_all_sub_chains() == {"payments": restored}


def test_restored_signed_registration_rebuilds_mainchain_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registration = {
        "entity_id": "payments",
        "event": "sub_chain_registration",
        "timestamp": 12.0,
        "details": {
            "sub_chain_name": "payments",
            "metadata": {
                "sub_chain_name": "payments",
                "domain_type": "finance",
                "connected_at": 11.0,
            },
        },
    }
    legacy_registration = {
        "entity_id": "legacy",
        "event": "sub_chain_registration",
        "timestamp": 13.0,
        "details": {"sub_chain_name": "legacy", "metadata": {}},
    }
    event_block = SimpleNamespace(
        index=0, to_event_list=lambda: [registration, legacy_registration]
    )
    consensus = ProofOfAuthority("poa")
    authority_metadata = consensus.authority_metadata
    main = bare_main_chain(
        trusted_public_keys={},
        chain=[],
        consensus=consensus,
        registered_sub_chains=set(),
        sub_chain_metadata={},
        _rebuild_event_indexes=lambda: None,
        _restore_pending_from_journal=lambda: None,
        refresh_durable_proofs=lambda: None,
        proof_count=0,
    )
    manager = HierarchyManager.__new__(HierarchyManager)
    setattr(manager, "main_chain", main)
    setattr(manager, "storage", SimpleNamespace(load_chain=lambda _name: {"chain": [event_block]}))

    monkeypatch.setattr(
        "hierachain.hierarchical.hierarchy_manager.recovery._block_from_dict",
        lambda row, _keys: row,
    )
    monkeypatch.setattr(
        "hierachain.hierarchical.hierarchy_manager.recovery._verify_chain_links",
        lambda _blocks: None,
    )

    manager._restore_main_chain()

    assert main.registered_sub_chains == {"payments", "legacy"}
    assert main.sub_chain_metadata["payments"]["domain_type"] == "finance"
    assert authority_metadata["payments"]["role"] == "sub_chain"
    assert authority_metadata["payments"]["registered_at"] == 12.0
    assert main.sub_chain_metadata["legacy"] == {}
    assert authority_metadata["legacy"]["metadata"] == {}


def test_subchain_reconnect_preserves_registration_and_connection_event() -> None:

    blocks = [Block(index=0, events=[], previous_hash="0")]
    for index in range(1, 4):
        blocks.append(Block(index=index, events=[], previous_hash=blocks[-1].hash))
    tip = blocks[-1]
    register = Mock(side_effect=AssertionError("duplicate registration"))
    main = bare_main_chain(
        name="main",
        registered_sub_chains={"payments"},
        sub_chain_metadata={
            "payments": {
                "sub_chain_name": "payments",
                "domain_type": "finance",
                "connected_at": 7.0,
            }
        },
        latest_proofs={"payments": {"timestamp": 6.0, "latest_block_index": 3, "proof_hash": tip.hash}},
        register_sub_chain=register,
    )
    empty_ordering = SimpleNamespace(recorded_events=lambda _name: iter(()))
    pending: list[dict[str, object]] = []
    child = bare_sub_chain(
        name="payments",
        domain_type="finance",
        main_chain_connection=None,
        chain=blocks,
        pending_events=pending,
        ordering_service=empty_ordering,
        add_event=lambda event, **_kwargs: pending.append(dict(event)),
        get_latest_block=lambda: tip,
    )

    assert child.connect_to_main_chain(main)
    assert child.connect_to_main_chain(main)

    assert child.main_chain_connection is main
    assert len(pending) == 1
    assert pending[0]["event_id"] == "main-connection:payments:main"
    assert child.last_proof_submission == 6.0
    assert child.last_proof_block_index == 3
    register.assert_not_called()

    main.registered_sub_chains.add("legacy")
    main.sub_chain_metadata["legacy"] = {}
    legacy_events: list[dict[str, object]] = []
    legacy = bare_sub_chain(
        name="legacy",
        domain_type="legacy-domain",
        main_chain_connection=None,
        chain=[],
        pending_events=legacy_events,
        ordering_service=empty_ordering,
        add_event=lambda event, **_kwargs: legacy_events.append(dict(event)),
    )
    assert legacy.connect_to_main_chain(main)


def test_subchain_reconnect_rejects_registered_domain_mismatch() -> None:

    main = bare_main_chain(
        name="main",
        registered_sub_chains={"payments"},
        sub_chain_metadata={"payments": {"sub_chain_name": "payments", "domain_type": "legal"}},
        latest_proofs={},
    )
    recorded: list[dict[str, object]] = []
    child = bare_sub_chain(
        name="payments", domain_type="finance",
        ordering_service=SimpleNamespace(recorded_events=lambda _name: iter(())),
        add_event=lambda event, **_kwargs: recorded.append(event),
    )

    assert not child.connect_to_main_chain(main)
    assert child.main_chain_connection is None
    assert recorded == []


def test_manager_accepts_empty_inventory_for_new_node(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = _MetadataStorage([])
    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(lambda: storage))

    manager = HierarchyManager()

    assert manager.get_all_sub_chains() == {}


def test_organization_channel_registry_survives_manager_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter

    database_path = str(tmp_path / "hierarchy.db")
    monkeypatch.setattr(
        HierarchyManager,
        "_create_storage",
        staticmethod(lambda: SQLiteAdapter(database_path=database_path)),
    )

    first = HierarchyManager()
    first.create_organization("org-a", "org-a", admin_users=["alice"])
    first.register_organization_member(
        "org-a",
        "bob",
        {"user_id": "bob", "org_id": "org-a", "role": "member"},
        "member",
    )
    first.create_channel("shared", ["org-a"], {"write": "ADMIN"})

    first.main_chain._close_journal()
    first.transaction_manager.journal.close()
    if first.storage is not None:
        first.storage.close()

    restored = HierarchyManager()
    organization = restored.get_organization("org-a")
    assert organization is not None and organization.members["bob"]["role"] == "member"
    channel = restored.get_channel("shared")
    assert channel is not None
    assert channel.submit_event(
        {"entity_id": "item-1", "event": "created"},
        "org-a",
        submitter_user_id="bob",
    ) is False
    assert channel.submit_event(
        {"entity_id": "item-1", "event": "created"},
        "org-a",
        submitter_user_id="alice",
    ) is True

    assert channel.update_channel_policy({"write": "MEMBER"}, ["org-a"])
    restored.main_chain._close_journal()
    restored.transaction_manager.journal.close()
    if restored.storage is not None:
        restored.storage.close()
    restored_again = HierarchyManager()
    updated_channel = restored_again.get_channel("shared")
    assert updated_channel is not None
    assert updated_channel.submit_event(
        {"entity_id": "item-2", "event": "created"},
        "org-a",
        submitter_user_id="bob",
    ) is True


def test_organization_is_not_registered_when_registry_save_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FailingStorage(_MetadataStorage):
        def save_hierarchy_registry(self, _state: dict[str, object]) -> bool:
            return False

    storage = FailingStorage([])
    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(lambda: storage))
    manager = HierarchyManager()

    with pytest.raises(RuntimeError, match="Failed to persist organization registry"):
        manager.create_organization("org-a", "org-a", admin_users=["alice"])

    assert manager.get_organization("org-a") is None


def test_create_subchain_connects_before_persisting_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = _MetadataStorage([])
    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(lambda: storage))
    manager = HierarchyManager()
    calls: list[str] = []
    sub_chain = _CreatedSubChain("payments", "finance", calls)

    def store_chain(chain: object) -> bool:
        if getattr(chain, "name", None) == "payments":
            assert manager.get_sub_chain("payments") is None
            calls.append("persist")
        return True

    monkeypatch.setattr(storage, "store_chain", store_chain)
    created: dict[str, object] = {}

    def build_domain_chain(
        _name: str, _domain_type: str, metadata: dict[str, object] | None = None, **kwargs: object,
    ) -> _CreatedSubChain:
        created.update(kwargs)
        return sub_chain

    monkeypatch.setattr(
        "hierachain.domains.chains.domain_chain.DomainChain", build_domain_chain
    )

    assert manager.create_sub_chain("payments", "finance")

    assert calls == ["connect", "persist"]
    assert created["node_identity"] is manager.node_identity
    config = created["config"]
    assert isinstance(config, dict) and config["trusted_public_keys"] is manager.main_chain.trusted_public_keys
    assert manager.get_sub_chain("payments") is sub_chain


def test_create_subchain_stops_when_persistence_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = _MetadataStorage([])
    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(lambda: storage))
    manager = HierarchyManager()
    calls: list[str] = []
    sub_chain = _CreatedSubChain("payments", "finance", calls)

    def connect_and_register(main_chain: MainChain) -> bool:
        calls.append("connect")
        return main_chain.register_sub_chain(
            "payments",
            {
                "sub_chain_name": "payments",
                "domain_type": "finance",
                "connected_at": 1.0,
            },
        )

    monkeypatch.setattr(sub_chain, "connect_to_main_chain", connect_and_register)

    def store_chain(chain: object) -> bool:
        calls.append("persist")
        return getattr(chain, "name", None) != "payments"

    monkeypatch.setattr(storage, "store_chain", store_chain)
    monkeypatch.setattr(
        "hierachain.domains.chains.domain_chain.DomainChain",
        lambda _name, _domain_type, metadata=None, **_kwargs: sub_chain,
    )

    with pytest.raises(RuntimeError, match="Failed to persist sub-chain metadata: payments"):
        manager.create_sub_chain("payments", "finance")

    assert calls == ["connect", "persist", "shutdown"]
    assert manager.get_sub_chain("payments") is None
    assert "payments" not in manager.main_chain.registered_sub_chains
    assert "payments" not in manager.main_chain.sub_chain_metadata
    assert not any(
        event.get("event") == "sub_chain_registration"
        and event.get("entity_id") == "payments"
        for event in manager.main_chain.pending_events
    )


@pytest.mark.parametrize("raises", [False, True])
def test_failed_connection_does_not_persist_or_publish_subchain(
    monkeypatch: pytest.MonkeyPatch, raises: bool,
) -> None:
    storage = _MetadataStorage([])
    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(lambda: storage))
    manager = HierarchyManager()
    calls: list[str] = []
    sub_chain = _CreatedSubChain("payments", "finance", calls)

    def fail_connection(main_chain: MainChain) -> bool:
        calls.append("connect")
        if raises:
            assert main_chain.register_sub_chain("payments", {"domain_type": "finance"})
            raise RuntimeError("Failed to connect sub-chain to main chain after registration")
        return False

    monkeypatch.setattr(sub_chain, "connect_to_main_chain", fail_connection)
    monkeypatch.setattr(storage, "store_chain", lambda _chain: calls.append("persist") or True)

    with pytest.raises(RuntimeError, match="Failed to connect sub-chain to main chain"):
        manager.add_sub_chain("payments", cast(sub_chain_base.SubChain, sub_chain))

    assert calls == ["connect"]
    assert manager.get_sub_chain("payments") is None
    assert "payments" not in manager.main_chain.registered_sub_chains
    assert "payments" not in manager.main_chain.sub_chain_metadata
    assert not any(
        event.get("event") == "sub_chain_registration" and event.get("entity_id") == "payments"
        for event in manager.main_chain.pending_events
    )


def test_cross_level_failure_rolls_back_new_mainchain_registration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = _MetadataStorage([])
    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(lambda: storage))
    manager = HierarchyManager()
    calls: list[str] = []
    sub_chain = _CreatedSubChain("payments", "finance", calls)

    def connect_and_register(main_chain: MainChain) -> bool:
        calls.append("connect")
        return main_chain.register_sub_chain(
            "payments",
            {"sub_chain_name": "payments", "domain_type": "finance"},
        )

    monkeypatch.setattr(sub_chain, "connect_to_main_chain", connect_and_register)
    setattr(manager, "cross_level_sync", SimpleNamespace(
        connect_subchain=lambda _name, _chain: (_ for _ in ()).throw(
            RuntimeError("sync registration failed")
        ),
        disconnect_subchain=lambda name: calls.append(f"disconnect:{name}"),
    ))

    with pytest.raises(RuntimeError, match="sync registration failed"):
        manager.add_sub_chain("payments", cast(sub_chain_base.SubChain, sub_chain))

    assert manager.get_sub_chain("payments") is None
    assert "payments" not in manager.main_chain.registered_sub_chains
    assert calls == ["connect", "disconnect:payments"]


def test_late_registration_failure_cleans_manager_and_sync_maps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = _MetadataStorage([])
    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(lambda: storage))
    manager = HierarchyManager()
    calls: list[str] = []
    sub_chain = _CreatedSubChain("payments", "finance", calls)
    sync_calls: list[str] = []
    setattr(manager, "cross_level_sync", SimpleNamespace(
        connect_subchain=lambda name, _chain: sync_calls.append(f"connect:{name}"),
        disconnect_subchain=lambda name: sync_calls.append(f"disconnect:{name}"),
    ))
    monkeypatch.setattr(storage, "store_chain", lambda _chain: True)
    monkeypatch.setattr(
        manager.transaction_manager,
        "retry_pending",
        lambda: (_ for _ in ()).throw(RuntimeError("retry failed")),
    )

    manager.add_sub_chain("payments", cast(sub_chain_base.SubChain, sub_chain))

    assert manager.get_sub_chain("payments") is sub_chain
    assert sync_calls == ["connect:payments"]


def test_manager_restores_persisted_domain_chains_without_downgrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = _MetadataStorage([
        {"name": "payments", "chain_type": "domain", "domain_type": "finance"}
    ])
    monkeypatch.setattr(HierarchyManager, "_create_storage", staticmethod(lambda: storage))

    class RestoredDomainChain:
        def __init__(
            self, name: str, domain_type: str, **kwargs: object
        ) -> None:
            self.name: str = name
            self.domain_type: str = domain_type
            self.node_identity: NodeIdentity | None = cast(NodeIdentity | None, kwargs.get("node_identity"))
            self.config: dict[str, object] = cast(dict[str, object], kwargs.get("config") or {})

        def connect_to_main_chain(self, _main_chain: object) -> bool:
            return True

        def shutdown(self) -> None:
            pass

    monkeypatch.setattr(
        "hierachain.domains.chains.domain_chain.DomainChain", RestoredDomainChain
    )

    identity = load_node_identity()
    manager = HierarchyManager(node_identity=identity)

    restored = manager.get_sub_chain("payments")
    assert isinstance(restored, RestoredDomainChain)
    assert restored.domain_type == "finance"
    assert restored.node_identity is identity
    assert (
        restored.config["trusted_public_keys"]
        is manager.main_chain.trusted_public_keys
    )


def test_configured_postgres_failure_does_not_fall_back_to_sqlite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hierachain.adapters.database.postgres_adapter as postgres_module

    postgres = SimpleNamespace(
        _get_connection=lambda: _failing_connection(), close=lambda: None
    )
    monkeypatch.setattr(postgres_module, "PostgresAdapter", lambda **_kwargs: postgres)
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "postgres")
    monkeypatch.setenv("DATABASE_URL", DEFAULT_POSTGRES_URL)
    monkeypatch.setattr(settings, "DATABASE_URL", DEFAULT_POSTGRES_URL)

    with pytest.raises(RuntimeError, match="Configured PostgreSQL storage is unavailable"):
        HierarchyManager._create_storage()


def test_postgres_adapter_lists_subchain_inventory_with_dict_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hierachain.adapters.database.postgres_adapter import PostgresAdapter

    class CursorStub:
        def execute(self, query: str) -> None:
            assert "WHERE chain_type IN ('sub', 'domain') ORDER BY name" in query

        def fetchall(self) -> list[dict[str, str]]:
            return [
                {"name": "payments", "chain_type": "sub", "domain_type": "finance"}
            ]

    adapter = object.__new__(PostgresAdapter)
    connection = SimpleNamespace(cursor=lambda: CursorStub())

    @contextmanager
    def get_connection() -> Iterator[SimpleNamespace]:
        yield connection

    monkeypatch.setattr(adapter, "_get_connection", get_connection)

    assert adapter.list_chains() == [
        {"name": "payments", "chain_type": "sub", "domain_type": "finance"}
    ]


class _OrderingServiceStub:
    def __init__(self, *, active: bool, fail_read: bool = False) -> None:
        self.storage_handler: SimpleNamespace = SimpleNamespace(save_block=lambda *_args: True)
        self.active: bool = active
        self.fail_read: bool = fail_read
        self.stopped: bool = False

    def take_bootstrap_blocks(self) -> None:
        if self.fail_read:
            raise OSError("ordering storage unavailable")
        return None

    def wait_for_active(self, timeout: float | None) -> bool:
        assert timeout is None
        return self.active

    def shutdown(self) -> None:
        self.stopped = True


def _failing_connection() -> None:
    raise OSError("postgres unavailable")


@pytest.mark.parametrize(
    ("active", "fail_read", "message"),
    [
        (False, False, "did not become active"),
        (True, True, "ordering storage unavailable"),
    ],
)
def test_subchain_recovery_failure_is_propagated_and_stops_ordering(
    monkeypatch: pytest.MonkeyPatch,
    active: bool,
    fail_read: bool,
    message: str,
) -> None:
    service = _OrderingServiceStub(active=active, fail_read=fail_read)
    monkeypatch.setattr(
        sub_chain_base.SubChain,
        "_init_ordering_service",
        lambda self: setattr(self, "ordering_service", service),
    )

    with pytest.raises((RuntimeError, OSError), match=message):
        sub_chain_base.SubChain("payments", domain_type="finance")

    assert service.stopped


@pytest.mark.parametrize(("zk_verified", "zk_proof"), [(False, None), (True, "6d6f636b5f7a6b70" * 8)])
def test_restart_reads_proofs_stored_with_zk_fields(
    zk_verified: bool, zk_proof: str | None, isolated_chain_storage: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    add_event = MainChain.add_event

    def add_event_with_zk_fields(chain: MainChain, event: dict[str, object]) -> None:
        if event["event"] == "proof_submission":
            details = cast(dict[str, object], event["details"])
            event = {
                **event, "zk_verified": zk_verified, "zk_proof": zk_proof,
                "details": {**details, "zk_verified": zk_verified},
            }
        add_event(chain, event)

    def record(manager: HierarchyManager, event_name: str) -> str:
        chain = manager.get_sub_chain("orders")
        assert chain is not None
        chain.add_event({"entity_id": "LOT-1", "event": event_name, "details": {"zk_proof": zk_proof}})
        assert chain.flush_pending_and_finalize(timeout=15.0) is not None
        assert chain.submit_proof_to_main(manager.main_chain)
        return chain.get_latest_block().hash

    manager = HierarchyManager()
    try:
        assert manager.create_sub_chain("orders", "generic")
        with monkeypatch.context() as earlier_version:
            earlier_version.setattr(MainChain, "add_event", add_event_with_zk_fields)
            old_proof = record(manager, "created")
        stored = [event for block in manager.main_chain.chain for event in block.to_event_list()]
        assert any(event.get("zk_verified") is zk_verified for event in stored)
        stored_hashes = [block.hash for block in manager.main_chain.chain]
    finally:
        manager.close()

    restored = HierarchyManager()
    try:
        assert [block.hash for block in restored.main_chain.chain] == stored_hashes
        assert restored.main_chain.is_chain_valid()
        assert restored.main_chain.verify_proof(old_proof, "orders")
        new_proof = record(restored, "shipped")
        assert restored.main_chain.verify_proof(new_proof, "orders")
        assert restored.main_chain.proof_count == 2
        assert restored.reconcile_ledger()["status"] == "matched"
    finally:
        restored.close()


@pytest.mark.slow
def test_restart_recovers_chain_with_many_persisted_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter

    monkeypatch.setattr(
        HierarchyManager, "_create_storage",
        staticmethod(lambda: SQLiteAdapter(str(tmp_path / "large.db"))),
    )
    block_count = 1000
    manager = HierarchyManager()
    try:
        assert manager.create_sub_chain("orders", "generic")
        chain = manager.get_sub_chain("orders")
        assert chain is not None
        for index in range(block_count):
            assert chain.add_event(
                {"entity_id": f"entity-{index}", "event": "created"}
            )
            assert chain.flush_pending_and_finalize(timeout=15.0) is not None
        assert chain.get_latest_block().index >= block_count
    finally:
        manager.close()

    restored_ready = threading.Event()
    restored_holder: list[HierarchyManager | None] = [None]
    restore_errors: list[BaseException] = []

    def restore() -> None:
        try:
            restored_holder[0] = HierarchyManager()
        except BaseException as exc:
            restore_errors.append(exc)
        finally:
            restored_ready.set()

    worker = threading.Thread(target=restore)
    worker.start()
    try:
        assert restored_ready.wait(30), "Hierarchy restart exceeded 30s"
        assert not restore_errors, restore_errors
        restored = restored_holder[0]
        assert restored is not None
        restored_chain = restored.get_sub_chain("orders")
        assert restored_chain is not None
        assert restored_chain.get_latest_block().index >= block_count
    finally:
        worker.join(timeout=2)
        restored = restored_holder[0]
        if restored is not None:
            restored.close()
