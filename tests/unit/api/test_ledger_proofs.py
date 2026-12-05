"""Regression coverage for proof submission through the hierarchy manager."""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from hierachain.api.ledger.proofs import submit_proof
from hierachain.cluster.cross_level_sync_types import ProofAnchorConflict


def test_submit_proof_uses_manager_result() -> None:
    direct_submit = Mock(return_value=True)
    tip = SimpleNamespace(hash="requested")
    sub_chain = SimpleNamespace(
        name="orders", chain=[tip], get_latest_block=lambda: tip, submit_proof_to_main=direct_submit,
    )
    manager = SimpleNamespace(
        get_sub_chain=lambda _name: sub_chain,
        get_main_chain=lambda: object(),
        submit_proof_to_main_chain=Mock(return_value=False),
    )

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(submit_proof("orders", manager))

    assert exc_info.value.status_code == 500
    manager.submit_proof_to_main_chain.assert_called_once_with("orders")
    direct_submit.assert_not_called()


@pytest.mark.parametrize("detect_in_manager", [True, False])
def test_submit_proof_refuses_a_receipt_for_another_tip(detect_in_manager: bool) -> None:
    tip = SimpleNamespace(hash="requested")
    sub_chain = SimpleNamespace(chain=[tip], get_latest_block=lambda: tip)
    main_chain = SimpleNamespace(latest_proofs={
        "orders": {"proof_id": "old", "proof_hash": "previous", "block_index": 3},
    })
    submission = Mock(return_value=True)
    if detect_in_manager:
        submission.side_effect = ProofAnchorConflict("A different block is already anchored")
    manager = SimpleNamespace(
        get_sub_chain=lambda _name: sub_chain,
        get_main_chain=lambda: main_chain,
        submit_proof_to_main_chain=submission,
    )

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(submit_proof("orders", manager))

    assert exc_info.value.status_code == 409
    assert main_chain.latest_proofs["orders"]["proof_id"] == "old"
