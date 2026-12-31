import sys
from collections import Counter
from pathlib import Path

import pytest

from scripts import check_types


def test_policy_detects_dynamic_annotations_untyped_rebindings_and_ignores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    path = Path("example.py")
    path.write_text(
        "from typing import Any as Dynamic\n"
        "class Settings:\n"
        "    values: list[Dynamic]\n"
        "    labels: 'dict'\n"
        "def extend(items: list[int]) -> int:\n"
        "    value = 1\n"
        "    value = 'text'\n"
        "    number: int = 0\n"
        "    number += 1\n"
        "    return number  # type: ignore\n",
    )

    findings = check_types.policy_findings(check_types.Source.read(str(path)))

    assert {(finding.rule, finding.line) for finding in findings} == {
        ("policy/any", 3),
        ("policy/bare-generic", 4),
        ("policy/rebinding", 7),
        ("policy/type-ignore", 10),
    }


def test_baseline_blocks_new_findings_and_prunes_resolved_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    path = Path("example.py")
    path.write_text("first = 1\nsecond = 2\nthird = 3\n")
    source = check_types.Source.read(str(path))
    existing = check_types.Finding(str(path), 1, "ty/example", "Existing finding")
    resolved = check_types.Finding(str(path), 2, "ty/example", "Resolved finding")
    added = check_types.Finding(str(path), 3, "ty/example", "Unrecognized finding")
    findings = [existing, added]
    baseline = tmp_path / "baseline.json"
    check_types.write_baseline(baseline, Counter([existing.key(source), resolved.key(source)]))
    monkeypatch.setattr(check_types, "BASELINE", baseline)
    monkeypatch.setattr(check_types, "python_sources", lambda: {str(path): source})
    monkeypatch.setattr(check_types, "collect_type_findings", lambda _sources: findings)

    monkeypatch.setattr(sys, "argv", ["check_types"])
    assert check_types.main() == 1

    findings.remove(added)
    monkeypatch.setattr(sys, "argv", ["check_types", "--strict"])
    assert check_types.main() == 1

    monkeypatch.setattr(sys, "argv", ["check_types", "--prune-baseline"])
    assert check_types.main() == 0
    assert check_types.read_baseline(baseline) == Counter([existing.key(source)])


def test_policy_requires_explicit_instance_fields(tmp_path: Path) -> None:
    path = tmp_path / "fields.py"
    path.write_text(
        "class Settings:\n"
        "    visible: bool\n"
        "    def __init__(self) -> None:\n"
        "        self.visible = True\n"
        "        self.limit: int = 3\n"
        "        self.name = 'local'\n"
    )
    findings = check_types.policy_findings(check_types.Source.read(str(path)))

    assert findings == [
        check_types.Finding(str(path), 6, "policy/instance-field", "Declare an explicit type for field name"),
    ]
