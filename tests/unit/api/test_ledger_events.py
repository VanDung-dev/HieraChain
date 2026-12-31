"""Unit tests for API ledger event endpoints."""

import threading
from typing import cast
from unittest.mock import patch

import pytest
from fastapi import BackgroundTasks

from hierachain.api.ledger.events import add_event
from hierachain.api.ledger.schemas import EventRequest
from hierachain.consensus.ordering.types import EventAdmission
from hierachain.hierarchical.hierarchy_manager import HierarchyManager


class _SubChain:
    chain = []
    pending_events = []
    writer_thread: int | None = None

    def add_event_result(self, event: dict[str, object]) -> EventAdmission:
        self.writer_thread = threading.get_ident()
        return EventAdmission("evt-authoritative-id", True)


class _Manager:
    def __init__(self, sub_chain: _SubChain) -> None:
        self.sub_chain: _SubChain = sub_chain

    def get_sub_chain(self, chain_name: str) -> _SubChain:
        return self.sub_chain


@pytest.mark.asyncio
async def test_add_event_returns_authoritative_event_id() -> None:
    sub_chain = _SubChain()
    request = EventRequest(entity_id="ENTITY-001", event_type="quality_check")

    with patch(
        "hierachain.api.ledger.events.process_event_details",
        return_value=({}, None),
    ):
        response = await add_event(
            "test-chain",
            request,
            BackgroundTasks(),
            {"user_id": "tester"},
            cast(HierarchyManager, _Manager(sub_chain)),
        )

    assert response.event_id == "evt-authoritative-id"
    assert sub_chain.writer_thread is not None and sub_chain.writer_thread != threading.get_ident()
