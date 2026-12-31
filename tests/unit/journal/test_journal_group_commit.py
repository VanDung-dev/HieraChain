"""Concurrent journal appends share one fsync without weakening durable acknowledgement."""

import os
import threading
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import pytest

from hierachain.journal.journal import EventJournal
from tests.support.clock import FIXED_NOW

_WAIT = 10


def _record(name: str) -> dict[str, object]:
    return {"event_id": name, "entity_id": name, "event": "created", "timestamp": FIXED_NOW}


def _ids(journal: EventJournal) -> list[object]:
    return [row["event_id"] for row in journal.replay()]


class _HeldSync:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, failures: int = 0) -> None:
        self.started: threading.Event = threading.Event()
        self.release: threading.Event = threading.Event()
        self.failures: int = failures
        self.calls: int = 0
        self._fsync: Callable[[int], None] = os.fsync
        monkeypatch.setattr(os, "fsync", self)

    def __call__(self, fd: int) -> None:
        self.calls += 1
        call = self.calls
        if call == 1:
            self.started.set()
            assert self.release.wait(_WAIT)
        if call <= self.failures:
            raise OSError("injected fsync failure")
        self._fsync(fd)


class _HeldGroup:
    def __init__(self, journal: EventJournal, monkeypatch: pytest.MonkeyPatch, failures: int = 0) -> None:
        self.journal: EventJournal = journal
        self.appended: threading.Semaphore = threading.Semaphore(0)
        append = journal._append_event

        def observed(event_data: Mapping[str, object]) -> object:
            entry = append(event_data)
            self.appended.release()
            return entry

        monkeypatch.setattr(journal, "_append_event", observed)
        self.sync: _HeldSync = _HeldSync(monkeypatch, failures)

    def submit(self, pool: ThreadPoolExecutor, names: list[str]) -> list[Future[bool]]:
        futures: list[Future[bool]] = [pool.submit(self.journal.log_event, _record(names[0]))]
        assert self.sync.started.wait(_WAIT)
        futures += [pool.submit(self.journal.log_event, _record(name)) for name in names[1:]]
        for _ in names:
            assert self.appended.acquire(timeout=_WAIT)
        return futures


@pytest.fixture
def journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[EventJournal]:
    monkeypatch.chdir(tmp_path)
    instance = EventJournal(storage_dir="group")
    assert instance.log_event(_record("base"))
    yield instance
    instance.close()


@pytest.fixture
def pool() -> Iterator[ThreadPoolExecutor]:
    with ThreadPoolExecutor(max_workers=8) as executor:
        yield executor


def test_concurrent_appends_share_one_fsync(
    journal: EventJournal, pool: ThreadPoolExecutor, monkeypatch: pytest.MonkeyPatch,
) -> None:
    group = _HeldGroup(journal, monkeypatch)
    futures = group.submit(pool, ["a", "b", "c", "d", "e"])
    assert not any(future.done() for future in futures)
    group.sync.release.set()

    assert all(future.result(_WAIT) for future in futures)
    assert group.sync.calls == 2
    assert sorted(map(str, _ids(journal))) == ["a", "b", "base", "c", "d", "e"]


def test_failed_fsync_rejects_the_whole_group_and_keeps_the_journal_usable(
    journal: EventJournal, pool: ThreadPoolExecutor, monkeypatch: pytest.MonkeyPatch,
) -> None:
    group = _HeldGroup(journal, monkeypatch, failures=1)
    futures = group.submit(pool, ["a", "b", "c"])
    group.sync.release.set()

    assert [future.result(_WAIT) for future in futures] == [False, False, False]
    assert journal.log_event(_record("later"))
    assert _ids(journal) == ["base", "later"]


def test_failed_group_rollback_refuses_writes_until_reopen(
    journal: EventJournal, pool: ThreadPoolExecutor, monkeypatch: pytest.MonkeyPatch,
) -> None:
    group = _HeldGroup(journal, monkeypatch, failures=2)
    futures = group.submit(pool, ["a", "b"])
    group.sync.release.set()

    assert [future.result(_WAIT) for future in futures] == [False, False]
    assert not journal.log_event(_record("refused"))
    journal.close()
    reopened = EventJournal(storage_dir="group")
    try:
        assert reopened.log_event(_record("later"))
        assert _ids(reopened) == ["base", "later"]
    finally:
        reopened.close()


def test_partial_append_during_a_group_sync_removes_only_its_own_frame(
    journal: EventJournal, pool: ThreadPoolExecutor, monkeypatch: pytest.MonkeyPatch,
) -> None:
    group = _HeldGroup(journal, monkeypatch)
    futures = group.submit(pool, ["a", "b"])
    writer = journal._journal_file
    assert writer is not None

    class FullDisk:
        def write(self, data: bytes) -> int:
            writer.write(data[:3])
            raise OSError("injected partial write")

        def __getattr__(self, name: str) -> object:
            return getattr(writer, name)

    monkeypatch.setattr(journal, "_journal_file", FullDisk())
    assert not journal.log_event(_record("partial"))
    monkeypatch.setattr(journal, "_journal_file", writer)
    group.sync.release.set()

    assert [future.result(_WAIT) for future in futures] == [True, True]
    assert _ids(journal) == ["base", "a", "b"]


def test_tail_read_excludes_frames_waiting_for_their_fsync(
    journal: EventJournal, pool: ThreadPoolExecutor, monkeypatch: pytest.MonkeyPatch,
) -> None:
    group = _HeldGroup(journal, monkeypatch)
    futures = group.submit(pool, ["a", "b"])
    rows, cursor = journal.read_since()
    group.sync.release.set()
    assert all(future.result(_WAIT) for future in futures)

    assert [row["event_id"] for row in rows] == ["base"]
    assert [row["event_id"] for row in journal.read_since(cursor)[0]] == ["a", "b"]


def test_close_settles_appends_still_being_synchronized(
    journal: EventJournal, pool: ThreadPoolExecutor, monkeypatch: pytest.MonkeyPatch,
) -> None:
    group = _HeldGroup(journal, monkeypatch)
    futures = group.submit(pool, ["a", "b"])
    closing = pool.submit(journal.close)
    group.sync.release.set()
    closing.result(_WAIT)

    assert [future.result(_WAIT) for future in futures] == [True, True]
    reopened = EventJournal(storage_dir="group")
    try:
        assert _ids(reopened) == ["base", "a", "b"]
    finally:
        reopened.close()
