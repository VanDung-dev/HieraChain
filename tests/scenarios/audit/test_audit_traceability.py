"""End-to-end audit trail: one entity traced across two sub-chains,
anchored into the main chain, with tamper evidence on the anchored block.
"""

import copy
from typing import cast

from hierachain.core.block import Block
from hierachain.domains.utils.entity_tracer import EntityTracer
from hierachain.hierarchical import HierarchyManager

ENTITY_ID = "LOT-001"


def test_entity_traceable_across_sub_chains_and_anchored_in_main_chain(
    isolated_api_hierarchy: None,
) -> None:
    manager = HierarchyManager()
    try:
        assert manager.create_sub_chain("supply_chain", "supply_chain")
        assert manager.create_sub_chain("quality_chain", "supply_chain")

        supply = manager.get_sub_chain("supply_chain")
        quality = manager.get_sub_chain("quality_chain")
        assert supply is not None and quality is not None

        assert supply.register_entity(ENTITY_ID, {"origin": "plant-A"})
        assert quality.register_entity(ENTITY_ID, {"lab": "lab-7"})
        assert supply.flush_pending_and_finalize(timeout=10.0) is not None
        assert quality.flush_pending_and_finalize(timeout=10.0) is not None

        assert manager.start_operation(
            "supply_chain", ENTITY_ID, "production_start", {"quantity": 100}
        )
        assert manager.start_operation(
            "quality_chain", ENTITY_ID, "production_start", {"quantity": 100}
        )

        assert supply.flush_pending_and_finalize(timeout=10.0) is not None
        assert quality.flush_pending_and_finalize(timeout=10.0) is not None

        for chain in (supply, quality):
            events = chain.get_events_by_entity(ENTITY_ID)
            assert any(event["event"] == "operation_start" for event in events)

        assert manager.submit_proof_to_main_chain("supply_chain")
        assert manager.submit_proof_to_main_chain("quality_chain")

        for chain_name, chain in (
            ("supply_chain", supply),
            ("quality_chain", quality),
        ):
            proofs = manager.main_chain.get_proofs_by_sub_chain(chain_name)
            assert proofs, f"no main-chain proof anchored for {chain_name}"
            latest_hash = chain.get_latest_block().hash
            assert any(str(row.get("proof_hash")) == latest_hash for row in proofs)

        trace = cast(dict[str, object], EntityTracer(manager).trace_entity(ENTITY_ID))
        assert trace["found"] is True
        assert set(cast(list[str], trace["chains"])) == {"supply_chain", "quality_chain"}
        assert cast(int, trace["total_events"]) >= 4
        chain_details = cast(dict[str, object], trace["chain_details"])
        for chain_name in ("supply_chain", "quality_chain"):
            details = cast(dict[str, object], chain_details[chain_name])
            assert "operation_start" in cast(list[str], details["event_types"])

        latest = supply.get_latest_block()
        tampered_events = copy.deepcopy(latest.to_event_list())
        for event in tampered_events:
            event_details = event.get("details")
            if isinstance(event_details, dict):
                event_details["quantity"] = 999
        tampered = Block(
            index=latest.index,
            previous_hash=latest.previous_hash,
            timestamp=latest.timestamp,
            events=tampered_events,
            nonce=latest.nonce,
            creator_id=latest.creator_id,
        )
        assert tampered.hash != latest.hash
    finally:
        manager.close()
