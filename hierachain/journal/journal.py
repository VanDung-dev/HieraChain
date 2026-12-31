"""
Event Journal System for HieraChain.

This module provides a durability layer to ensure that events are
safely persisted to physical storage before being processed.
This protects against data loss during power failures, system crashes, or
rapid shutdowns.

Path/file helpers and the Arrow codec live in ``journal_io`` and
``journal_codec`` so this module keeps only the journal lifecycle.
"""

import logging
import os
import re
import struct
import threading
import time
import zlib
from _thread import LockType
from collections.abc import Generator, Mapping, Set
from pathlib import Path
from typing import BinaryIO, cast

import pyarrow as pa
import pyarrow.parquet as pq

from hierachain.core.block import EVENT_SCHEMA as _EVENT_SCHEMA
from hierachain.journal.journal_codec import (
    _iterate_journal_batches,
    _pack_extra_fields,
    _process_details_field,
    _serialize_arrow_batch,
    _serialize_data_field,
    _unpack_row_data,
)
from hierachain.journal.journal_constants import (
    _JOURNAL_MAX_FILE_SIZE,
    _JOURNAL_MAX_FRAME_SIZE,
)
from hierachain.journal.journal_io import (
    _build_storage_path,
    _file_write_state,
    _is_parquet_file,
    _open_safe_file,
    _open_storage_directory,
    _rename_safe_file,
    _repair_truncated_active_file,
    _validate_storage_dir_input,
)

try:
    import fcntl
except ImportError:  # Keep package importable on platforms without POSIX locks.
    fcntl = None

logger = logging.getLogger(__name__)


class _BoundedReader:
    def __init__(self, handle: BinaryIO, limit: int) -> None:
        self._handle: BinaryIO = handle
        self._limit: int = limit

    def read(self, size: int = -1) -> bytes:
        remaining = self._limit - self._handle.tell()
        if remaining <= 0:
            return b""
        if size is None or size < 0 or size > remaining:
            size = remaining
        return self._handle.read(size)

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        return self._handle.seek(offset, whence)

    def tell(self) -> int:
        return self._handle.tell()

    def __getattr__(self, name: str) -> object:
        return getattr(self._handle, name)


class _Append:
    __slots__ = ("durable", "start")

    def __init__(self, start: int) -> None:
        self.start: int = start
        self.durable: bool | None = None


def _sync_error(journal_file: BinaryIO | None) -> Exception | None:
    try:
        if journal_file is None:
            raise OSError("Journal writer closed before synchronization")
        os.fsync(journal_file.fileno())
    except (OSError, ValueError) as exc:
        return exc
    return None


class EventJournal:
    """
    Append-only journal for durable event logging using Apache Arrow.

    This class handles writing critical events to disk as serialized Arrow
    RecordBatches with synchronous flushing to guarantee persistence. Using
    Arrow provides faster IO and ensures schema consistency early in the
    pipeline.
    """

    @staticmethod
    def _validate_filename(name: str) -> None:
        """
        Validate filename against strict security rules (CWE-22).
        Allowed: alphanumeric, underscore, hyphen, single dot.
        """
        # Strict allowlist approach.
        pattern = r"^[a-zA-Z0-9_\-]+(\.[a-zA-Z0-9]+)?$"
        if not re.match(pattern, name):
            raise ValueError(
                f"Security: Invalid filename '{name}'. "
                "Allowed: [a-zA-Z0-9_-] and single optional extension."
            )

    def __init__(
        self, storage_dir: str = "data/journal", active_log_name: str = "current.arrow"
    ) -> None:
        """
        Initialize the event journal.

        Args:
            storage_dir: Directory to store journal files.
            active_log_name: Name of the active journal file.
        """
        if fcntl is None or not all(hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW")):
            raise RuntimeError("EventJournal requires POSIX file locks and no-follow directory opens")
        # Strictly validate storage_dir input string first
        _validate_storage_dir_input(storage_dir)

        data_root = Path("data").absolute()

        # Build a safe storage path anchored to data_root from sanitized components
        self.storage_path: Path = _build_storage_path(data_root, storage_dir)

        # Enforce storage_path stays within data_root as an additional guard
        in_root = (
            os.path.commonpath(
                [str(data_root), str(self.storage_path)]
            ) == str(data_root)
        )
        if not in_root:
            raise ValueError(
                "Security: Storage path %s must be within %s",
                self.storage_path, data_root
            )

        safe_log_name = os.path.basename(active_log_name)
        self._validate_filename(safe_log_name)

        # Build active log file path strictly inside storage_path
        self.active_log_file: Path = self.storage_path / safe_log_name
        self._legacy_active_file: Path | None = (
            self.active_log_file.with_suffix(".parquet")
            if self.active_log_file.suffix != ".parquet"
            else None
        )

        try:
            self.active_log_file.relative_to(self.storage_path)
        except ValueError as exc:
            raise ValueError(
                f"Security: Log file path {self.active_log_file} "
                f"escapes storage directory {self.storage_path}"
            ) from exc

        if self.active_log_file.is_symlink():
            raise ValueError("Security: active log file cannot be a symlink")

        self._journal_file: BinaryIO | None = None
        self._lease_file: BinaryIO | None = None
        self._schema: pa.Schema = _EVENT_SCHEMA
        self._lock: LockType = threading.Lock()
        self._sync_done: threading.Condition = threading.Condition(self._lock)
        self._unsynced: list[_Append] = []
        self._syncing: bool = False
        self._prefix_durable: bool = False
        self._write_poisoned: bool = False
        self._synced_file_state: tuple[int, int, int, int, int] | None = None

        # Ensure directory exists
        descriptor = _open_storage_directory(self.storage_path, create=True)
        os.close(descriptor)

        # Open the active log file
        self._open_journal()

    def _open_journal(self) -> None:
        """Open the active Arrow IPC journal for append-only writes."""
        self._synced_file_state = None
        self._acquire_writer_lease()
        try:
            if self.active_log_file.exists() and _is_parquet_file(self.active_log_file):
                legacy_file = self.storage_path / (
                    f"{self.active_log_file.stem}_legacy_{time.time_ns()}.parquet"
                )
                _rename_safe_file(self.active_log_file, legacy_file)
            if self.active_log_file.exists():
                _repair_truncated_active_file(self.active_log_file)
            self._journal_file = _open_safe_file(self.active_log_file, "ab", buffering=0)
            self._write_poisoned = False
        except (OSError, ValueError, RuntimeError) as e:
            self._release_writer_lease()
            logger.critical("Failed to open event journal: %s", e)
            raise

    def _acquire_writer_lease(self) -> None:
        """Reject another owning instance/process before touching journal data."""
        if self._lease_file is not None:
            return
        if fcntl is None:
            raise RuntimeError("EventJournal requires POSIX file locks")
        # Public journal filenames cannot start with a dot. Keep the lease
        # outside that namespace so an active *.lock file cannot rotate it.
        path = self.storage_path / f".writer_{self.active_log_file.stem}.lock"
        handle = _open_safe_file(path, "ab", buffering=0)
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            raise RuntimeError("Journal path already has an owning writer") from exc
        self._lease_file = handle

    def _release_writer_lease(self) -> None:
        handle = self._lease_file
        if handle is not None:
            self._lease_file = None
            handle.close()

    def _close_writer(self) -> None:
        self._synced_file_state = None
        if self._journal_file is not None:
            try:
                self._journal_file.close()
            except (OSError, ValueError) as e:
                logger.debug("Error closing journal writer: %s", e)
            self._journal_file = None

    def _should_rotate(self) -> bool:
        try:
            return self.active_log_file.exists() and self.active_log_file.stat().st_size >= _JOURNAL_MAX_FILE_SIZE
        except OSError:
            return False

    def _rotate_if_needed(self) -> None:
        if not self._should_rotate():
            return
        try:
            self._close_writer()
            ts = time.time_ns()
            rotated = self.storage_path / f"{self.active_log_file.stem}_{ts}.arrow"
            _rename_safe_file(self.active_log_file, rotated)
            self._open_journal()
        except OSError as e:
            logger.error("Journal rotation failed: %s", e)
            if self._journal_file is None:
                try:
                    self._open_journal()
                except (OSError, ValueError, RuntimeError) as ex:
                    logger.debug("Error reopening journal after rotation failure: %s", ex)

    def _dict_to_arrow_batch(self, event_data: Mapping[str, object]) -> pa.RecordBatch:
        """
        Convert a raw event dictionary to an Arrow RecordBatch.
        Handles packing of extra fields into 'data' binary column.
        """
        ev = dict(event_data)
        _process_details_field(ev)
        _pack_extra_fields(ev, event_data)
        _serialize_data_field(ev)

        # Create RecordBatch (size 1)
        try:
            pydict = {name: [ev.get(name)] for name in self._schema.names}
            batch = pa.record_batch(pydict, schema=self._schema)
            return batch
        except (pa.ArrowInvalid, pa.ArrowTypeError) as e:
            event_id = ev.get("event_id", "unknown")
            logger.error("Schema conversion error for event %s: %s", event_id, e)
            raise

    def _rollback_failed_append(self, start_offset: int) -> bool:
        """Remove a failed frame before allowing another append."""
        self._synced_file_state = None
        try:
            if self._journal_file is None:
                raise OSError("Journal writer closed during append rollback")
            self._journal_file.flush()
            fd = self._journal_file.fileno()
            os.ftruncate(fd, start_offset)
            os.fsync(fd)
            self._synced_file_state = _file_write_state(fd)
            return True
        except (OSError, ValueError) as exc:
            self._write_poisoned = True
            logger.critical(
                "Journal append rollback failed; refusing future writes until reopen: %s",
                exc,
            )
            return False

    def _append_event(self, event_data: Mapping[str, object]) -> _Append | None:
        with self._lock:
            if self._should_rotate():
                self._drain_appends()
            if self._write_poisoned:
                logger.critical("Journal writer is poisoned; refusing append")
                return None
            if self._journal_file is None:
                self._open_journal()
            if not self._unsynced:
                self._rotate_if_needed()
            if self._journal_file is None:
                return None
            try:
                state = _file_write_state(self._journal_file.fileno())
            except (OSError, ValueError) as e:
                logger.critical("Could not inspect journal before append: %s", e)
                return None
            start_offset = state[2]
            append_started: bool = False
            try:
                batch = self._dict_to_arrow_batch(event_data)
                payload = _serialize_arrow_batch(batch)
                if len(payload) > _JOURNAL_MAX_FRAME_SIZE:
                    raise OSError(
                        f"Serialized journal frame exceeds {_JOURNAL_MAX_FRAME_SIZE} bytes"
                    )
                header = struct.pack(
                    "<II", len(payload), zlib.crc32(payload) & 0xFFFFFFFF
                )
                for chunk in (header, payload):
                    remaining: memoryview[int] = memoryview(chunk)
                    while remaining:
                        append_started = True
                        written = self._journal_file.write(remaining)
                        if written is None or written <= 0:
                            raise OSError("Journal write made no progress")
                        remaining = remaining[written:]
                self._journal_file.flush()
            except (OSError, pa.ArrowException) as e:
                logger.critical("CRITICAL: Failed to write to event journal: %s", e)
                if append_started:
                    self._rollback_failed_append(start_offset)
                return None
            if not self._unsynced:
                self._prefix_durable = state == self._synced_file_state
            self._synced_file_state = None
            entry = _Append(start_offset)
            self._unsynced.append(entry)
            return entry

    def _await_durable(self, entry: _Append) -> bool:
        while True:
            with self._lock:
                while self._syncing and entry.durable is None:
                    self._sync_done.wait()
                if entry.durable is not None:
                    return entry.durable
                self._syncing = True
                count = len(self._unsynced)
                journal_file = self._journal_file
            error: Exception | None = OSError("Journal synchronization was interrupted")
            try:
                error = _sync_error(journal_file)
            finally:
                with self._lock:
                    self._syncing = False
                    self._settle_appends(count, error)

    def _settle_appends(self, count: int, error: Exception | None) -> None:
        self._sync_done.notify_all()
        if error is None and not self._write_poisoned:
            for entry in self._unsynced[:count]:
                entry.durable = True
            del self._unsynced[:count]
            self._prefix_durable = True
            if not self._unsynced and self._journal_file is not None:
                self._synced_file_state = _file_write_state(self._journal_file.fileno())
        elif self._unsynced:
            logger.critical("CRITICAL: Failed to write to event journal: %s", error)
            if not self._write_poisoned:
                self._rollback_failed_append(self._unsynced[0].start)
            for entry in self._unsynced:
                entry.durable = False
            self._unsynced.clear()

    def _drain_appends(self) -> None:
        while self._syncing:
            self._sync_done.wait()
        if self._unsynced:
            self._settle_appends(len(self._unsynced), _sync_error(self._journal_file))

    def flush(self) -> None:
        """Flush the journal file and synchronize it to disk."""
        with self._lock:
            self._drain_appends()
            if self._journal_file is not None:
                try:
                    self._journal_file.flush()
                    os.fsync(self._journal_file.fileno())
                    self._synced_file_state = _file_write_state(self._journal_file.fileno())
                except (OSError, ValueError) as ex:
                    logger.debug("Error flushing journal on flush: %s", ex)

    def log_event(self, event_data: Mapping[str, object]) -> bool:
        """Write an event and return once an fsync covers it.

        Concurrent callers share one fsync; a failed fsync rejects its whole group.
        """
        entry = self._append_event(event_data)
        return entry is not None and self._await_durable(entry)

    def _get_journal_files(self) -> list[Path]:
        files: list[Path] = list(self.storage_path.glob(f"{self.active_log_file.stem}_*.parquet"))
        files += list(self.storage_path.glob(f"{self.active_log_file.stem}_*.arrow"))
        files += list(self.storage_path.glob(f"{self.active_log_file.stem}_*.log"))
        if self._legacy_active_file and self._legacy_active_file.exists():
            files.append(self._legacy_active_file)
        ordered_files = sorted(
            set(files) - {self.active_log_file},
            key=self._journal_file_order,
        )
        if self.active_log_file.exists():
            ordered_files.append(self.active_log_file)
        return ordered_files

    def _journal_file_order(self, path: Path) -> tuple[int, int]:
        prefix = f"{self.active_log_file.stem}_"
        suffix: str = path.stem.removeprefix(prefix) if path.stem.startswith(prefix) else path.stem
        if suffix.startswith("legacy_"):
            suffix = suffix.removeprefix("legacy_")
            rank: int = 0
        else:
            rank = 1
        marker = suffix.split("_", 1)[0]
        try:
            timestamp: int = int(marker)
        except ValueError:
            timestamp = 0
        return rank, timestamp

    def _iter_parquet_file(self, path: Path) -> Generator[dict[str, object], None, None]:
        if path.suffix == ".parquet":
            try:
                with _open_safe_file(path, "rb") as handle:
                    table = pq.read_table(handle, schema=self._schema)
                for batch in table.to_batches():
                    for row in batch.to_pylist():
                        yield cast(dict[str, object], _unpack_row_data(row))
            except (OSError, ValueError, pa.ArrowException) as exc:
                raise ValueError(f"Could not replay legacy Parquet journal {path}: {exc}") from exc
            return

        with _open_safe_file(path, "rb") as handle:
            yield from _iterate_journal_batches(handle, self._schema)

    def replay(self) -> Generator[dict[str, object], None, None]:
        """
        Replay all events from the journal.
        Reads binary Arrow batches and yields them as Dictionaries.
        """
        handles: list[tuple[Path, BinaryIO, int]] = []
        with self._lock:
            self._drain_appends()
            if self._journal_file is not None:
                try:
                    self._journal_file.flush()
                    os.fsync(self._journal_file.fileno())
                    self._synced_file_state = _file_write_state(
                        self._journal_file.fileno()
                    )
                except (OSError, ValueError) as exc:
                    logger.debug("Error flushing journal before replay: %s", exc)
            files = self._get_journal_files()
            try:
                for path in files:
                    try:
                        handle = _open_safe_file(path, "rb")
                    except (OSError, ValueError) as exc:
                        if path.suffix == ".parquet":
                            raise ValueError(
                                f"Could not replay legacy Parquet journal {path}: {exc}"
                            ) from exc
                        raise
                    try:
                        size = os.fstat(handle.fileno()).st_size
                    except OSError:
                        handle.close()
                        raise
                    handles.append((path, handle, size))
            except Exception:
                for _, handle, _ in handles:
                    handle.close()
                raise
        try:
            for path, handle, size in handles:
                if path.suffix == ".parquet":
                    try:
                        table = pq.read_table(handle, schema=self._schema)
                    except (OSError, ValueError, pa.ArrowException) as exc:
                        raise ValueError(
                            f"Could not replay legacy Parquet journal {path}: {exc}"
                        ) from exc
                    for batch in table.to_batches():
                        for row in batch.to_pylist():
                            yield cast(dict[str, object], _unpack_row_data(row))
                else:
                    yield from _iterate_journal_batches(
                        cast(BinaryIO, _BoundedReader(handle, size)),
                        self._schema,
                    )
        finally:
            for _, handle, _ in handles:
                try:
                    handle.close()
                except OSError:
                    pass

    def read_since(
        self, cursor: tuple[int, int] | None = None,
    ) -> tuple[list[dict[str, object]], tuple[int, int]]:
        """Read durable frames after an inode/offset cursor, including rotated files.

        A removed or truncated cursor fails closed. Legacy Parquet is read only
        during the initial scan; subsequent reads start at a verified Arrow boundary.
        ACKed writes already cover their file state with fsync. Read-back syncs
        again only if that state is unknown or has changed, and still reads disk.
        Appends still waiting for their shared fsync are left for a later read.
        """
        with self._lock:
            if self._unsynced and not self._prefix_durable:
                self._drain_appends()
            durable_size = self._unsynced[0].start if self._unsynced else None
            if self._journal_file is None:
                raise RuntimeError("Cannot read a closed event journal")
            self._journal_file.flush()
            file_state = _file_write_state(self._journal_file.fileno())
            if durable_size is None and file_state != self._synced_file_state:
                # ACKed appends already synchronized this exact state. Reopen,
                # external changes, or uncertain writes require a fresh sync.
                self._synced_file_state = None
                os.fsync(self._journal_file.fileno())
                self._synced_file_state = _file_write_state(self._journal_file.fileno())
            # ponytail: enumerate archive names per tail read; compact archives
            # only when file-count profiling warrants a persistent manifest.
            files: list[Path] = self._get_journal_files()
            if not files or files[-1] != self.active_log_file:
                raise ValueError("Active journal file is missing")
            active_state = self.active_log_file.stat()
            if (active_state.st_dev, active_state.st_ino) != file_state[:2]:
                raise ValueError("Active journal file was replaced")
            if cursor is not None:
                position = next((i for i, path in enumerate(files) if path.stat().st_ino == cursor[0]), None)
                if position is None:
                    raise ValueError("Journal cursor file is missing")
                files = files[position:]
                if cursor[1] > files[0].stat().st_size:
                    raise ValueError("Journal cursor file was truncated")
            records: list[dict[str, object]] = []
            for i, path in enumerate(files):
                if path.suffix == ".parquet":
                    records.extend(self._iter_parquet_file(path))
                    continue
                with _open_safe_file(path, "rb") as handle:
                    if i == 0 and cursor is not None:
                        handle.seek(cursor[1])
                    source: BinaryIO = handle
                    if durable_size is not None and path == self.active_log_file:
                        source = cast(BinaryIO, _BoundedReader(handle, durable_size))
                    records.extend(_iterate_journal_batches(source, self._schema))
                    next_cursor = (path.stat().st_ino, handle.tell())
            return records, next_cursor

    def close(self) -> None:
        """Close the journal file handle."""
        with self._lock:
            self._drain_appends()
            self._close_writer()
            self._release_writer_lease()

    def clear(self) -> None:
        """Clear the current journal."""
        with self._lock:
            self._drain_appends()
            self._acquire_writer_lease()
            self._close_writer()
            try:
                for jf in self._get_journal_files():
                    try:
                        descriptor = _open_storage_directory(jf.parent)
                        try:
                            os.unlink(jf.name, dir_fd=descriptor)
                            os.fsync(descriptor)
                        finally:
                            os.close(descriptor)
                    except OSError:
                        pass
                self._open_journal()
                logger.info("Event journal cleared (Arrow format).")
            except OSError as e:
                logger.error("Failed to clear journal: %s", e)


    def compact_journal(self, ordered_event_ids: Set[str]) -> int:
        """Delete rotated archives whose records are all confirmed ordered.

        The active file is never touched. Archives containing any
        unconfirmed record, tombstone, or unreadable content are kept.
        """
        removed: int = 0
        with self._lock:
            for path in self._get_journal_files():
                if path == self.active_log_file:
                    continue
                try:
                    records = list(self._iter_parquet_file(path))
                except Exception:
                    logger.warning("Keeping unreadable journal archive %s during compaction", path)
                    continue
                droppable = all(
                    (isinstance(record.get("event_id"), str) and record["event_id"] in ordered_event_ids)
                    or record.get("event") == "$SYSTEM_BLOCK_CUT"
                    for record in records
                )
                if not droppable:
                    continue
                try:
                    descriptor = _open_storage_directory(path.parent)
                    try:
                        os.unlink(path.name, dir_fd=descriptor)
                        os.fsync(descriptor)
                    finally:
                        os.close(descriptor)
                    removed += 1
                except OSError:
                    logger.warning("Could not compact journal archive %s", path)
        if removed:
            logger.info("Journal compaction removed %d archive file(s)", removed)
        return removed


# Backward-compatible alias; the event ledger calls this an event journal.
TransactionJournal = EventJournal
