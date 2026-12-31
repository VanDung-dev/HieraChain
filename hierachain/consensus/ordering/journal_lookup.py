"""Incremental stable-ID lookup over the durable ordering journal."""

import hashlib
import threading
from _thread import LockType
from collections.abc import Callable
from typing import Protocol, TypeAlias

from hierachain.core.event_contract import EventConflictError

JournalRecord: TypeAlias = dict[str, object]
JournalCursor: TypeAlias = tuple[int, int]


class JournalTailReader(Protocol):
    def read_since(self, cursor: JournalCursor | None = None) -> tuple[list[JournalRecord], JournalCursor]:
        ...


class JournalEventLookup:
    """Keep ID/channel/content commitments, without retaining journal payloads."""

    def __init__(
        self, journal: JournalTailReader, fingerprint: Callable[[JournalRecord], bytes],
        secure_alias: Callable[[JournalRecord], str | None] | None = None,
    ) -> None:
        self.journal: JournalTailReader = journal
        self.fingerprint: Callable[[JournalRecord], bytes] = fingerprint
        self._secure_alias: Callable[[JournalRecord], str | None] | None = secure_alias
        self._lock: LockType = threading.Lock()
        self._cursor: JournalCursor | None = None
        self._entries: dict[str, tuple[str, bytes] | None] = {}
        self._secure_ids: dict[tuple[str, str], str] = {}

    def resolve_secure_id(self, alias: str, channel_id: str) -> str:
        with self._lock:
            self._refresh()
            return self._secure_ids.get((channel_id, alias), alias)

    def _refresh(self, event_id: str | None = None) -> JournalRecord | None:
        rows, cursor = self.journal.read_since(self._cursor)
        updates: dict[str, tuple[str, bytes] | None] = {}
        aliases: dict[tuple[str, str], str] = {}
        matching_row: JournalRecord | None = None
        for row in rows:
            row_id = row.get("event_id")
            if not isinstance(row_id, str):
                continue
            channel = row.get("channel_id")
            entry: tuple[str, bytes] | None = None
            if isinstance(channel, str):
                entry = (channel, hashlib.sha256(self.fingerprint(row)).digest())
                alias = self._secure_alias(row) if self._secure_alias is not None else None
                if alias is not None and alias != row_id:
                    aliases.setdefault((channel, alias), row_id)
            if row_id in updates or row_id in self._entries:
                previous = updates.get(row_id, self._entries.get(row_id))
                if previous != entry:
                    entry = None
            updates[row_id] = entry
            if row_id == event_id:
                matching_row = row
        self._entries.update(updates)
        for key, row_id in aliases.items():
            self._secure_ids.setdefault(key, row_id)
        self._cursor = cursor
        return matching_row

    def find(
        self, event_id: str, channel_id: str, candidate: JournalRecord,
    ) -> JournalRecord | None:
        """Read new frames, reject conflicting IDs, and return a matching record.

        A hit already represented in live ordering/storage never reaches here.
        An older journal-only hit still reads history to recover its payload.
        """
        with self._lock:
            matching_row: JournalRecord | None = self._refresh(event_id)
            if event_id not in self._entries:
                return None
            expected = (channel_id, hashlib.sha256(self.fingerprint(candidate)).digest())
            if self._entries[event_id] != expected:
                raise EventConflictError(f"Event ID {event_id} is already bound to different content")
            if matching_row is not None:
                return matching_row

            # Retain only compact commitments. Recover an older orphan's full
            # payload from disk, validating every occurrence before requeueing.
            history, _ = self.journal.read_since()
            for row in history:
                if row.get("event_id") != event_id:
                    continue
                actual = (row.get("channel_id"), hashlib.sha256(self.fingerprint(row)).digest())
                if actual != expected:
                    raise EventConflictError(f"Event ID {event_id} is already bound to different content")
                matching_row = row
            if matching_row is None:
                raise ValueError(f"Event ID {event_id} is missing from the journal")
            return matching_row
