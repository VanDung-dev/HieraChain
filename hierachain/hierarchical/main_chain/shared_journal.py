"""One Main Chain journal per file, shared by the chains of this process."""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hierachain.journal.journal import EventJournal

_ACTIVE_LOG = "main_chain_journal.arrow"
_lock = threading.Lock()
_open_journals: dict[Path, tuple[EventJournal, int]] = {}


def acquire_journal(chain_name: str) -> tuple[Path, EventJournal]:
    from hierachain.journal.journal import EventJournal

    storage_dir = f"mainchain_{re.sub(r'[^A-Za-z0-9_-]', '_', chain_name)}/journal"
    key = Path.cwd() / storage_dir / _ACTIVE_LOG
    with _lock:
        journal, users = _open_journals.get(key) or (
            EventJournal(storage_dir=storage_dir, active_log_name=_ACTIVE_LOG), 0
        )
        _open_journals[key] = (journal, users + 1)
    return key, journal


def release_journal(key: Path) -> None:
    with _lock:
        journal, users = _open_journals.pop(key)
        if users > 1:
            _open_journals[key] = (journal, users - 1)
            return
    journal.close()
