"""
SARIF Analysis Script

This script parses a SARIF (Static Analysis Results Interchange Format) file 
and prints out the analysis results in a readable format.

Usage:
    python scripts/sarif_analysis.py [sarif_file]
    
If no file is specified, defaults to 'python.sarif'.
"""

import json
import os
import sys
from collections.abc import Iterator, Mapping, Sequence
from typing import cast


def _json_object(value: object) -> Mapping[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def _json_objects(value: object) -> list[Mapping[str, object]]:
    if not isinstance(value, list):
        return []
    return [cast(dict[str, object], item) for item in value if isinstance(item, dict)]


def _load_sarif_file(sarif_file: str) -> Mapping[str, object] | None:
    if not os.path.exists(sarif_file):
        print(f"Info: SARIF file '{sarif_file}' not found.")
        print("\nTo generate a SARIF file, run a static analysis tool with SARIF output.")
        print("Example with pylint:")
        print("  pylint hierachain --output-format=sarif > python.sarif")
        print("\nNo analysis performed.")
        return None

    try:
        with open(sarif_file, 'r', encoding='utf-8') as f:
            data: object = json.load(f)
    except json.JSONDecodeError as e:
        print(f"Error: Invalid JSON in SARIF file: {e}")
        sys.exit(1)
    if not isinstance(data, dict):
        print("Error: SARIF document must be a JSON object.")
        sys.exit(1)
    return _json_object(data)


def _iter_runs(sarif: Mapping[str, object]) -> Iterator[tuple[str, list[Mapping[str, object]]]]:
    for run in _json_objects(sarif.get('runs')):
        driver = _json_object(_json_object(run.get('tool')).get('driver'))
        name = driver.get('name')
        tool_name = name if isinstance(name, str) else 'Unknown'
        results = _json_objects(run.get('results'))
        yield tool_name, results


def _format_location(result: Mapping[str, object]) -> tuple[str, str]:
    locations = _json_objects(result.get('locations'))
    if not locations:
        return "", ""
    loc = _json_object(locations[0].get('physicalLocation'))
    uri = _json_object(loc.get('artifactLocation')).get('uri', 'unknown')
    line = _json_object(loc.get('region')).get('startLine', '?')
    return str(uri), str(line)


def _print_run_results(tool_name: str, results: Sequence[Mapping[str, object]]) -> int:
    total: int = 0
    if results:
        print(f"\n=== {tool_name} ({len(results)} findings) ===\n")

    for r in results:
        uri, line = _format_location(r)
        if not uri:
            continue

        rule_id = r.get('ruleId', 'unknown')
        message = _json_object(r.get('message')).get('text', 'No message')
        raw_level = r.get('level')
        level = raw_level if isinstance(raw_level, str) else 'note'

        print(f"[{level.upper()}] {rule_id}")
        print(f"  File: {uri}:{line}")
        print(f"  Message: {message}")
        print()
        total += 1

    return total


def _print_summary(total_results: int) -> None:
    if total_results == 0:
        print("No findings in SARIF file.")
    else:
        print(f"\nTotal findings: {total_results}")


def analyze_sarif(sarif_file: str) -> None:
    """Parse and display SARIF analysis results."""
    sarif = _load_sarif_file(sarif_file)
    if sarif is None:
        return

    total_results: int = 0
    for tool_name, results in _iter_runs(sarif):
        total_results += _print_run_results(tool_name, results)

    _print_summary(total_results)


if __name__ == "__main__":
    sarif_file = sys.argv[1] if len(sys.argv) > 1 else 'python.sarif'
    analyze_sarif(sarif_file)
