"""
Channel — secure data channel providing complete isolation between organizations.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from _thread import RLock
from collections.abc import Mapping
from functools import wraps
from typing import TYPE_CHECKING, Callable, Concatenate, ParamSpec, TypedDict, TypeVar, cast

from hierachain.core.block import Block
from hierachain.core.event_contract import new_event_id
from hierachain.hierarchical.channel.ledger import ChannelLedger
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
)
from hierachain.hierarchical.federation_records import FEDERATION_EVENT

if TYPE_CHECKING:
    from hierachain.hierarchical.private_data import PrivateCollection
    from hierachain.security.identity_loader import NodeIdentity

logger = logging.getLogger(__name__)

_Params = ParamSpec("_Params")
_Result = TypeVar("_Result")


def _registry_operation(
    method: Callable[Concatenate[Channel, _Params], _Result],
) -> Callable[Concatenate[Channel, _Params], _Result]:
    """Read current access state and serialize local registry operations."""
    @wraps(method)
    def wrapped(self: Channel, *args: _Params.args, **kwargs: _Params.kwargs) -> _Result:
        with self._registry_lock:
            if self._refresh_registry is not None:
                self._refresh_registry()
            self._refresh_ledger()
            return method(self, *args, **kwargs)
    return wrapped


def _member_role(organization: Organization, user_id: str) -> str | None:
    member = organization.member_registry.get(user_id)
    if not isinstance(member, dict):
        return None
    identity = member.get("identity")
    role = member.get("role")
    if (
        isinstance(identity, dict) and identity.get("user_id") == user_id
        and identity.get("org_id") == organization.org_id
        and isinstance(role, str) and role and identity.get("role") == role
    ):
        return role
    return None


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


class ChannelOrganizationInfo(TypedDict):
    org_id: str
    name: str
    msp_id: str
    roles: list[str]
    events_submitted: int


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
        self.ordering_service: None = None
        self.ledger: ChannelLedger = ChannelLedger(node_identity, trusted_public_keys, channel_id)
        self.status: ChannelStatus = ChannelStatus.ACTIVE
        self._persist_registry: Callable[[], bool] | None = None
        self._refresh_registry: Callable[[], None] | None = None
        self._registry_lock: RLock = threading.RLock()
        self.ledger._lock = self._registry_lock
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
        collection._persist = self._persist_private_collections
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
            collection._persist = self._persist_private_collections
        self.private_collections = collections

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

    @_registry_operation
    def submit_event_result(
        self, event: Mapping[str, object], submitter_org_id: str, *, submitter_user_id: str | None = None,
    ) -> ChannelEventResult:
        if event.get("event") == FEDERATION_EVENT or not self._can_submit_event(submitter_org_id, submitter_user_id):
            return ChannelEventResult.DENIED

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
            return ChannelEventResult.DUPLICATE
        try:
            if not self.ledger.add_event(enriched_event):
                return ChannelEventResult.DENIED
        except RuntimeError:
            if enriched_event.get("event_id") is None:
                raise
            if self._refresh_registry is not None:
                self._refresh_registry()
            self._refresh_ledger()
            if not self._can_submit_event(submitter_org_id, submitter_user_id):
                return ChannelEventResult.DENIED
            if self.ledger.is_event_retry(enriched_event):
                self._schedule_finalization()
                return ChannelEventResult.DUPLICATE
            raise

        self._record_event_statistics(enriched_event)
        self.last_activity = time.time()
        self._on_event_appended()
        return ChannelEventResult.ACCEPTED

    def _on_event_appended(self) -> None:
        block_size = self.configuration.get("block_size", 500)
        if isinstance(block_size, int) and 0 < block_size <= len(self.ledger.current_block_events):
            try:
                self.ledger.finalize_block()
            except Exception:
                logger.exception("Could not finalize accepted channel events for %s", self.channel_id)
        if self.ledger.current_block_events:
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
        timestamp = self.ledger.current_block_events[0].get("timestamp")
        if not isinstance(timestamp, (int, float)) or (isinstance(timestamp, float) and not math.isfinite(timestamp)):
            return 0.0
        now = time.time()
        if timestamp <= now - timeout:
            return 0.0
        return max(0.0, timeout - (now - min(now, timestamp)))

    def _schedule_finalization(self, minimum_delay: float = 0.0) -> None:
        if self._finalization_stopped or self._finalization_timer is not None or not self.ledger.current_block_events:
            return
        delay = max(minimum_delay, self._finalization_delay())
        timer = threading.Timer(delay, lambda: self._finalize_on_timeout(timer))
        timer.daemon = True
        self._finalization_timer = timer
        timer.start()

    def _finalize_on_timeout(self, timer: threading.Timer) -> None:
        with self._registry_lock:
            if self._finalization_timer is not timer:
                return
            self._finalization_timer = None
            try:
                if self._refresh_registry is not None:
                    self._refresh_registry()
                if self._finalization_stopped:
                    return
                self._refresh_ledger()
                if self.ledger.current_block_events and self._finalization_delay() == 0.0:
                    self.ledger.finalize_block()
            except Exception:
                logger.exception("Could not finalize channel batch for %s", self.channel_id)
                self._schedule_finalization(minimum_delay=1.0)
                return
            self._schedule_finalization()

    def _cancel_finalization(self) -> None:
        if self._finalization_timer is not None:
            self._finalization_timer.cancel()
            self._finalization_timer = None

    def _stop_finalization(self) -> None:
        self._finalization_stopped = True
        self._cancel_finalization()

    def can_read(self, user_id: str | None) -> bool:
        if not user_id:
            return False
        for organization in self.organizations.values():
            role = _member_role(organization, user_id)
            if role is not None and self.policy.evaluate_read_access(organization, role):
                return True
        return False

    @_registry_operation
    def get_event_status(self, event_id: str, user_id: str | None) -> ChannelEventStatus | None:
        if not self.can_read(user_id):
            raise PermissionError("Access to this channel is not permitted")
        return self.ledger.get_event_status(event_id)

    def _refresh_ledger(self) -> None:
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

    @_registry_operation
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

    @_registry_operation
    def finalize_block(self) -> Block | None:
        block = self.ledger.finalize_block()
        self._cancel_finalization()
        return block

    def restore_statistics(self) -> None:
        """Rebuild submission counters from the durable accepted event history."""
        events = [event for block in self.ledger.blocks for event in block.to_event_list()]
        events.extend(self.ledger.current_block_events)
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

    @_registry_operation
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
    def get_organization_info(self, org_id: str) -> ChannelOrganizationInfo | None:
        if org_id not in self.organizations:
            return None

        org = self.organizations[org_id]
        return {
            "org_id": org.org_id,
            "name": org.name,
            "msp_id": org.msp_id,
            "roles": list(org.roles),
            "events_submitted": self.event_statistics["events_by_org"].get(org_id, 0),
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
            "admin": self.policy.admin_policy,
            "lifecycle_endorsement": self.policy.lifecycle_endorsement,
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
