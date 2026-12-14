"""A module-level name must be defined once, apart from typing overloads."""

import ast
from pathlib import Path

from hierachain.hierarchical.channel import channel as channel_module

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
PACKAGE_ROOT = REPOSITORY_ROOT / "hierachain"


def _is_overload(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for decorator in node.decorator_list:
        target: ast.expr = decorator
        while isinstance(target, ast.Attribute):
            target = target.value
        if isinstance(target, ast.Name) and target.id == "overload":
            return True
        if isinstance(decorator, ast.Attribute) and decorator.attr == "overload":
            return True
    return False


def test_channel_module_defines_registry_operation_once() -> None:
    tree = ast.parse(Path(channel_module.__file__).read_text(encoding="utf-8"))
    names = [
        node.name for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and not _is_overload(node)
    ]

    assert names.count("_registry_operation") == 1


def test_product_package_has_no_duplicate_module_level_definitions() -> None:
    duplicates: list[str] = []
    for path in sorted(PACKAGE_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        seen: set[str] = set()
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_overload(node):
                continue
            if node.name in seen:
                duplicates.append(f"{path.relative_to(REPOSITORY_ROOT)}: {node.name}")
            seen.add(node.name)

    assert duplicates == []
