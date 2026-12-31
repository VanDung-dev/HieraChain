"""Offline backup/restore drill: manifest covers data files and external secrets."""

import shutil
from pathlib import Path

import pytest

from hierachain.adapters.database.sqlite_adapter import SQLiteAdapter
from hierachain.cli.backup import create_backup, restore_backup, verify_backup
from hierachain.config.settings import settings
from hierachain.hierarchical.hierarchy_manager.base import HierarchyManager


def test_backup_restore_roundtrip_recovers_entity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HRC_STORAGE_BACKEND", "sqlite")
    monkeypatch.setattr(settings, "DATABASE_URL", f"sqlite:///{tmp_path / 'data' / 'hierarchy.db'}")
    monkeypatch.setattr(settings, "CROSS_LEVEL_SYNC_ENABLED", False)
    (tmp_path / ".env").write_text("HRC_PRIVATE_COLLECTION_KEY=deadbeef\n")

    manager = HierarchyManager()
    try:
        assert manager.create_sub_chain("orders", "generic")
        chain = manager.get_sub_chain("orders")
        assert chain is not None
        assert chain.register_entity("asset-1", {"name": "Thiết bị"})
        assert chain.flush_pending_and_finalize(timeout=10.0) is not None
    finally:
        manager.close()

    backup_dir = tmp_path / "backup-out"
    manifest = create_backup(tmp_path / "data", backup_dir, extra_files=[tmp_path / ".env"])
    manifest_files = manifest["files"]
    assert isinstance(manifest_files, list)
    origins = {
        str(entry.get("origin")) for entry in manifest_files if isinstance(entry, dict)
    }
    assert origins == {"data", "external"}
    verify_backup(backup_dir)

    tampered = backup_dir / "files" / "hierarchy.db"
    original = tampered.read_bytes()
    tampered.write_bytes(original[:-1] + bytes([original[-1] ^ 0xFF]))
    with pytest.raises(ValueError, match="checksum mismatch"):
        verify_backup(backup_dir)
    tampered.write_bytes(original)

    shutil.rmtree(tmp_path / "data")
    restore_backup(backup_dir, tmp_path / "data")
    assert (tmp_path / "data" / "external" / ".env").is_file()

    restored_db = tmp_path / "data" / "hierarchy.db"
    monkeypatch.setattr(
        HierarchyManager, "_create_storage",
        staticmethod(lambda: SQLiteAdapter(str(restored_db))),
    )
    restored = HierarchyManager()
    try:
        restored_chain = restored.get_sub_chain("orders")
        assert restored_chain is not None
        info = restored_chain.get_entity_info("asset-1")
        assert info is not None and info["name"] == "Thiết bị"
    finally:
        restored.close()
