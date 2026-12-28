"""Offline backup/restore with a SHA-256 manifest for a node data directory."""

import hashlib
import os
import shutil
import time
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from hierachain.hierarchical.hierarchy_manager import HierarchyManager

from hierachain.config.serialization import dumps_json, loads_json

MANIFEST_NAME = "manifest.json"
EXTERNAL_DIR = "external"
_DATA_SUFFIXES = {".db", ".sqlite", ".sqlite3", ".arrow", ".parquet"}
_DATA_NAMES = {"snapshot.json", "config.yaml"}


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_data_file(path: Path) -> bool:
    return path.suffix in _DATA_SUFFIXES or path.name in _DATA_NAMES


def collect_backup_inventory(data_dir: Path) -> list[Path]:
    """All durable files under the data directory, excluding backup locks/probes."""
    root = Path(data_dir)
    if not root.is_dir():
        return []
    inventory: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if path.name.startswith(".writer_") or path.name in {".backup.lock", ".startup_probe"}:
            continue
        if _is_data_file(path) or path.suffix in {"-wal", "-shm"} or path.name.endswith(("-wal", "-shm")):
            inventory.append(path)
    return inventory


def default_external_files() -> list[Path]:
    """Identity, trust, API-key and secret files that complete a node backup."""
    from hierachain.config.settings import get_settings

    candidates: list[str] = []
    try:
        current = get_settings()
        candidates.append(current.VALIDATOR_IDENTITY_PATH)
        if current.BLOCK_TRUSTED_KEYS_FILE:
            candidates.append(current.BLOCK_TRUSTED_KEYS_FILE)
    except Exception:
        pass
    env_keys_file = os.getenv("HRC_API_KEYS_FILE", "").strip()
    if env_keys_file:
        candidates.append(env_keys_file)
    candidates.append(".env")
    resolved: list[Path] = []
    seen: set[Path] = set()
    for candidate in candidates:
        path = Path(candidate)
        if not path.is_file():
            continue
        absolute = path.resolve()
        if absolute not in seen:
            seen.add(absolute)
            resolved.append(path)
    return resolved


def create_backup(
    data_dir: str | Path,
    dest_dir: str | Path,
    *,
    extra_files: Iterable[Path] | None = None,
    manager: "HierarchyManager | None" = None,
) -> dict[str, object]:
    """Copy a stopped node's durable files into dest_dir with a SHA-256 manifest.

    When a manager is supplied it is closed first, which stops every writer
    (ordering threads, channel timers, journals) before files are copied.
    """
    source_root = Path(data_dir)
    destination = Path(dest_dir)
    if destination.exists() and any(destination.iterdir()):
        raise ValueError(f"Backup destination {destination} is not empty")
    if manager is not None:
        manager.close()

    destination.mkdir(parents=True, exist_ok=True)
    lock_handle = open(destination / ".backup.lock", "wb")
    try:
        import fcntl

        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        lock_handle.close()
        raise RuntimeError("Another backup is already in progress") from exc

    entries: list[dict[str, object]] = []
    try:
        for path in collect_backup_inventory(source_root):
            relative = path.relative_to(source_root)
            stored = Path("files") / relative
            _copy_with_hash(path, destination / stored)
            entries.append(
                {
                    "stored": stored.as_posix(),
                    "origin": "data",
                    "relative": relative.as_posix(),
                    "size": path.stat().st_size,
                    "sha256": _sha256_of(destination / stored),
                }
            )
        source_resolved = source_root.resolve()
        externals = list(extra_files) if extra_files is not None else default_external_files()
        for path in externals:
            if not path.is_file() or path.resolve().is_relative_to(source_resolved):
                continue
            stored_external = Path(EXTERNAL_DIR) / path.name
            _copy_with_hash(path, destination / stored_external)
            entries.append(
                {
                    "stored": stored_external.as_posix(),
                    "origin": "external",
                    "relative": path.name,
                    "size": path.stat().st_size,
                    "sha256": _sha256_of(destination / stored_external),
                }
            )
        manifest: dict[str, object] = {
            "version": 1,
            "created_at": time.time(),
            "files": entries,
        }
        (destination / MANIFEST_NAME).write_text(
            dumps_json(manifest, indent=2), encoding="utf-8"
        )
        return manifest
    finally:
        lock_handle.close()
        lock_path = destination / ".backup.lock"
        try:
            lock_path.unlink()
        except OSError:
            pass


def _copy_with_hash(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def _safe_manifest_path(base: Path, raw_path: object) -> Path:
    if not isinstance(raw_path, str) or not raw_path:
        raise ValueError("Invalid backup manifest path")
    if raw_path.startswith(("/", "\\")) or "\\" in raw_path:
        raise ValueError("Invalid backup manifest path")
    relative = Path(raw_path)
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        raise ValueError("Invalid backup manifest path")
    base_resolved = base.resolve()
    candidate = base / relative
    try:
        resolved = candidate.resolve()
        resolved.relative_to(base_resolved)
    except (OSError, ValueError) as exc:
        raise ValueError("Backup manifest path escapes its directory") from exc
    if candidate.is_symlink():
        raise ValueError("Backup manifest path cannot be a symlink")
    return resolved


def verify_backup(backup_dir: str | Path) -> dict[str, object]:
    """Recompute every manifest hash; raise ValueError on any mismatch."""
    root = Path(backup_dir)
    manifest_path = root / MANIFEST_NAME
    if not manifest_path.is_file():
        raise ValueError(f"Backup manifest not found at {manifest_path}")
    manifest = loads_json(manifest_path.read_bytes())
    if not isinstance(manifest, dict) or manifest.get("version") != 1:
        raise ValueError("Unsupported backup manifest")
    files = manifest.get("files")
    if not isinstance(files, list):
        raise ValueError("Invalid backup manifest entries")
    for entry in files:
        if not isinstance(entry, dict):
            raise ValueError("Invalid backup manifest entry")
        stored = entry.get("stored")
        expected = entry.get("sha256")
        if not isinstance(stored, str) or not isinstance(expected, str):
            raise ValueError("Invalid backup manifest entry")
        candidate = _safe_manifest_path(root, stored)
        if not candidate.is_file():
            raise ValueError(f"Backup file missing: {stored}")
        origin = entry.get("origin")
        if origin == "data":
            _safe_manifest_path(Path("."), entry.get("relative"))
        elif origin != "external":
            raise ValueError(f"Unknown backup origin {origin!r}")
        if _sha256_of(candidate) != expected:
            raise ValueError(f"Backup file checksum mismatch: {stored}")
    return cast(dict[str, object], manifest)


def restore_backup(
    backup_dir: str | Path,
    data_dir: str | Path,
    *,
    verify: bool = True,
) -> dict[str, object]:
    """Verify a backup and restore its data files into an empty directory."""
    source_root = Path(backup_dir)
    destination = Path(data_dir)
    if destination.exists() and any(destination.iterdir()):
        raise ValueError(f"Restore target {destination} is not empty")
    manifest = verify_backup(source_root) if verify else _read_manifest(source_root)
    files = manifest["files"]
    assert isinstance(files, list)
    destination.mkdir(parents=True, exist_ok=True)
    prepared: list[tuple[Path, Path, str, object]] = []
    for entry in files:
        assert isinstance(entry, dict)
        stored = entry.get("stored")
        if not isinstance(stored, str):
            raise ValueError("Invalid backup manifest entry")
        source = _safe_manifest_path(source_root, stored)
        origin: object = entry.get("origin")
        target: Path
        if origin == "data":
            relative = entry.get("relative")
            target = _safe_manifest_path(destination, relative)
        elif origin == "external":
            filename = Path(stored).name
            target = _safe_manifest_path(destination, f"{EXTERNAL_DIR}/{filename}")
        else:
            raise ValueError(f"Unknown backup origin {origin!r}")
        prepared.append((source, target, stored, entry.get("sha256")))
    for source, target, _stored, _expected in prepared:
        _copy_with_hash(source, target)
    if verify:
        for _source, target, stored, expected in prepared:
            if _sha256_of(target) != expected:
                raise ValueError(f"Restored file checksum mismatch: {stored}")
    return manifest


def _read_manifest(backup_dir: Path) -> dict[str, object]:
    manifest = loads_json((backup_dir / MANIFEST_NAME).read_bytes())
    if not isinstance(manifest, dict):
        raise ValueError("Invalid backup manifest")
    return cast(dict[str, object], manifest)
