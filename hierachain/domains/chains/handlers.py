"""Built-in domain event handlers mixed into domain chains."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from hierachain.domains.events.base_event import BaseEvent


class DomainEventHandlersMixin:
    entity_registry: dict[str, dict[str, Any]]

    if TYPE_CHECKING:
        def _ensure_resource_list(self, entity_id: str, list_name: str) -> list[str]:
            ...
    def _handle_operation_start(self, event: BaseEvent) -> None:
        """Handle operation start events."""
        entity_id = event.entity_id
        operation_type = event.get_detail("operation_type")
    
        # Update entity status if registered
        if entity_id in self.entity_registry:
            self.entity_registry[entity_id]["current_operation"] = operation_type
            self.entity_registry[entity_id]["operation_started_at"] = event.timestamp

    def _handle_operation_complete(self, event: BaseEvent) -> None:
        """Handle operation complete events."""
        entity_id = event.entity_id
    
        # Update entity status if registered
        if entity_id in self.entity_registry:
            self.entity_registry[entity_id].pop("current_operation", None)
            self.entity_registry[entity_id]["last_operation_completed"] = (
                event.timestamp
            )

    def _handle_status_update(self, event: BaseEvent) -> None:
        """Handle status update events."""
        entity_id = event.entity_id
        new_status = event.get_detail("new_status")
    
        # Update entity status if registered
        if entity_id in self.entity_registry:
            self.entity_registry[entity_id]["status"] = new_status
            self.entity_registry[entity_id]["status_updated_at"] = event.timestamp

    def _can_apply_resource_allocation(self, event: BaseEvent) -> bool:
        """Reject unsupported or impossible resource transitions before appending."""
        resource_id = event.get_detail("resource_id")
        resource_type = event.get_detail("resource_type")
        allocation_type = event.get_detail("allocation_type")
        if (
            not isinstance(resource_id, str) or not resource_id
            or not isinstance(resource_type, str) or not resource_type
            or event.event_type != f"resource_{allocation_type}"
        ):
            return False

        entity = self.entity_registry[event.entity_id]
        allocated = entity.get("allocated_resources", [])
        reserved = entity.get("reserved_resources", [])
        if not isinstance(allocated, list) or not isinstance(reserved, list):
            return False
        if allocation_type == "assigned":
            return resource_id not in allocated
        if allocation_type == "reserved":
            return resource_id not in allocated and resource_id not in reserved
        if allocation_type == "released":
            return resource_id in allocated or resource_id in reserved
        if allocation_type == "transferred":
            target_id = event.get_detail("target_entity_id")
            if not isinstance(target_id, str) or not target_id or target_id == event.entity_id:
                return False
            target = self.entity_registry.get(target_id)
            if target is None:
                return False
            target_allocated = target.get("allocated_resources", [])
            target_reserved = target.get("reserved_resources", [])
            return (
                resource_id in allocated
                and isinstance(target_allocated, list)
                and isinstance(target_reserved, list)
                and resource_id not in target_allocated
                and resource_id not in target_reserved
            )
        return False

    def _handle_resource_allocation(self, event: BaseEvent) -> None:
        """Handle resource allocation events."""
        entity_id = event.entity_id
        resource_id = event.get_detail("resource_id")
        allocation_type = event.get_detail("allocation_type")
        if not isinstance(resource_id, str):
            raise ValueError("Resource ID must be a string")
        allocated = self._ensure_resource_list(entity_id, "allocated_resources")
        reserved = self._ensure_resource_list(entity_id, "reserved_resources")
    
        if allocation_type == "assigned":
            if resource_id in reserved:
                reserved.remove(resource_id)
            allocated.append(resource_id)
        elif allocation_type == "reserved":
            reserved.append(resource_id)
        elif allocation_type == "released":
            resources = allocated if resource_id in allocated else reserved
            resources.remove(resource_id)
        elif allocation_type == "transferred":
            target_id = event.get_detail("target_entity_id")
            if not isinstance(target_id, str):
                raise ValueError("Transfer target ID must be a string")
            allocated.remove(resource_id)
            self._ensure_resource_list(target_id, "allocated_resources").append(resource_id)

    def _handle_quality_check(self, event: BaseEvent) -> None:
        """Handle quality check events."""
        entity_id = event.entity_id
        check_result = event.get_detail("check_result")
    
        # Update entity quality status if registered
        if entity_id in self.entity_registry:
            self.entity_registry[entity_id]["last_quality_check"] = {
                "result": check_result,
                "timestamp": event.timestamp
            }

    def _handle_approval(self, event: BaseEvent) -> None:
        """Handle approval events."""
        entity_id = event.entity_id
        approval_status = event.get_detail("approval_status")
        approval_type = event.get_detail("approval_type")
    
        # Update entity approval status if registered
        if entity_id in self.entity_registry:
            approvals = self.entity_registry[entity_id].setdefault("approvals", {})
            if not isinstance(approvals, dict) or not isinstance(approval_type, str):
                raise TypeError("Invalid entity approvals")
            approvals[approval_type] = {
                "status": approval_status,
                "timestamp": event.timestamp
            }

    def _handle_compliance_check(self, event: BaseEvent) -> None:
        """Handle compliance check events."""
        entity_id = event.entity_id
        compliance_status = event.get_detail("compliance_status")
        compliance_type = event.get_detail("compliance_type")
    
        # Update entity compliance status if registered
        if entity_id in self.entity_registry:
            compliance = self.entity_registry[entity_id].setdefault("compliance", {})
            if not isinstance(compliance, dict) or not isinstance(compliance_type, str):
                raise TypeError("Invalid entity compliance state")
            compliance[compliance_type] = {
                "status": compliance_status,
                "timestamp": event.timestamp
            }
