import asyncio
import json
from pathlib import Path

import pytest
from fastapi import Response

from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter
from hierachain.api.ledger.proofs import submit_proof
from hierachain.config.settings import settings
from hierachain.domains.chains.domain_chain import DomainChain
from hierachain.hierarchical.hierarchy_manager.base import HierarchyManager
from hierachain.hierarchical.sub_chain import SubChain
from tests.support.clock import ManualClock
from tests.support.federation_network import FederationNetwork, configured_network

NODE_IDS = ("node-a", "node-b", "node-c", "node-d")


@pytest.fixture
def network(
    isolated_chain_storage: None, manual_clock: ManualClock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> FederationNetwork:
    monkeypatch.setattr(settings, "BLOCK_INTERVAL", 0.001)
    return configured_network(manual_clock, tmp_path, monkeypatch, NODE_IDS)


def test_queued_proof_is_acknowledged_once_the_federation_finalizes_it(network: FederationNetwork) -> None:
    main_chain = network.chains["node-a"]
    storage = SQLiteAdapter(database_path="main.db")
    assert storage.store_chain(main_chain)
    main_chain.bind_proof_storage(storage)
    orders = DomainChain("orders", "generic")
    try:
        assert orders.connect_to_main_chain(main_chain)
        orders.add_event({"entity_id": "entity-1", "event": "created"})
        network.clock.advance(1)
        assert orders.flush_pending_and_finalize(timeout=5.0) is not None
        manager = HierarchyManager.__new__(HierarchyManager)
        manager.sub_chains = {"orders": orders}
        manager.main_chain = main_chain
        manager.cross_level_sync = None
        tip = orders.get_latest_block()

        answer = Response()
        queued = asyncio.run(submit_proof("orders", answer, manager))
        assert (answer.status_code, queued.proof_hash, queued.main_chain_block_index) == (202, tip.hash, None)
        orders.configure_proof_submission(0, True)
        assert orders.auto_submit_proof_if_needed() is False
        assert sum(event["event"] == "proof_submission" for event in main_chain.pending_events) == 1

        network.run(80)

        assert main_chain.proof_count == 1
        assert main_chain.verify_proof(tip.hash, "orders")
        assert orders.auto_submit_proof_if_needed() is True
        assert orders.last_proof_block_index == tip.index
        final = Response()
        anchored = asyncio.run(submit_proof("orders", final, manager))
        assert final.status_code != 202
        assert anchored.main_chain_block_index is not None
        assert anchored.proof_hash == tip.hash
    finally:
        orders.shutdown()
        main_chain._close_journal()
        storage.close()


def test_stored_membership_must_match_the_configuration(
    network: FederationNetwork, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = SQLiteAdapter(database_path="main.db")
    try:
        network.chains["node-a"].bind_proof_storage(storage)
        members = {node_id: network.keys[node_id] for node_id in NODE_IDS[:3]}
        monkeypatch.setenv("HRC_POF_VALIDATORS", json.dumps({
            node_id: {"public_key": pair.public_key} for node_id, pair in members.items()
        }))
        smaller = FederationNetwork(network.clock, str(tmp_path / "trusted.json"), members)

        with pytest.raises(RuntimeError, match="does not match the federation members"):
            smaller.chains["node-a"].bind_proof_storage(storage)
    finally:
        storage.close()


def test_sub_chain_accepts_only_single_node_consensus(isolated_chain_storage: None) -> None:
    with pytest.raises(ValueError, match="Sub-Chains use proof_of_authority"):
        SubChain("orders", "generic", config={"consensus_type": "proof_of_federation"})
