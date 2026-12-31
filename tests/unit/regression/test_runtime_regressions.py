"""P2 regressions for journal and network paths."""

from pathlib import Path

import pytest

from hierachain.journal.journal import TransactionJournal


def test_journal_rejects_ancestor_and_dangling_symlinks(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "data" / "alias").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="Security"):
        TransactionJournal("data/alias/journal")
    assert not (outside / "journal").exists()
    (tmp_path / "data" / "journal").mkdir()
    (tmp_path / "data" / "journal" / "current.arrow").symlink_to(outside / "missing")
    with pytest.raises(ValueError, match="Security"):
        TransactionJournal()




