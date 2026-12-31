"""The owner-only JSON file that provisions API keys for a server."""

import json
import os
import threading
import time
from _thread import LockType
from collections.abc import Iterator, Mapping
from pathlib import Path

from hierachain.config.secure_logging import SecureLogger
from hierachain.config.serialization import dumps_json, loads_json
from hierachain.config.settings import get_settings
from hierachain.security.auth_stores import RedisRevocationStore, SQLiteRevocationStore
from hierachain.security.key_records import build_key_record, generate_api_key
from hierachain.security.key_store import HashedKeyStorage

logger = SecureLogger("hierachain.security.key_file")

API_KEY_SCOPES = (
    "events", "chains", "chains:manage", "proofs", "admin", "organizations:manage", "channels:manage",
    "federation:access", "federation:manage", "all",
)
_RECORD_FIELDS = {"user_id", "permissions", "app_details", "created_at", "expires_at"}


def _is_valid_record(api_key: str, details: Mapping[str, object]) -> bool:
    user_id = details.get("user_id")
    permissions = details.get("permissions")
    return (
        len(api_key) >= 32
        and not set(details) - _RECORD_FIELDS
        and isinstance(user_id, str)
        and bool(user_id.strip())
        and isinstance(permissions, list)
        and bool(permissions)
        and all(isinstance(scope, str) and scope for scope in permissions)
        and isinstance(details.get("app_details", {}), dict)
        and isinstance(details.get("expires_at"), (int, float, type(None)))
    )


def load_key_file(path: str | Path) -> dict[str, dict[str, object]]:
    try:
        records = loads_json(Path(path).read_bytes())
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError("Cannot load HRC_API_KEYS_FILE") from exc
    if not isinstance(records, dict) or not records:
        raise RuntimeError("HRC_API_KEYS_FILE must contain a nonempty key map")
    valid: dict[str, dict[str, object]] = {}
    for api_key, details in records.items():
        if not isinstance(details, dict) or not _is_valid_record(api_key, details):
            raise RuntimeError("HRC_API_KEYS_FILE contains an invalid key record")
        valid[api_key] = dict(details)
    if os.stat(path).st_mode & 0o077:
        raise RuntimeError("HRC_API_KEYS_FILE must be owner-only (0600)")
    return valid


def has_active_key(records: Mapping[str, Mapping[str, object]]) -> bool:
    expirations = [details.get("expires_at") for details in records.values()]
    return any(not isinstance(expires_at, (int, float)) or expires_at > time.time() for expires_at in expirations)


class KeyFile(Mapping[str, object]):
    def __init__(self, path: str | Path) -> None:
        self._path: Path = Path(path)
        self._lock: LockType = threading.Lock()
        self._version: tuple[int, ...] | None = self._current_version()
        self._records: HashedKeyStorage = HashedKeyStorage()
        self._records.update(self._load())

    def _load(self) -> dict[str, dict[str, object]]:
        records = load_key_file(self._path)
        if not has_active_key(records):
            raise RuntimeError("HRC_API_KEYS_FILE contains no active API key")
        return records

    def _current_version(self) -> tuple[int, ...] | None:
        try:
            status = os.stat(self._path)
        except OSError:
            return None
        return status.st_mtime_ns, status.st_ctime_ns, status.st_ino, status.st_size

    def _current_records(self) -> HashedKeyStorage:
        version = self._current_version()
        with self._lock:
            if version != self._version:
                self._version = version
                records = HashedKeyStorage()
                try:
                    records.update(self._load())
                except RuntimeError as exc:
                    logger.error("Kept the previous API keys: the changed key file is unusable", error=str(exc))
                else:
                    self._records = records
                    logger.info("API key file reloaded", keys=len(records))
            return self._records

    def __getitem__(self, api_key: str) -> object:
        return self._current_records()[api_key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._current_records())

    def __len__(self) -> int:
        return len(self._current_records())


def add_key_to_file(path: Path, user_id: str, permissions: list[str], expires_in: int | None) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as file:
            records: dict[str, object] = dict(load_key_file(path)) if path.exists() else {}
            api_key = generate_api_key(user_id)
            records[api_key] = build_key_record(user_id, permissions, expires_in=expires_in)
            file.write(dumps_json(records, indent=2).encode("utf-8"))
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return api_key


def open_revocation_store() -> RedisRevocationStore | SQLiteRevocationStore:
    settings = get_settings()
    if settings.AUTH_STATE_REDIS_URL:
        return RedisRevocationStore(settings.AUTH_STATE_REDIS_URL)
    return SQLiteRevocationStore(settings.API_KEY_REVOCATIONS_DB)
