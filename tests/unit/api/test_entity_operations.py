"""Entity operations and cross-chain operations through the ledger API."""

import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest

from hierachain.api.ledger import request_signature
from hierachain.api.ledger.router import ledger_router
from hierachain.config.settings import get_settings
from hierachain.core.cryptographic import KeyPair
from hierachain.domains.chains.domain_chain import DomainChain
from hierachain.hierarchical.transaction_manager import CrossChainTransactionManager
from hierachain.hierarchical.types import CrossChainState, CrossChainTransaction
from hierachain.security.verify.signature_verifier import SignatureVerifier
from tests.support.api_client import ApiSession, api_session

LEDGER = "/api/ledger"


@pytest.fixture
def api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ApiSession]:
    with api_session(tmp_path, monkeypatch, ledger_router) as session:
        manager = session.manager
        for org in ("factory", "warehouse"):
            manager.create_organization(org, org, [f"{org}-admin"])
        for chain in ("production", "storage"):
            assert manager.create_sub_chain(chain, "supply_chain")
        assert manager.assign_organization_to_chain("factory", "production")
        assert manager.assign_organization_to_chain("factory", "storage")
        assert manager.assign_organization_to_chain("warehouse", "storage")
        yield session


def _chain(api: ApiSession, name: str) -> DomainChain:
    chain = api.manager.get_sub_chain(name)
    assert isinstance(chain, DomainChain)
    return chain


def _commit(api: ApiSession, name: str = "production") -> None:
    assert _chain(api, name).flush_pending_and_finalize(timeout=10) is not None


def _register(api: ApiSession, *chains: str) -> None:
    for chain in chains:
        body = {"entity_id": "asset-1", "data": {"model": "M1"}}
        response = api.call("factory-admin", "POST", f"{LEDGER}/chains/{chain}/entities", body)
        assert response.status_code == 202, response.text
        _commit(api, chain)


def _history(api: ApiSession, name: str) -> list[dict[str, object]]:
    return list(_chain(api, name).get_entity_history("asset-1"))


def _at(value: object, *path: str) -> object:
    for key in path:
        value = cast(dict[str, object], value)[key]
    return value


def _act(api: ApiSession, body: object, user: str = "factory-admin") -> int:
    return api.call(user, "POST", f"{LEDGER}/chains/production/entities/asset-1/actions", body).status_code


def _state(api: ApiSession) -> dict[str, object]:
    response = api.call("factory-admin", "GET", f"{LEDGER}/chains/production/entities/asset-1")
    assert response.status_code == 200, response.text
    return response.json()["state"]


def test_entity_lifecycle_enforces_the_chain_rules(api: ApiSession) -> None:
    assert _act(api, {"action": "start_operation", "operation_type": "assembly"}) == 404
    _register(api, "production")
    assert api.call(
        "factory-admin", "POST", f"{LEDGER}/chains/production/entities", {"entity_id": "asset-1"}
    ).status_code == 409
    assert _state(api)["model"] == "M1"

    forbidden = {"action": "start_operation", "operation_type": "assembly", "details": {"wallet": "w"}}
    assert _act(api, forbidden) == 422
    unknown = api.call("factory-admin", "POST", f"{LEDGER}/chains/production/entities/asset-1/actions", {"action": "x"})
    assert [error["type"] for error in unknown.json()["detail"]] == ["union_tag_invalid"]
    assert _act(api, {"action": "complete_operation", "operation_type": "assembly"}) == 409
    assert _act(api, {"action": "start_operation", "operation_type": "assembly"}) == 202
    assert _act(api, {"action": "start_operation", "operation_type": "painting"}) == 409
    _commit(api)
    assert _state(api)["current_operation"] == "assembly"
    assert _act(api, {"action": "complete_operation", "operation_type": "painting"}) == 409
    assert _act(api, {"action": "complete_operation", "operation_type": "assembly"}) == 202
    _commit(api)

    approval = {"action": "approve", "approval_type": "release", "approval_status": "approved"}
    assert _act(api, approval) == 409
    assert _act(api, {
        "action": "quality_check", "check_type": "visual", "check_result": "passed",
        "details": {"inspector_id": "somebody-else", "submitted_by": "somebody-else"},
    }) == 202
    _commit(api)
    assert _act(api, approval) == 202
    assert _act(api, {"action": "update_status", "status": "released", "reason": "done"}) == 202
    _commit(api)
    state = _state(api)
    assert (state["status"], _at(state, "approvals", "release", "status")) == ("released", "approved")
    check = next(
        event["details"] for event in _history(api, "production")
        if event["event"] == "quality_check"
    )
    assert (_at(check, "inspector_id"), _at(check, "submitted_by")) == ("factory-admin", "factory-admin")


def test_repeated_release_does_not_break_the_entity_state(api: ApiSession) -> None:
    _register(api, "production")
    resource = {"action": "allocate_resource", "resource_type": "machine", "resource_id": "M-7"}
    assert _act(api, {**resource, "allocation_type": "released"}) == 409
    assert _act(api, resource) == 202
    _commit(api)
    assert _state(api)["allocated_resources"] == ["M-7"]
    assert _act(api, {**resource, "allocation_type": "released"}) == 202
    assert _act(api, {**resource, "allocation_type": "released"}) == 202
    _commit(api)

    chain = _chain(api, "production")
    chain.add_event({"entity_id": "asset-1", "event": "approval", "details": {"approval_status": "approved"}})
    _commit(api)
    assert chain.domain_projection_healthy
    assert _state(api)["allocated_resources"] == []
    assert chain.rebuild_domain_state()


@pytest.mark.parametrize(("user", "body", "expected"), [
    ("warehouse-admin", {"action": "start_operation", "operation_type": "assembly"}, 403),
    ("factory-admin", {"action": "quality_check", "check_type": "visual", "check_result": "great"}, 422),
    ("factory-admin", {"action": "unknown"}, 422),
    ("factory-admin", {
        "action": "quality_check", "check_type": "visual", "check_result": "passed", "inspector_id": "x",
    }, 422),
    ("factory-admin", {"action": "start_operation", "operation_type": "x", "details": {"v": "a" * 1048577}}, 422),
])
def test_entity_action_validation(api: ApiSession, user: str, body: object, expected: int) -> None:
    assert _act(api, body, user) == expected


def _cross_chain(**changes: object) -> dict[str, object]:
    return {
        "source_chain": "production", "destination_chain": "storage", "entity_id": "asset-1",
        "operation_type": "handover", "details": {"batch": 7}, **changes,
    }


def test_cross_chain_operation_is_recorded_once_on_both_chains(
    api: ApiSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    committed = threading.Event()
    set_state = CrossChainTransactionManager._set_state

    def observe(manager: CrossChainTransactionManager, record: CrossChainTransaction, state: CrossChainState) -> None:
        set_state(manager, record, state)
        if state is CrossChainState.COMMITTED:
            committed.set()

    monkeypatch.setattr(CrossChainTransactionManager, "_set_state", observe)
    _register(api, "production", "storage")
    body = _cross_chain(operation_id=str(uuid4()))
    started = api.call("factory-admin", "POST", f"{LEDGER}/cross-chain-operations", body)
    assert started.status_code == 202, started.text
    assert started.json()["operation_id"] == body["operation_id"]

    path = f"{LEDGER}/cross-chain-operations/{body['operation_id']}"
    assert committed.wait(timeout=20)
    assert api.call("factory-admin", "GET", path).json()["state"] == "committed"

    repeated = api.call("factory-admin", "POST", f"{LEDGER}/cross-chain-operations", body)
    assert repeated.json()["state"] == "committed"
    changed = {**body, "operation_type": "return"}
    assert api.call("factory-admin", "POST", f"{LEDGER}/cross-chain-operations", changed).status_code == 409
    for name in ("production", "storage"):
        _chain(api, name).flush_pending_and_finalize(timeout=10)
        events = [event["event"] for event in _history(api, name)]
        assert events == ["entity_registration", "operation_start", "operation_complete"]
    assert api.call("warehouse-admin", "GET", path).status_code == 403


@pytest.mark.parametrize(("user", "changes", "expected"), [
    ("warehouse-admin", {}, 403),
    ("factory-admin", {"destination_chain": "production"}, 422),
    ("factory-admin", {"destination_chain": "ghost"}, 404),
])
def test_cross_chain_operation_checks_both_chains(
    api: ApiSession, user: str, changes: dict[str, object], expected: int,
) -> None:
    response = api.call(user, "POST", f"{LEDGER}/cross-chain-operations", _cross_chain(**changes))
    assert response.status_code == expected, response.text


def test_cross_chain_operation_rolls_back_when_one_chain_refuses(api: ApiSession) -> None:
    _register(api, "production")
    response = api.call("factory-admin", "POST", f"{LEDGER}/cross-chain-operations", _cross_chain())
    assert response.json()["state"] == "rolled_back"
    assert "storage" in response.json()["error_message"]
    assert len(_history(api, "production")) == 1
    assert api.call("factory-admin", "GET", f"{LEDGER}/cross-chain-operations/{uuid4()}").status_code == 404


def test_production_requires_a_trusted_signature_bound_to_the_entity(
    api: ApiSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _register(api, "production")
    keys = KeyPair.generate()
    trusted = tmp_path / "trusted.json"
    trusted.write_text(json.dumps({"device-1": keys.public_key}))
    monkeypatch.setattr(request_signature, "_trusted_sender_keys", None)
    monkeypatch.setenv("HRC_ENV", "production")
    monkeypatch.setenv("HRC_AUTH_ENABLED", "true")
    monkeypatch.setattr(get_settings(), "BLOCK_TRUSTED_KEYS_FILE", str(trusted))

    body = {"action": "start_operation", "operation_type": "assembly", "sender": keys.public_key}
    assert _act(api, {"action": "start_operation", "operation_type": "assembly"}) == 422

    def signed(entity_id: str) -> dict[str, object]:
        content = {**body, "chain_name": "production", "entity_id": entity_id}
        return {**body, "signature": keys.sign(SignatureVerifier.get_canonical_bytes(content))}

    assert _act(api, signed("asset-2")) == 422
    assert _act(api, signed("asset-1")) == 202
    _commit(api)
    event = _history(api, "production")[-1]
    recorded = _at(event, "details", "operation_details", "signed_request")
    assert _at(recorded, "signed_by") == keys.public_key
    signed_content = {
        **cast(dict[str, object], _at(recorded, "content")),
        "sender": _at(recorded, "signed_by"), "signature": _at(recorded, "signature"),
    }
    assert SignatureVerifier().verify_event_signature(signed_content, keys.public_key)
