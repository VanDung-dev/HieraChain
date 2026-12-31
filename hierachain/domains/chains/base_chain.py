"""
Base Chain class for HieraChain Ledger.

This module defines the base chain class that serves as the foundation
for domain-specific chain implementations. It extends the SubChain class
with domain-specific functionality while maintaining Ledger guidelines.
"""

import copy
import json
import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import cast

from hierachain.config.serialization import dumps_canonical_json, dumps_json, loads_json
from hierachain.consensus.ordering.types import OrderingBackpressureError, OrderingUnavailableError
from hierachain.core.block import Block
from hierachain.core.identity_loader import NodeIdentity
from hierachain.core.utils import get_block_events as _get_block_events
from hierachain.domains.chains.handlers import DomainEventHandlersMixin
from hierachain.domains.events.base_event import BaseEvent
from hierachain.domains.events.domain_event import DomainEvent
from hierachain.hierarchical.sub_chain import SubChain
from hierachain.hierarchical.sub_chain.snapshot import read_snapshot, verify_snapshot
from hierachain.hierarchical.sub_chain.stats import DomainStatistics

logger = logging.getLogger(__name__)


class BaseDomainStatistics(DomainStatistics):
    registered_entities: int
    entity_statuses: dict[str, int]
    domain_rules: int
    event_handlers: int


class BaseChain(DomainEventHandlersMixin, SubChain, ABC):
    """
    Abstract base class for domain-specific chains in the hierarchical Ledger.
    
    This class extends SubChain with domain-specific functionality:
    - Provides common domain operations
    - Handles domain-specific event creation and validation
    - Maintains entity lifecycle management
    - Supports domain-specific business rules
    """

    chain_kind = "domain"

    def __init__(
        self,
        name: str,
        domain_type: str,
        config: Mapping[str, object] | None = None,
        node_identity: NodeIdentity | None = None,
    ) -> None:
        """
        Initialize a base domain chain.
        
        Args:
            name: Name identifier for the chain
            domain_type: Type of domain this chain handles
        """
        super().__init__(
            name,
            domain_type,
            config=config,
            node_identity=node_identity,
        )
        self.entity_registry: dict[str, dict[str, object]] = {}
        self._pending_operations: dict[str, str] = {}
        self.domain_rules: dict[str, Callable[[Mapping[str, object], str], bool]] = {}
        self.event_handlers: dict[str, Callable[[BaseEvent], None]] = {}
        self._default_event_handler_methods: dict[str, object] = {}
        self._domain_projection_healthy: bool = True
        self._domain_projection_errors: list[dict[str, str]] = []
        
        # Register default event handlers
        self._register_default_handlers()
    
    def _register_default_handlers(self) -> None:
        """Register default event handlers for common event types."""
        handlers = {
            "operation_start": self._handle_operation_start,
            "operation_complete": self._handle_operation_complete,
            "status_update": self._handle_status_update,
            "resource_assigned": self._handle_resource_allocation,
            "resource_released": self._handle_resource_allocation,
            "resource_reserved": self._handle_resource_allocation,
            "resource_transferred": self._handle_resource_allocation,
            "quality_check": self._handle_quality_check,
            "approval": self._handle_approval,
            "compliance_check": self._handle_compliance_check
        }
        self.event_handlers.update(handlers)
        self._default_event_handler_methods.update({
            name: getattr(handler, "__func__", handler)
            for name, handler in handlers.items()
        })
    
    def register_entity(
        self, entity_id: str, entity_data: Mapping[str, object], provenance: Mapping[str, object] | None = None,
    ) -> bool:
        """
        Register a new entity in the domain chain.
        
        Args:
            entity_id: Unique identifier for the entity
            entity_data: Initial data for the entity
            provenance: Who requested the registration, kept next to the event data
            
        Returns:
            True if entity was registered successfully, False otherwise
        """
        with self.lock:
            if not self._domain_projection_healthy:
                return False
            if entity_id in self.entity_registry:
                return False

            try:
                initial_data = copy.deepcopy(entity_data)
                initial_data_json = dumps_canonical_json(
                    initial_data
                ).decode("utf-8")
                registration_event = {
                    "entity_id": entity_id,
                    "event": "entity_registration",
                    "timestamp": time.time(),
                    "details": {
                        **(provenance or {}),
                        "domain_type": self.domain_type,
                        "registered_by": self.name,
                        "initial_status": "registered",
                        # Keep nested JSON as text so restart projection rebuilds
                        # can recover the exact initial values without eval().
                        "initial_data_json": initial_data_json,
                    },
                }
                if not self.add_event(registration_event):
                    return False
            except (OrderingBackpressureError, OrderingUnavailableError):
                raise
            except Exception:
                logger.exception("Could not register entity %s", entity_id)
                return False
            return True

    @property
    def domain_projection_healthy(self) -> bool:
        """Whether the in-memory domain projection matches its accepted log."""
        return self._domain_projection_healthy

    def rebuild_domain_state(self) -> bool:
        """Rebuild deterministic built-in projections from accepted events."""
        with self.lock:
            return self._rebuild_domain_state()

    def _projection_snapshot_data(self) -> dict[str, object]:
        with self.lock:
            data = super()._projection_snapshot_data()
            data["entity_registry"] = copy.deepcopy(self.entity_registry)
            data["completed_operations"] = self.completed_operations
            data["projection_errors"] = copy.deepcopy(self._domain_projection_errors)
            data["custom_handlers"] = sorted(
                event_type
                for event_type, handler in self.event_handlers.items()
                if self._default_event_handler_methods.get(event_type)
                is not getattr(handler, "__func__", handler)
            )
            return data

    def _snapshot_prefix(
        self, snapshot: Mapping[str, object] | None
    ) -> tuple[int, list[dict[str, str]]] | None:
        if not snapshot or snapshot.get("version") != 1:
            return None
        if snapshot.get("chain_name") != self.name or not verify_snapshot(
            snapshot, self.node_identity.block_signing_keypair.public_key
        ):
            return None
        tip_index = snapshot.get("tip_index")
        tip_hash = snapshot.get("tip_hash")
        registry = snapshot.get("entity_registry")
        completed = snapshot.get("completed_operations")
        errors = snapshot.get("projection_errors")
        custom_handlers = snapshot.get("custom_handlers")
        if (
            type(tip_index) is not int
            or not isinstance(tip_hash, str)
            or not isinstance(registry, dict)
            or type(completed) is not int
            or not isinstance(errors, list)
            or not isinstance(custom_handlers, list)
            or any(not isinstance(error, dict) for error in errors)
            or not 0 <= tip_index < len(self.chain)
        ):
            return None
        tip_block = self.chain[tip_index]
        if tip_block.index != tip_index or tip_block.hash != tip_hash:
            return None
        current_custom = sorted(
            event_type
            for event_type, handler in self.event_handlers.items()
            if self._default_event_handler_methods.get(event_type)
            is not getattr(handler, "__func__", handler)
        )
        if sorted(str(item) for item in custom_handlers) != current_custom:
            return None
        self.entity_registry = cast(
            dict[str, dict[str, object]], copy.deepcopy(registry)
        )
        self.completed_operations = completed
        return tip_index + 1, cast(list[dict[str, str]], copy.deepcopy(errors))

    def _rebuild_domain_state(self) -> bool:
        """Rebuild entity state and deterministic handler projections."""
        errors: list[dict[str, str]] = []
        start_block = 0
        prefix = self._snapshot_prefix(read_snapshot(self.name))
        if prefix is not None:
            start_block, errors = prefix
        else:
            self.entity_registry.clear()
            self.completed_operations = 0
        accepted_events = [
            event_data
            for block in self.chain[start_block:]
            for event_data in _get_block_events(block)
        ]
        self._replay_domain_events(accepted_events, errors)
        self._domain_projection_errors = errors
        self._domain_projection_healthy = not errors
        return self._domain_projection_healthy

    def _replay_domain_events(
        self, accepted_events: Iterable[Mapping[str, object]], projection_errors: list[dict[str, str]]
    ) -> None:
        replayed_events: set[str] = set()
        for event_data in accepted_events:
            if not isinstance(event_data, dict):
                continue
            event_id = event_data.get("event_id")
            if isinstance(event_id, str) and event_id:
                replay_key: str = f"event_id:{event_id}"
            else:
                try:
                    replay_key = dumps_json(event_data, default=str, sort_keys=True)
                except (TypeError, ValueError):
                    replay_key = repr(event_data)
            if replay_key in replayed_events:
                continue
            replayed_events.add(replay_key)

            entity_id = event_data.get("entity_id")
            event_type = event_data.get("event")
            details = event_data.get("details")
            if not isinstance(entity_id, str) or not isinstance(event_type, str) or not isinstance(details, dict):
                continue

            if event_type == "operation_complete":
                self.completed_operations += 1

            if event_type == "entity_registration":
                if entity_id in self.entity_registry:
                    continue
                initial_data: object = details.get("initial_data", {})
                initial_data_json = details.get("initial_data_json")
                if isinstance(initial_data_json, str):
                    try:
                        initial_data = loads_json(initial_data_json)
                    except (json.JSONDecodeError, TypeError):
                        initial_data = {}
                if not isinstance(initial_data, dict):
                    initial_data = {}
                self.entity_registry[entity_id] = {
                    **copy.deepcopy(initial_data),
                    "registered_at": event_data.get("timestamp", time.time()),
                    "registered_by": details.get("registered_by", self.name),
                    "domain_type": details.get("domain_type", self.domain_type),
                    "status": details.get("initial_status", "registered"),
                }
                continue

            handler = self.event_handlers.get(event_type)
            if handler is None or entity_id not in self.entity_registry:
                continue
            registered_handler = getattr(handler, "__func__", handler)
            if self._default_event_handler_methods.get(event_type) is not registered_handler:
                projection_errors.append({
                    "entity_id": entity_id,
                    "event_type": str(event_type),
                    "reason": "Custom event handlers are not replayed automatically",
                })
                continue
            try:
                timestamp = event_data.get("timestamp")
                if timestamp is not None and not isinstance(timestamp, (int, float)):
                    raise TypeError("Invalid event timestamp")
                replay_event = DomainEvent(
                    entity_id=entity_id,
                    event_type=event_type,
                    domain_type=str(details.get("domain_type", self.domain_type)),
                    details=copy.deepcopy(details),
                    timestamp=timestamp,
                )
                if event_type.startswith("resource_") and not self._can_apply_resource_allocation(replay_event):
                    logger.warning("Ignored %s for entity %s: it does not fit the entity state", event_type, entity_id)
                    continue
                handler(replay_event)
            except (TypeError, ValueError) as error:
                logger.warning("Ignored malformed %s for entity %s: %s", event_type, entity_id, error)
            except Exception as error:
                projection_errors.append({
                    "entity_id": entity_id,
                    "event_type": str(event_type),
                    "reason": type(error).__name__,
                })
                logger.exception(
                    "Could not rebuild %s projection for entity %s",
                    event_type,
                    entity_id,
                )

    def get_entity_info(self, entity_id: str) -> dict[str, object] | None:
        """
        Get information about a registered entity.
        
        Args:
            entity_id: Entity identifier
            
        Returns:
            Entity information or None if not found
        """
        entity = self.entity_registry.get(entity_id)
        return copy.deepcopy(entity) if entity is not None else None
    
    def get_entity_history(self, entity_id: str) -> list[dict[str, object]]:
        """
        Get complete history of events for a specific entity.
        
        Args:
            entity_id: Entity identifier to search for
            
        Returns:
            List of events for the specified entity, ordered by timestamp
        """
        history = []
        for block in self.chain:
            events = _get_block_events(block)
            # Filter events for this entity
            entity_events = [e for e in events if e.get("entity_id") == entity_id]
            history.extend(entity_events)

        return copy.deepcopy(history)

    def add_domain_event(
        self,
        event: BaseEvent,
        *,
        transaction_id: str | None = None,
        transaction_step: str | None = None,
    ) -> bool:
        """
        Add a domain event to the chain with validation and processing.
        
        Args:
            event: Domain event to add
            
        Returns:
            True if event was added successfully, False otherwise
        """
        with self.lock:
            if not self._domain_projection_healthy:
                return False
            if event.entity_id not in self.entity_registry or not event.is_valid():
                return False

            if (
                event.event_type.startswith("resource_")
                and not self._can_apply_resource_allocation(event)
            ):
                return False

            event_dict = event.to_dict()
            if transaction_id is not None:
                event_dict["transaction_id"] = transaction_id
                event_dict["transaction_step"] = transaction_step
            try:
                event_id = self.add_event(event_dict)
                if not event_id:
                    return False
            except (OrderingBackpressureError, OrderingUnavailableError):
                raise
            except Exception:
                logger.exception("Could not add domain event %s", event.event_type)
                return False

            if event.event_type == "operation_start":
                self._pending_operations[event.entity_id] = event_id
            elif event.event_type == "operation_complete":
                self._pending_operations.pop(event.entity_id, None)
            return True

    def _has_pending_operation(self, entity_id: str) -> bool:
        event_id = self._pending_operations.get(entity_id)
        if event_id is None:
            return False
        status = self.ordering_service.get_event_status(event_id)
        return status is None or status["status"] != "rejected"

    def _apply_committed_domain_events(self, events: Sequence[Mapping[str, object]]) -> None:
        """Apply domain projection handlers for events from a committed block."""
        with self.lock:
            errors = list(self._domain_projection_errors)
            error_count = len(errors)
            self._replay_domain_events(events, errors)
            for event in events:
                entity_id = event.get("entity_id")
                if isinstance(entity_id, str) and self._pending_operations.get(entity_id) == event.get("event_id"):
                    self._pending_operations.pop(entity_id, None)
            self._domain_projection_errors = errors
            if len(errors) > error_count:
                self._domain_projection_healthy = False

    def _apply_committed_block(self, block: Block) -> None:
        super()._apply_committed_block(block)
        self._apply_committed_domain_events(block.to_event_list())

    def start_operation(
        self,
        entity_id: str,
        operation_type: str,
        details: Mapping[str, object] | None = None,
        transaction_id: str | None = None,
    ) -> bool:
        """Append an operation start and update its projection atomically."""
        with self.lock:
            entity = self.entity_registry.get(entity_id)
            if entity is None or entity.get("current_operation") is not None:
                return False
            event = DomainEvent(
                entity_id=entity_id,
                event_type="operation_start",
                domain_type=self.domain_type,
                details={
                    "operation_type": operation_type,
                    "started_by": self.name,
                    "operation_details": details or {},
                    "started_at": time.time(),
                },
            )
            return self.add_domain_event(
                event,
                transaction_id=transaction_id,
                transaction_step="start" if transaction_id is not None else None,
            )

    def complete_operation(
        self,
        entity_id: str,
        operation_type: str,
        result: Mapping[str, object] | None = None,
        transaction_id: str | None = None,
    ) -> bool:
        """Append an operation completion and update its projection atomically."""
        with self.lock:
            event = DomainEvent(
                entity_id=entity_id,
                event_type="operation_complete",
                domain_type=self.domain_type,
                details={
                    "operation_type": operation_type,
                    "completed_by": self.name,
                    "result": result or {},
                    "completed_at": time.time(),
                },
            )
            return self.add_domain_event(
                event,
                transaction_id=transaction_id,
                transaction_step="complete" if transaction_id is not None else None,
            )
    
    def _ensure_resource_list(self, entity_id: str, field: str) -> list[str]:
        """Ensure the entity has the requested resource list."""
        resources = self.entity_registry[entity_id].setdefault(field, [])
        if not isinstance(resources, list):
            raise TypeError("Entity resources must be a list")
        return resources

    def add_domain_rule(self, rule_name: str, rule_function: Callable[[Mapping[str, object], str], bool]) -> None:
        """
        Add a domain-specific business rule.
        
        Args:
            rule_name: Name of the rule
            rule_function: Function that implements the rule
        """
        self.domain_rules[rule_name] = rule_function
    
    def validate_domain_rules(self, entity_id: str, operation: str) -> bool:
        """
        Validate domain rules for an entity and operation.
        
        Args:
            entity_id: Entity identifier
            operation: Operation being performed
            
        Returns:
            True if all domain rules pass, False otherwise
        """
        entity_info = self.get_entity_info(entity_id)
        if not entity_info:
            return False
        
        # Apply all domain rules
        for _, rule_function in self.domain_rules.items():
            try:
                if not rule_function(entity_info, operation):
                    return False
            except (ValueError, TypeError, AttributeError, KeyError):
                return False
        
        return True
    
    @abstractmethod
    def validate_domain_operation(
        self,
        entity_id: str,
        operation_type: str,
        operation_data: Mapping[str, object]
    ) -> bool:
        """
        Validate a domain-specific operation.
        
        This method should be implemented by specific domain chains
        to add their own operation validation logic.
        
        Args:
            entity_id: Entity identifier
            operation_type: Type of operation
            operation_data: Operation data
            
        Returns:
            True if operation is valid for this domain, False otherwise
        """
        raise NotImplementedError(
            "Subclasses must implement validate_domain_operation()"
        )
    
    @abstractmethod
    def get_domain_statistics(self) -> DomainStatistics:
        """
        Get domain-specific statistics.
        
        This method should be implemented by specific domain chains
        to provide their own statistics.
        
        Returns:
            Domain-specific statistics
        """
        raise NotImplementedError("Subclasses must implement get_domain_statistics()")
    
    def get_base_domain_statistics(self) -> BaseDomainStatistics:
        """
        Get base domain statistics common to all domain chains.
        
        Returns:
            Base domain statistics
        """
        base_stats = super().get_domain_statistics()
        
        # Add domain-specific stats
        entity_statuses: dict[str, int] = {}
        for entity_info in self.entity_registry.values():
            raw_status = entity_info.get("status", "unknown")
            status = raw_status if isinstance(raw_status, str) else "unknown"
            entity_statuses[status] = entity_statuses.get(status, 0) + 1
        
        return {
            **base_stats,
            "registered_entities": len(self.entity_registry),
            "entity_statuses": entity_statuses,
            "domain_rules": len(self.domain_rules),
            "event_handlers": len(self.event_handlers)
        }
    
    def __str__(self) -> str:
        """String representation of the base chain."""
        return (
            f"{self.__class__.__name__}(name={self.name}, "
            f"domain={self.domain_type}, entities={len(self.entity_registry)})"
        )
    
    def __repr__(self) -> str:
        """Detailed string representation of the base chain."""
        return (
            f"{self.__class__.__name__}(name={self.name}, "
            f"domain_type={self.domain_type}, "
            f"entities={len(self.entity_registry)}, "
            f"blocks={len(self.chain)}, "
            f"operations={self.completed_operations})"
        )
