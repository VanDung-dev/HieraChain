"""Channel changes and private data need endorsements from authenticated organizations."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from hierachain.api.business.router import business_router
from hierachain.hierarchical.channel import ChannelStatus
from tests.support.api_client import ApiSession, api_session
from tests.support.infra import load_registry_snapshot, require_channel, require_registry_storage

CHANNEL = "/api/business/channels/trade"
ORGS = ("org-a", "org-b", "org-c")


@pytest.fixture
def api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ApiSession]:
    with api_session(tmp_path, monkeypatch, business_router) as session:
        for org in (*ORGS, "org-d"):
            organization = session.manager.create_organization(org, org, [f"admin-{org}"])
            assert organization.org_id == org
            session.manager.register_organization_member(
                org, f"member-{org}", {"user_id": f"member-{org}", "org_id": org, "role": "member"}, "member",
            )
        channel = session.manager.create_channel("trade", list(ORGS))
        assert channel.create_private_collection("prices", ["org-a", "org-b"], {"block_to_purge": 0})
        yield session


def _propose(api: ApiSession, org: str, body: object) -> dict[str, object]:
    response = api.call(f"admin-{org}", "POST", f"{CHANNEL}/organizations/{org}/proposals", body)
    assert response.status_code == 200, response.text
    return response.json()


def _endorse(api: ApiSession, org: str, proposal: dict[str, object]) -> dict[str, object]:
    path = f"{CHANNEL}/organizations/{org}/proposals/{proposal['proposal_id']}/endorsements"
    response = api.call(f"admin-{org}", "POST", path)
    assert response.status_code == 200, response.text
    return response.json()


def _restart(api: ApiSession) -> None:
    storage = require_registry_storage(api.manager)
    state = load_registry_snapshot(storage)
    api.manager._registry_state = None
    api.manager._apply_hierarchy_registry(state)


def test_channel_changes_apply_only_after_a_majority_of_organizations(api: ApiSession) -> None:
    channel = require_channel(api.manager, "trade")
    suspend = _propose(api, "org-a", {"action": "suspend", "parameters": {"reason": "audit"}})
    assert suspend["status"] == "pending"
    assert _endorse(api, "org-a", suspend)["status"] == "pending"
    assert channel.status is ChannelStatus.ACTIVE

    _restart(api)
    listed = api.call("member-org-c", "GET", f"{CHANNEL}/proposals").json()
    assert [item["proposal_id"] for item in listed] == [suspend["proposal_id"]]

    assert _endorse(api, "org-b", suspend)["status"] == "applied"
    assert channel.status is ChannelStatus.SUSPENDED
    assert api.call("admin-org-a", "GET", f"{CHANNEL}/proposals").json() == []
    saved = load_registry_snapshot(require_registry_storage(api.manager))["channels"]["trade"]
    assert saved["status"] == "suspended"
    assert saved["proposals"] == {}

    resume = _propose(api, "org-c", {"action": "resume"})
    assert _endorse(api, "org-a", resume)["status"] == "applied"
    policy = _propose(api, "org-a", {"action": "update_policy", "parameters": {"write": "MEMBER"}})
    assert _endorse(api, "org-c", policy)["status"] == "applied"
    assert channel.status is ChannelStatus.ACTIVE
    assert (channel.policy.write_policy, channel.policy.endorsement_policy) == ("MEMBER", "MAJORITY")


def test_organizations_join_and_leave_by_endorsement(api: ApiSession) -> None:
    channel = require_channel(api.manager, "trade")
    assert api.call("admin-org-d", "GET", CHANNEL).status_code == 404
    join = _propose(api, "org-a", {"action": "add_organization", "parameters": {"organization_id": "org-d"}})
    assert _endorse(api, "org-b", join)["status"] == "applied"
    assert api.call("admin-org-d", "GET", CHANNEL).json()["organizations"] == [*ORGS, "org-d"]

    leave = _propose(api, "org-b", {"action": "remove_organization", "parameters": {"organization_id": "org-b"}})
    assert _endorse(api, "org-a", leave)["status"] == "pending"
    assert _endorse(api, "org-c", leave)["status"] == "applied"
    assert set(channel.organizations) == {"org-a", "org-c", "org-d"}
    assert set(channel.private_collections["prices"].organizations) == {"org-a"}
    assert api.call("admin-org-b", "GET", CHANNEL).status_code == 404


@pytest.mark.parametrize(("user", "org", "body", "expected"), [
    ("member-org-a", "org-a", {"action": "suspend"}, 403),
    ("admin-org-a", "org-b", {"action": "suspend"}, 403),
    ("admin-org-d", "org-a", {"action": "suspend"}, 404),
    ("admin-org-a", "org-a", {"action": "resume"}, 409),
    ("admin-org-a", "org-a", {"action": "add_organization", "parameters": {"organization_id": "org-b"}}, 409),
    ("admin-org-a", "org-a", {"action": "add_organization", "parameters": {"organization_id": "ghost"}}, 404),
    ("admin-org-a", "org-a", {"action": "remove_organization", "parameters": {"organization_id": "org-d"}}, 409),
    ("admin-org-a", "org-a", {"action": "update_policy", "parameters": {"write": "NOBODY"}}, 422),
    ("admin-org-a", "org-a", {"action": "update_policy", "parameters": {}}, 422),
    ("admin-org-a", "org-a", {"action": "suspend", "endorsements": ["org-b", "org-c"]}, 422),
])
def test_proposal_rules(api: ApiSession, user: str, org: str, body: object, expected: int) -> None:
    response = api.call(user, "POST", f"{CHANNEL}/organizations/{org}/proposals", body)
    assert response.status_code == expected, response.text
    assert require_channel(api.manager, "trade").status is ChannelStatus.ACTIVE
    assert len(require_channel(api.manager, "trade").proposals) == 0


def test_endorsement_stops_counting_when_the_endorser_loses_the_role(api: ApiSession) -> None:
    suspend = _propose(api, "org-a", {"action": "suspend"})
    organization = api.manager.get_organization("org-a")
    assert organization is not None
    member = organization.members["admin-org-a"]
    member["role"] = member["identity"]["role"] = "member"

    assert _endorse(api, "org-b", suspend)["status"] == "pending"
    assert _endorse(api, "org-c", suspend)["status"] == "applied"


def test_only_the_proposing_organization_withdraws(api: ApiSession) -> None:
    suspend = _propose(api, "org-a", {"action": "suspend"})
    path = "{}/organizations/{}/proposals/{}"
    assert api.call(
        "admin-org-b", "DELETE", path.format(CHANNEL, "org-b", suspend["proposal_id"])
    ).status_code == 403
    assert api.call(
        "admin-org-a", "DELETE", path.format(CHANNEL, "org-a", suspend["proposal_id"])
    ).status_code == 204
    assert require_channel(api.manager, "trade").proposals == {}


def test_failed_storage_keeps_the_proposal_and_the_channel(api: ApiSession, monkeypatch: pytest.MonkeyPatch) -> None:
    channel = require_channel(api.manager, "trade")
    suspend = _propose(api, "org-a", {"action": "suspend"})
    monkeypatch.setattr(channel, "_persist_registry", lambda: False)
    path = f"{CHANNEL}/organizations/org-b/proposals/{suspend['proposal_id']}/endorsements"

    assert api.call("admin-org-b", "POST", path).status_code == 503
    assert channel.status is ChannelStatus.ACTIVE
    assert list(channel.proposals[str(suspend["proposal_id"])]["endorsements"]) == ["org-a"]


def _data(org: str, key: str = "steel") -> str:
    return f"{CHANNEL}/organizations/{org}/private-collections/prices/data/{key}"


def test_private_value_is_committed_by_a_second_organization(api: ApiSession) -> None:
    written = api.call("admin-org-a", "PUT", _data("org-a"), {"value": {"terms": "sealed-10"}})
    assert written.status_code == 200, written.text
    assert written.headers["cache-control"] == "no-store"
    assert written.json()["committed"] is None
    _restart(api)

    pending = api.call("admin-org-b", "GET", _data("org-b")).json()["pending"]
    assert [(item["value"], item["endorsements"]) for item in pending] == [({"terms": "sealed-10"}, ["org-a"])]
    endorsement = {"value_hash": pending[0]["value_hash"]}
    committed = api.call("admin-org-b", "POST", _data("org-b") + "/endorsements", endorsement).json()
    assert committed["pending"] == []
    assert committed["committed"]["value"] == {"terms": "sealed-10"}
    assert committed["committed"]["endorsements"] == ["org-a", "org-b"]

    _restart(api)
    assert api.call("member-org-a", "GET", _data("org-a")).json() == committed
    saved = load_registry_snapshot(require_registry_storage(api.manager))
    assert "sealed-10" not in str(saved["channels"]["trade"]["private_collections"]["prices"]["data_store"])


def test_competing_private_values_do_not_block_each_other(api: ApiSession) -> None:
    api.call("admin-org-a", "PUT", _data("org-a"), {"value": 1})
    replaced = api.call("admin-org-a", "PUT", _data("org-a"), {"value": 2}).json()
    assert [item["value"] for item in replaced["pending"]] == [2]
    rival = api.call("admin-org-b", "PUT", _data("org-b"), {"value": 3}).json()
    assert [item["value"] for item in rival["pending"]] == [2, 3]
    agreed = api.call("admin-org-b", "PUT", _data("org-b"), {"value": 2}).json()
    assert agreed["committed"]["value"] == 2
    assert agreed["pending"] == []


@pytest.mark.parametrize(("user", "org", "method", "expected"), [
    ("admin-org-c", "org-c", "PUT", 404),
    ("admin-org-c", "org-c", "GET", 404),
    ("admin-org-c", "org-a", "GET", 403),
    ("member-org-a", "org-a", "PUT", 403),
    ("admin-org-d", "org-d", "GET", 404),
])
def test_private_data_access(api: ApiSession, user: str, org: str, method: str, expected: int) -> None:
    api.call("admin-org-a", "PUT", _data("org-a"), {"value": 1})
    body = {"value": 1} if method == "PUT" else None
    assert api.call(user, method, _data(org), body).status_code == expected


def test_suspended_channel_rejects_private_writes_but_still_reads(api: ApiSession) -> None:
    api.call("admin-org-a", "PUT", _data("org-a"), {"value": 1})
    _endorse(api, "org-b", _propose(api, "org-a", {"action": "suspend"}))
    assert api.call("admin-org-b", "PUT", _data("org-b"), {"value": 1}).status_code == 403
    assert api.call("admin-org-b", "GET", _data("org-b")).status_code == 200


def test_failed_storage_keeps_the_pending_value(api: ApiSession, monkeypatch: pytest.MonkeyPatch) -> None:
    api.call("admin-org-a", "PUT", _data("org-a"), {"value": 1})
    collection = require_channel(api.manager, "trade").private_collections["prices"]
    monkeypatch.setattr(collection, "_persist", lambda: False)

    assert api.call("admin-org-b", "PUT", _data("org-b"), {"value": 1}).status_code == 503
    record = api.call("admin-org-b", "GET", _data("org-b")).json()
    assert record["committed"] is None
    assert [item["endorsements"] for item in record["pending"]] == [["org-a"]]
