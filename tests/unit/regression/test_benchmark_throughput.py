"""Benchmark workloads exercise signatures and count only committed events."""

import asyncio
from pathlib import Path

import pytest

from hierachain.consensus.ordering.certifier import EventCertifier
from hierachain.consensus.ordering.processor import _extract_verification_items
from hierachain.consensus.ordering.types import EventStatus, PendingEvent
from scripts import benchmark_throughput as benchmark
from tests.support.clock import FIXED_NOW


def test_signed_workload_and_committed_measurement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HRC_BENCHMARK_DB_URL", "sqlite:///:memory:")
    monkeypatch.setenv("HRC_BENCHMARK_JOURNAL_DIR", str(tmp_path / "data" / "journal"))
    event = benchmark.generate_events(1)[0]
    pending = PendingEvent("signed", event, "default", "org1", FIXED_NOW, EventStatus.PENDING)
    assert len(_extract_verification_items([pending])[0]) == 1
    assert EventCertifier().validate(pending)["valid"]
    details = event["details"]
    assert isinstance(details, dict)
    details["payload"] = "tampered"
    assert not EventCertifier().validate(pending)["valid"]

    result = asyncio.run(benchmark.run_benchmark(3, 2))
    assert result["events_committed"] == 3
    assert result["events_rejected"] == result["events_unfinished"] == 0
    assert result["committed_events_per_second"] == 3 / result["duration_seconds"]
    p95 = result["latency_p95_seconds"]
    p99 = result["latency_p99_seconds"]
    assert p95 is not None and p99 is not None and 0 <= p95 <= p99

    def invalid_events(count: int) -> list[dict[str, object]]:
        return [{"entity_id": "", "event": "created", "timestamp": FIXED_NOW} for _ in range(count)]

    monkeypatch.setattr(benchmark, "generate_events", invalid_events)
    with pytest.raises(RuntimeError, match="Benchmark incomplete"):
        asyncio.run(benchmark.run_benchmark(1, 1))
