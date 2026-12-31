"""
Channel — secure data channel providing complete isolation between organizations.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from _thread import RLock
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from functools import wraps
from typing import TYPE_CHECKING, Callable, Concatenate, ParamSpec, TypedDict, TypeVar, cast

from hierachain.core.block import Block
from hierachain.core.event_contract import new_event_id
from hierachain.hierarchical.channel.governance import (
    MAX_PENDING_PROPOSALS,
    ChannelAction,
    ChannelConflict,
    ChannelProposal,
    OrganizationLookup,
    check_change,
    merged_policy,
)
from hierachain.hierarchical.channel.ledger import ChannelLedger, ChannelLedgerSnapshot
from hierachain.hierarchical.channel.policy import ChannelPolicy
from hierachain.hierarchical.channel.query import (
    _build_query_expression,
    _create_query_filter,
)
from hierachain.hierarchical.channel.types import (
    ChannelEventResult,
    ChannelEventStatistics,
    ChannelEventStatus,
    ChannelStatus,
    Organization,
    member_role,
)
from hierachain.hierarchical.federation_records import FEDERATION_EVENT

if TYPE_CHECKING:
    from hierachain.core.identity_loader import NodeIdentity
    from hierachain.hierarchical.private_data import PrivateCollection, PrivateDataRecord

logger = logging.getLogger(__name__)

_Params = ParamSpec("_Params")
_Result = TypeVar("_Result")


def _registry_operation(
    method: Callable[Concatenate[Channel, _Params], _Result],
) -> Callable[Concatenate[Channel, _Params], _Result]:
    """Admin operation: registry lock outermost, then the per-channel lock.

    Lock ordering everywhere in the hierarchy is registry -> channel;
    persist callbacks re-acquire the registry lock reentrantly on this thread.
    """
    @wraps(method)
    def wrapped(self: Channel, *args: _Params.args, **kwargs: _Params.kwargs) -> _Result:
        with self._registry_lock:
            if self._in_registry_operation:
                return method(self, *args, **kwargs)
            if self._refresh_registry is not None:
                self._refresh_registry()
            self._in_registry_operation = True
            try:
                with self._lock:
                    self._refresh_ledger()
                    return method(self, *args, **kwargs)
            finally:
                self._in_registry_operation = False
    return wrapped


def _channel_operation(
    method: Callable[Concatenate[Channel, _Params], _Result],
) -> Callable[Concatenate[Channel, _Params], _Result]:
    """Hot/read operation: refresh registry briefly, then hold only the channel lock."""
    @wraps(method)
    def wrapped(self: Channel, *args: _Params.args, **kwargs: _Params.kwargs) -> _Result:
        self._refresh_registry_short()
        with self._lock:
            self._refresh_ledger()
            return method(self, *args, **kwargs)
    return wrapped


def _member_role(organization: Organization, user_id: str) -> str | None:
    return member_role(organization.member_registry, organization.org_id, user_id)


def _load_private_collections(
    organizations: dict[str, Organization], state: Mapping[str, object],
    *, channel_id: str | None = None, allow_legacy_keys: bool = True,
) -> dict[str, PrivateCollection]:
    from hierachain.hierarchical.private_data import PrivateCollection

    if not isinstance(state, dict):
        raise RuntimeError("Invalid private collections snapshot")
    restored: dict[str, PrivateCollection] = {}
    for name, payload in state.items():
        if not isinstance(name, str) or not isinstance(payload, dict):
            raise RuntimeError("Invalid private collection snapshot")
        if not allow_legacy_keys and "encryption_key" in payload:
            raise RuntimeError("Private collection snapshot contains an unwrapped key")
        members = {
            org_id: organizations[org_id]
            for org_id in payload.get("organizations", [])
            if org_id in organizations
        }
        restored[name] = PrivateCollection.restore(name, members, payload, channel_id=channel_id)
    return restored


class ChannelInfo(TypedDict):
    channel_id: str
    status: str
    organizations: list[str]
    private_collections: list[str]
    created_at: float
    last_activity: float
    ledger_height: int
    configuration: dict[str, object]
    statistics: ChannelEventStatistics


class Channel:
    def __init__(
        self,
        channel_id: str,
        organizations: list[Organization],
        policy_config: Mapping[str, object],
        *,
        node_identity: NodeIdentity | None = None,
        trusted_public_keys: dict[str, bytes] | None = None,
    ) -> None:
        self.channel_id: str = channel_id
        self.organizations: dict[str, Organization] = {org.org_id: org for org in organizations}
        self.policy: ChannelPolicy = ChannelPolicy(policy_config)
        self.private_collections: dict[str, PrivateCollection] = {}
        self._lock: RLock = threading.RLock()
        self.ledger: ChannelLedger = ChannelLedger(node_identity, trusted_public_keys, channel_id, lock=self._lock)
        self.ledger.bind_commit_hook(self._on_ledger_block_committed)
        self.status: ChannelStatus = ChannelStatus.ACTIVE
        self._persist_registry: Callable[[], bool] | None = None
        self._refresh_registry: Callable[[], None] | None = None
        self._registry_lock: RLock = threading.RLock()
        self._in_registry_operation: bool = False
        self.proposals: dict[str, ChannelProposal] = {}
        self._finalization_timer: threading.Timer | None = None
        self._finalization_stopped: bool = False

        self.created_at: float = time.time()
        self.last_activity: float = time.time()
        self.configuration: dict[str, object] = {
            "block_size": policy_config.get("block_size", 500),
            "batch_timeout": policy_config.get("batch_timeout", 2.0),
            "max_message_size": policy_config.get("max_message_size", 1048576),
        }

        self.event_statistics: ChannelEventStatistics = {
            "total_events": 0,
            "events_by_type": {},
            "events_by_org": {org_id: 0 for org_id in self.organizations.keys()},
        }

    @_registry_operation
    def add_organization(
        self, organization: Organization, endorsements: list[str]
    ) -> bool:
        valid_endorsements = [e for e in endorsements if e in self.organizations]
        if len(valid_endorsements) != len(endorsements):
            return False
        if not self.policy.evaluate_endorsement(
            endorsements,
            len(self.organizations),
            eligible_org_ids=set(self.organizations),
        ):
            return False

        self.organizations[organization.org_id] = organization
        self.event_statistics["events_by_org"][organization.org_id] = 0

        def rollback() -> None:
            self.organizations.pop(organization.org_id, None)
            self.event_statistics["events_by_org"].pop(
                organization.org_id, None
            )

        if not self._persist_or_rollback(rollback):
            return False

        self._log_channel_event(
            "organization_added",
            {
                "org_id": organization.org_id,
                "org_name": organization.name,
                "endorsed_by": valid_endorsements,
            },
        )

        return True

    @_registry_operation
    def remove_organization(self, org_id: str, endorsements: list[str]) -> bool:
        if org_id not in self.organizations:
            return False

        remaining_orgs = len(self.organizations) - 1
        if any(
            endorsement not in self.organizations or endorsement == org_id
            for endorsement in endorsements
        ):
            return False
        eligible_org_ids = set(self.organizations) - {org_id}
        if not self.policy.evaluate_endorsement(
            endorsements, remaining_orgs, eligible_org_ids=eligible_org_ids
        ):
            return False

        org_info = self.organizations.pop(org_id)
        events_by_org = self.event_statistics["events_by_org"]
        event_count = events_by_org.pop(org_id, None)

        def rollback() -> None:
            self.organizations[org_id] = org_info
            if event_count is not None:
                events_by_org[org_id] = event_count

        if not self._persist_or_rollback(rollback):
            return False

        for collection in self.private_collections.values():
            collection.remove_organization(org_id)

        self._log_channel_event(
            "organization_removed",
            {"org_id": org_id, "org_name": org_info.name, "endorsed_by": endorsements},
        )

        return True

    def _require_admin(self, org_id: str, user_id: str) -> None:
        if not self._is_admin(org_id, user_id):
            raise PermissionError("Only an administrator of a channel organization can manage the channel")

    def _is_admin(self, org_id: str, user_id: str) -> bool:
        organization = self.organizations.get(org_id)
        return organization is not None and _member_role(organization, user_id) == "admin"

    @_registry_operation
    def propose_change(
        self, action: ChannelAction, parameters: Mapping[str, object], org_id: str, user_id: str,
        find_organization: OrganizationLookup,
    ) -> tuple[ChannelProposal, bool]:
        self._require_admin(org_id, user_id)
        if any(item["action"] == action and item["parameters"] == parameters for item in self.proposals.values()):
            raise ChannelConflict("The same change is already proposed")
        if len(self.proposals) >= MAX_PENDING_PROPOSALS:
            raise ChannelConflict("The channel has too many pending proposals")
        return self._endorse_change({
            "proposal_id": uuid.uuid4().hex,
            "action": action,
            "parameters": dict(parameters),
            "proposed_by": org_id,
            "endorsements": {},
            "created_at": time.time(),
        }, org_id, user_id, find_organization)

    @_registry_operation
    def endorse_change(
        self, proposal_id: str, org_id: str, user_id: str, find_organization: OrganizationLookup,
    ) -> tuple[ChannelProposal, bool]:
        self._require_admin(org_id, user_id)
        return self._endorse_change(self.proposals[proposal_id], org_id, user_id, find_organization)

    @_registry_operation
    def withdraw_change(self, proposal_id: str, org_id: str, user_id: str) -> None:
        self._require_admin(org_id, user_id)
        proposal = self.proposals[proposal_id]
        if proposal["proposed_by"] != org_id and proposal["proposed_by"] in self.organizations:
            raise PermissionError("Only the proposing organization can withdraw a proposal")
        self._save_proposals({key: item for key, item in self.proposals.items() if key != proposal_id})

    @_channel_operation
    def pending_changes(self) -> list[ChannelProposal]:
        return list(self.proposals.values())

    def _endorse_change(
        self, proposal: ChannelProposal, org_id: str, user_id: str, find_organization: OrganizationLookup,
    ) -> tuple[ChannelProposal, bool]:
        action, parameters = proposal["action"], proposal["parameters"]
        check_change(
            action, parameters, status=self.status, policy=self.policy, organizations=self.organizations,
        )
        joining = find_organization(str(parameters["organization_id"])) if action == "add_organization" else None
        endorsed: ChannelProposal = {**proposal, "endorsements": {**proposal["endorsements"], org_id: user_id}}
        eligible = set(self.organizations)
        if action == "remove_organization":
            eligible.discard(str(parameters["organization_id"]))
        endorsers = [
            endorser for endorser, endorser_user in endorsed["endorsements"].items()
            if endorser in eligible and self._is_admin(endorser, endorser_user)
        ]
        if not endorsers or not self.policy.evaluate_endorsement(endorsers, len(eligible), eligible):
            self._save_proposals({**self.proposals, proposal["proposal_id"]: endorsed})
            return endorsed, False

        before = self.proposals
        self.proposals = {key: item for key, item in before.items() if key != proposal["proposal_id"]}
        if not self._apply_change(action, parameters, endorsers, joining):
            self.proposals = before
            raise RuntimeError("Could not persist the channel change")
        return endorsed, True

    def _apply_change(
        self, action: ChannelAction, parameters: Mapping[str, object], endorsers: list[str],
        joining: Organization | None,
    ) -> bool:
        if joining is not None:
            return self.add_organization(joining, endorsers)
        if action == "remove_organization":
            return self.remove_organization(str(parameters["organization_id"]), endorsers)
        if action == "suspend":
            return self.suspend_channel(str(parameters.get("reason", "")), endorsers)
        if action == "resume":
            return self.resume_channel(endorsers)
        return self.update_channel_policy(merged_policy(self.policy, parameters), endorsers)

    def _save_proposals(self, proposals: dict[str, ChannelProposal]) -> None:
        before = self.proposals
        self.proposals = proposals

        def rollback() -> None:
            self.proposals = before

        if not self._persist_or_rollback(rollback):
            raise RuntimeError("Could not persist the channel proposal")

    @_registry_operation
    def write_private_data(
        self, collection: str, key: str, value: object, org_id: str, user_id: str,
    ) -> PrivateDataRecord:
        self._require_writer(org_id, user_id)
        return self._member_collection(collection, org_id).propose(key, value, org_id, user_id)

    @_registry_operation
    def endorse_private_data(
        self, collection: str, key: str, value_hash: str, org_id: str, user_id: str,
    ) -> PrivateDataRecord:
        self._require_writer(org_id, user_id)
        return self._member_collection(collection, org_id).endorse(key, value_hash, org_id, user_id)

    @_channel_operation
    def read_private_data(self, collection: str, key: str, org_id: str, user_id: str) -> PrivateDataRecord:
        organization = self.organizations.get(org_id)
        role = _member_role(organization, user_id) if organization is not None else None
        if organization is None or role is None or not self.policy.evaluate_read_access(organization, role):
            raise PermissionError("Private data access is not permitted")
        return self._member_collection(collection, org_id).read(key)

    def _require_writer(self, org_id: str, user_id: str) -> None:
        if not self._can_submit_event(org_id, user_id):
            raise PermissionError("Private data access is not permitted")

    def _member_collection(self, name: str, org_id: str) -> PrivateCollection:
        collection = self.private_collections[name]
        if org_id not in collection.organizations:
            raise KeyError(name)
        return collection

    @_registry_operation
    def create_private_collection(
        self, name: str, member_org_ids: list[str], config: Mapping[str, object]
    ) -> bool:
        members = {}
        for org_id in member_org_ids:
            if org_id not in self.organizations:
                return False
            members[org_id] = self.organizations[org_id]

        from hierachain.hierarchical.private_data import PrivateCollection

        collection = PrivateCollection(name, members, config)
        collection.bind_persistence(self._persist_private_collections, self._private_write_guard)
        self.private_collections[name] = collection

        def rollback() -> None:
            self.private_collections.pop(name, None)

        if not self._persist_or_rollback(rollback):
            raise RuntimeError("Could not persist the private collection")

        self._log_channel_event(
            "private_collection_created",
            {"collection_name": name, "members": member_org_ids, "config": config},
        )

        return True

    def restore_private_collections(self, state: Mapping[str, object]) -> None:
        self._set_private_collections(_load_private_collections(self.organizations, state))

    def _set_private_collections(self, collections: dict[str, PrivateCollection]) -> None:
        for collection in collections.values():
            collection.bind_persistence(self._persist_private_collections, self._private_write_guard)
        self.private_collections = collections

    @contextmanager
    def _private_write_guard(self) -> Iterator[None]:
        with self._registry_lock, self._lock:
            yield

    def _persist_private_collections(self) -> bool:
        if self._persist_registry is None:
            return True
        return bool(self._persist_registry())

    def submit_event(
        self,
        event: Mapping[str, object],
        submitter_org_id: str,
        *,
        submitter_user_id: str | None = None,
    ) -> bool:
        """Submit as a registered member identified by the verified auth layer.

        Callers must pass ``submitter_user_id`` from authenticated context. The ID
        alone does not grant a role: this method resolves it in the live member
        registry captured from HierarchyManager and checks its registered org/role.
        """
        return self.submit_event_result(
            event, submitter_org_id, submitter_user_id=submitter_user_id,
        ) is not ChannelEventResult.DENIED

    def _can_submit_event(self, org_id: str, user_id: str | None) -> bool:
        org = self.organizations.get(org_id)
        return bool(
            self.status is ChannelStatus.ACTIVE and org is not None and user_id
            and self.policy.evaluate_write_access(org, _member_role(org, user_id))
        )

    def submit_event_result(
        self, event: Mapping[str, object], submitter_org_id: str, *, submitter_user_id: str | None = None,
    ) -> ChannelEventResult:
        self._refresh_registry_short()
        with self._lock:
            self._refresh_ledger()
            result, enriched_event, error = self._submit_event_locked(
                event, submitter_org_id, submitter_user_id
            )
            if result is not None:
                return result
        assert error is not None
        self._refresh_registry_short()
        with self._lock:
            self._refresh_ledger()
            if not self._can_submit_event(submitter_org_id, submitter_user_id):
                return ChannelEventResult.DENIED
            if self.ledger.is_event_retry(enriched_event):
                self._schedule_finalization()
                return ChannelEventResult.DUPLICATE
        raise error

    def _submit_event_locked(
        self, event: Mapping[str, object], submitter_org_id: str, submitter_user_id: str | None,
    ) -> tuple[ChannelEventResult | None, dict[str, object], RuntimeError | None]:
        if event.get("event") == FEDERATION_EVENT or not self._can_submit_event(submitter_org_id, submitter_user_id):
            return ChannelEventResult.DENIED, {}, None

        enriched_event = {
            **event,
            "channel_id": self.channel_id,
            "submitter_org": submitter_org_id,
            "timestamp": time.time(),
        }
        if enriched_event.get("event_id") is None:
            enriched_event["event_id"] = new_event_id()
        enriched_event["submitted_by"] = submitter_user_id

        if self.ledger.is_event_retry(enriched_event):
            self._schedule_finalization()
            return ChannelEventResult.DUPLICATE, enriched_event, None
        try:
            if not self.ledger.add_event(enriched_event):
                return ChannelEventResult.DENIED, enriched_event, None
        except RuntimeError as exc:
            if enriched_event.get("event_id") is None:
                raise
            return None, enriched_event, exc

        self._record_event_statistics(enriched_event)
        self.last_activity = time.time()
        self._on_event_appended()
        return ChannelEventResult.ACCEPTED, enriched_event, None

    def _on_event_appended(self) -> None:
        block_size = self.configuration.get("block_size", 500)
        try:
            self.ledger.finalize_if_full(block_size)
        except Exception:
            logger.exception("Could not finalize accepted channel events for %s", self.channel_id)
        if self.ledger.pending_event_count():
            self._schedule_finalization()
        else:
            self._cancel_finalization()

    def _finalization_delay(self) -> float:
        configured = self.configuration.get("batch_timeout", 2.0)
        timeout: float = 2.0
        if (
            isinstance(configured, (int, float)) and not isinstance(configured, bool)
            and 0 < configured <= threading.TIMEOUT_MAX
        ):
            timeout = float(configured)
        return self.ledger.pending_batch_delay(timeout, time.time())

    def _schedule_finalization(self, minimum_delay: float = 0.0) -> None:
        with self._lock:
            if (
                self._finalization_stopped
                or self._finalization_timer is not None
                or not self.ledger.pending_event_count()
            ):
                return
            delay = max(minimum_delay, self._finalization_delay())
            timer = threading.Timer(delay, lambda: self._finalize_on_timeout(timer))
            timer.daemon = True
            self._finalization_timer = timer
            timer.start()

    def _finalize_on_timeout(self, timer: threading.Timer) -> None:
        try:
            self._refresh_registry_short()
            with self._lock:
                if self._finalization_timer is not timer:
                    return
                self._finalization_timer = None
                if self._finalization_stopped:
                    return
                self._refresh_ledger()
                if self.ledger.pending_event_count() and self._finalization_delay() == 0.0:
                    self.ledger.finalize_block()
        except Exception:
            logger.exception("Could not finalize channel batch for %s", self.channel_id)
            self._schedule_finalization(minimum_delay=1.0)
            return
        self._schedule_finalization()

    def _cancel_finalization(self) -> None:
        with self._lock:
            if self._finalization_timer is not None:
                self._finalization_timer.cancel()
                self._finalization_timer = None

    def _stop_finalization(self) -> None:
        self._finalization_stopped = True
        timer = self._finalization_timer
        self._cancel_finalization()
        is_owned = getattr(self._lock, "_is_owned", lambda: False)()
        if (
            timer is not None
            and timer.is_alive()
            and timer is not threading.current_thread()
            and not is_owned
        ):
            timer.join(timeout=5)
            if timer.is_alive():
                logger.warning(
                    "Channel %s finalization timer did not stop within 5s", self.channel_id
                )

    def bind_registry_hooks(
        self,
        persist: Callable[[], bool],
        registry_lock: RLock,
        refresh: Callable[[], None],
    ) -> None:
        if not callable(persist) or not callable(refresh) or registry_lock is None:
            raise ValueError("Channel registry hooks must be callable")
        self._persist_registry = persist
        self._registry_lock = registry_lock
        self._refresh_registry = refresh

    def organization_items(self) -> list[tuple[str, Organization]]:
        return list(self.organizations.items())

    def sole_organization_id(self) -> str | None:
        if len(self.organizations) != 1:
            return None
        return next(iter(self.organizations))

    def registry_policy_snapshot(self) -> dict[str, object]:
        return {
            **self.configuration,
            "read": self.policy.read_policy,
            "write": self.policy.write_policy,
            "endorsement": self.policy.endorsement_policy,
            "custom_policies": self.policy.custom_policies,
        }

    def registry_channel_state(
        self, channel_id: str, *, storage_present: bool
    ) -> dict[str, object]:
        return {
            "organizations": list(self.organizations),
            "policy": self.registry_policy_snapshot(),
            "status": self.status.value,
            "private_collections": {
                name: collection.snapshot(channel_id=channel_id if storage_present else None)
                for name, collection in self.private_collections.items()
            },
            "proposals": self.proposals,
        }

    def apply_registry_state(
        self,
        channel_orgs: list[Organization],
        policy: ChannelPolicy,
        saved_policy: Mapping[str, object],
        status: ChannelStatus,
        private_collections: dict[str, PrivateCollection],
        ledger: ChannelLedger | None,
        *,
        proposals: dict[str, ChannelProposal],
        persist: Callable[[], bool] | None,
        registry_lock: RLock | None,
        refresh: Callable[[], None] | None,
        is_new: bool,
    ) -> None:
        with self._lock:
            if not is_new:
                self.organizations = {org.org_id: org for org in channel_orgs}
                self.policy = policy
                for key in self.configuration.keys() & saved_policy.keys():
                    self.configuration[key] = saved_policy[key]
                counts = self.event_statistics["events_by_org"]
                self.event_statistics["events_by_org"] = {
                    org.org_id: counts.get(org.org_id, 0) for org in channel_orgs
                }
            self.status = status
            self.proposals = proposals
            self._set_private_collections(private_collections)
            if ledger is not None:
                ledger.bind_lock(self._lock)
                ledger.bind_commit_hook(self._on_ledger_block_committed)
                self.ledger = ledger
            for collection in self.private_collections.values():
                collection.update_block_height(self.ledger.height)
            if persist is not None and registry_lock is not None and refresh is not None:
                self.bind_registry_hooks(persist, registry_lock, refresh)

    def close_removed(self) -> None:
        with self._lock:
            self._stop_finalization()
            self.organizations.clear()
            self.status = ChannelStatus.CLOSED

    def federated_ledger(self) -> ChannelLedger:
        ledger = self.ledger
        if ledger is None:
            raise RuntimeError("Channel ledger is unavailable")
        return ledger

    def ledger_lock(self) -> RLock:
        lock = self._lock
        if lock is None:
            raise RuntimeError("Channel lock is unavailable")
        return lock

    def append_federation_event(self, event: Mapping[str, object]) -> bool:
        if not self.ledger.add_event(event):
            return False
        self._on_event_appended()
        return True

    def bind_ledger_storage(
        self, storage: object, registry_revision: Callable[[], str | None]
    ) -> None:
        self.ledger.bind_storage(storage, registry_revision)

    def snapshot_ledger(self) -> ChannelLedgerSnapshot:
        return self.ledger.snapshot()

    def refresh_ledger(self) -> None:
        self._refresh_ledger()

    def can_read(self, user_id: str | None) -> bool:
        if not user_id:
            return False
        for organization in self.organizations.values():
            role = _member_role(organization, user_id)
            if role is not None and self.policy.evaluate_read_access(organization, role):
                return True
        return False

    @_channel_operation
    def get_event_status(self, event_id: str, user_id: str | None) -> ChannelEventStatus | None:
        if not self.can_read(user_id):
            raise PermissionError("Access to this channel is not permitted")
        return self.ledger.get_event_status(event_id)

    def _refresh_registry_short(self) -> None:
        if self._refresh_registry is not None:
            with self._registry_lock:
                self._refresh_registry()

    def _on_ledger_block_committed(self, height: int) -> None:
        for collection in self.private_collections.values():
            collection.update_block_height(height)

    def _refresh_ledger(self) -> None:
        with self._lock:
            for event in self.ledger.refresh():
                self._record_event_statistics(event)

    def _record_event_statistics(self, event: Mapping[str, object]) -> None:
        org_id = event.get("submitter_org")
        if not isinstance(org_id, str) or not org_id:
            return
        self.event_statistics["total_events"] += 1
        by_org = self.event_statistics["events_by_org"]
        if org_id in by_org:
            by_org[org_id] += 1
        raw_event_type = event.get("event")
        event_type = raw_event_type if isinstance(raw_event_type, str) else "unknown"
        by_type = self.event_statistics["events_by_type"]
        by_type[event_type] = by_type.get(event_type, 0) + 1

    @_channel_operation
    def query_events(
        self, query_params: Mapping[str, object], requester_org_id: str
    ) -> list[dict[str, object]] | None:
        if requester_org_id not in self.organizations:
            return None
        if not self.policy.evaluate_read_access(self.organizations[requester_org_id]):
            return None

        filter_expr = _build_query_expression(query_params)
        event_filter = _create_query_filter(query_params)

        events = self.ledger.get_events_by_filter(event_filter, filter_expr=filter_expr)

        limit = cast(int, query_params.get("limit", len(events)))
        return events[:limit]

    @_channel_operation
    def finalize_block(self) -> Block | None:
        block = self.ledger.finalize_block()
        self._cancel_finalization()
        return block

    def restore_statistics(self) -> None:
        """Rebuild submission counters from the durable accepted event history."""
        events = [event for block in self.ledger.blocks for event in block.to_event_list()]
        events.extend(self.ledger.pending_events_snapshot())
        statistics: ChannelEventStatistics = {
            "total_events": 0,
            "events_by_type": {},
            "events_by_org": {org_id: 0 for org_id in self.organizations},
        }
        for event in events:
            org_id = event.get("submitter_org")
            if not isinstance(org_id, str) or not org_id:
                continue
            statistics["total_events"] += 1
            raw_event_type = event.get("event")
            event_type = raw_event_type if isinstance(raw_event_type, str) else "unknown"
            by_type = statistics["events_by_type"]
            by_type[event_type] = by_type.get(event_type, 0) + 1
            if org_id in statistics["events_by_org"]:
                statistics["events_by_org"][org_id] += 1
        self.event_statistics = statistics

    @_channel_operation
    def get_channel_info(self) -> ChannelInfo:
        return {
            "channel_id": self.channel_id,
            "status": self.status.value,
            "organizations": list(self.organizations.keys()),
            "private_collections": list(self.private_collections.keys()),
            "created_at": self.created_at,
            "last_activity": self.last_activity,
            "ledger_height": self.ledger.height,
            "configuration": self.configuration,
            "statistics": self.event_statistics,
        }

    @_registry_operation
    def update_channel_policy(
        self, new_policy_config: Mapping[str, object], endorsements: list[str]
    ) -> bool:
        if not self.policy.evaluate_endorsement(
            endorsements,
            len(self.organizations),
            eligible_org_ids=set(self.organizations),
        ):
            return False

        old_policy_config = {
            "read": self.policy.read_policy,
            "write": self.policy.write_policy,
            "endorsement": self.policy.endorsement_policy,
            "custom_policies": self.policy.custom_policies,
        }

        old_policy = self.policy
        self.policy = ChannelPolicy(new_policy_config)

        def rollback() -> None:
            self.policy = old_policy

        if not self._persist_or_rollback(rollback):
            return False

        self._log_channel_event(
            "policy_updated",
            {
                "old_policy": old_policy_config,
                "new_policy": new_policy_config,
                "endorsed_by": endorsements,
            },
        )

        return True

    @_registry_operation
    def suspend_channel(self, reason: str, endorsements: list[str]) -> bool:
        if not self.policy.evaluate_endorsement(
            endorsements,
            len(self.organizations),
            eligible_org_ids=set(self.organizations),
        ):
            return False

        old_status = self.status
        self.status = ChannelStatus.SUSPENDED

        def rollback() -> None:
            self.status = old_status

        if not self._persist_or_rollback(rollback):
            return False

        self._log_channel_event(
            "channel_suspended", {"reason": reason, "endorsed_by": endorsements}
        )

        return True

    @_registry_operation
    def resume_channel(self, endorsements: list[str]) -> bool:
        if not self.policy.evaluate_endorsement(
            endorsements,
            len(self.organizations),
            eligible_org_ids=set(self.organizations),
        ):
            return False

        old_status = self.status
        self.status = ChannelStatus.ACTIVE

        def rollback() -> None:
            self.status = old_status

        if not self._persist_or_rollback(rollback):
            return False

        self._log_channel_event("channel_resumed", {"endorsed_by": endorsements})

        return True

    def _log_channel_event(self, event_type: str, details: Mapping[str, object]) -> bool:
        channel_event = {
            "event": "channel_management",
            "entity_id": self.channel_id,
            "event_type": event_type,
            "channel_id": self.channel_id,
            "timestamp": time.time(),
            "details": details,
        }
        if not self.ledger.add_event(channel_event):
            return False
        self._on_event_appended()
        return True

    def _persist_or_rollback(self, rollback: Callable[[], None]) -> bool:
        """Persist a registry mutation, restoring in-memory state if it fails."""
        if self._persist_registry is None:
            return True
        try:
            persisted = self._persist_registry()
        except Exception:
            rollback()
            raise
        if not persisted:
            rollback()
            return False
        return True

    def __str__(self) -> str:
        return (
            f"Channel(id={self.channel_id}, "
            f"orgs={len(self.organizations)}, "
            f"status={self.status.value})"
        )

    def __repr__(self) -> str:
        return (
            f"Channel(channel_id='{self.channel_id}', "
            f"organizations={len(self.organizations)}, "
            f"private_collections={len(self.private_collections)}, "
            f"status='{self.status.value}')"
        )
