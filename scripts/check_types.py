from __future__ import annotations

import argparse
import ast
import io
import json
import re
import subprocess
import sys
import tokenize
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

BASELINE = Path(".github/type-check-baseline.json")
TY_DIAGNOSTIC = re.compile(r"^(.+):(\d+):\d+: (?:error|warning)\[([^]]+)] (.+)$")
RUFF_DIAGNOSTIC = re.compile(r"^(.+):(\d+):\d+: (ANN\d+) (?:\[\*] )?(.+)$")
IGNORE_DIRECTIVE = re.compile(r"#\s*(?:type|ty):\s*ignore\b")
BARE_TYPES = {
    "list", "dict", "tuple", "set", "frozenset", "type",
    "List", "Dict", "Tuple", "Set", "FrozenSet", "Type",
    "Mapping", "MutableMapping", "Sequence", "MutableSequence", "Iterable",
    "Iterator", "Generator", "AsyncGenerator", "Awaitable", "Coroutine", "Callable",
}


@dataclass(frozen=True, slots=True)
class Finding:
    path: str
    line: int
    rule: str
    message: str

    def key(self, source: Source) -> str:
        context = source.lines[self.line - 1].strip() if self.line <= len(source.lines) else ""
        scope = source.scope_at(self.line)
        fingerprint = sha256(f"{scope}\n{context}\n{self.message}".encode()).hexdigest()[:24]
        return f"{self.path}\t{self.rule}\t{fingerprint}"


@dataclass(frozen=True, slots=True)
class Source:
    path: str
    text: str
    lines: list[str]
    tree: ast.Module
    scopes: list[tuple[int, int, str]]

    @classmethod
    def read(cls, path: str) -> Source:
        with tokenize.open(path) as stream:
            text = stream.read()
        tree = ast.parse(text, filename=path)
        scopes = [
            (node.lineno, node.end_lineno or node.lineno, node.name)
            for node in ast.walk(tree)
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        ]
        return cls(path, text, text.splitlines(), scopes=sorted(scopes), tree=tree)

    def scope_at(self, line: int) -> str:
        return ".".join(name for start, end, name in self.scopes if start <= line <= end)


GATE_EXCLUDED_PREFIXES = ("docker/stress/", "scripts/security/")


def python_sources() -> dict[str, Source]:
    listing = subprocess.check_output(
        ["git", "-c", "core.fsmonitor=false", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", "*.py"],
    )
    return {
        path: Source.read(path)
        for path in sorted(set(listing.decode().split("\0")))
        if path
        and Path(path).is_file()
        and not path.startswith(GATE_EXCLUDED_PREFIXES)
    }


def tool_findings(
    command: list[str], pattern: re.Pattern[str], tool: str, sources: dict[str, Source],
) -> list[Finding]:
    result = subprocess.run(command, text=True, capture_output=True, check=False)
    if result.returncode not in (0, 1) or result.stderr:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or f"{tool} could not run")
    findings = []
    for output in result.stdout.splitlines():
        match = pattern.fullmatch(output)
        if match is None:
            if output.strip() and not re.fullmatch(r"(All checks passed!|Found \d+ .+|No fixes available.*)", output):
                raise RuntimeError(f"Unexpected {tool} output: {output}")
            continue
        path, line, rule, message = match.groups()
        relative = Path(path).absolute().relative_to(Path.cwd()).as_posix()
        if relative not in sources:
            raise RuntimeError(f"Unexpected file in {tool} diagnostics: {relative}")
        findings.append(Finding(relative, int(line), f"{tool}/{rule}", message))
    if result.returncode == 1 and not findings:
        raise RuntimeError(f"{tool} exited with an error and returned no recognized diagnostics")
    return findings


def type_names(tree: ast.Module) -> tuple[set[str], set[str]]:
    modules = {"typing", "typing_extensions"}
    aliases = {"Any"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(
                alias.asname or alias.name for alias in node.names if alias.name in {"typing", "typing_extensions"}
            )
        if isinstance(node, ast.ImportFrom) and node.module in {"typing", "typing_extensions"}:
            aliases.update(alias.asname or alias.name for alias in node.names if alias.name == "Any")
    return modules, aliases


def annotation_roots(tree: ast.Module) -> list[ast.expr]:
    roots: list[ast.expr] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.arg, ast.AnnAssign)) and node.annotation is not None:
            roots.append(node.annotation)
            if (
                isinstance(node, ast.AnnAssign)
                and node.value is not None
                and ast.unparse(node.annotation).endswith("TypeAlias")
            ):
                roots.append(node.value)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.returns is not None:
            roots.append(node.returns)
    return roots


def untyped_rebindings(source: Source) -> list[Finding]:
    findings = []
    scope_types = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    for scope in ast.walk(source.tree):
        if not isinstance(scope, scope_types):
            continue
        declarations = {
            arg.arg for arg in ast.walk(scope.args) if isinstance(arg, ast.arg)
        } if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)) else set()
        bindings: dict[str, list[int]] = {}
        remaining: list[ast.AST] = list(scope.body)
        while remaining:
            node = remaining.pop()
            if isinstance(node, scope_types) or isinstance(node, ast.Lambda):
                continue
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                declarations.add(node.target.id)
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id != "_":
                        bindings.setdefault(target.id, []).append(target.lineno)
            if isinstance(node, (ast.AugAssign, ast.NamedExpr)) and isinstance(node.target, ast.Name):
                target = node.target
                bindings.setdefault(target.id, []).append(target.lineno)
            remaining.extend(ast.iter_child_nodes(node))
        for name, occurrences in bindings.items():
            if name not in declarations:
                findings.extend(
                    Finding(source.path, row, "policy/rebinding", f"Declare the type of reassigned name {name}")
                    for row in sorted(occurrences)[1:]
                )
    return findings


def untyped_instance_fields(source: Source) -> list[Finding]:
    findings = []
    for owner in ast.walk(source.tree):
        if not isinstance(owner, ast.ClassDef):
            continue
        declared = {
            node.target.id for node in owner.body
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
        }
        constructor = next(
            (node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name == "__init__"), None,
        )
        if constructor is None:
            continue
        args = constructor.args.posonlyargs + constructor.args.args
        if not args:
            continue
        instance = args[0].arg
        writes: dict[str, int] = {}
        remaining: list[ast.AST] = list(constructor.body)
        while remaining:
            node = remaining.pop()
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == instance:
                if isinstance(node.ctx, ast.Store):
                    writes.setdefault(node.attr, node.lineno)
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Attribute):
                receiver = node.target.value
                if isinstance(receiver, ast.Name) and receiver.id == instance:
                    declared.add(node.target.attr)
            remaining.extend(ast.iter_child_nodes(node))
        findings.extend(
            Finding(source.path, line, "policy/instance-field", f"Declare an explicit type for field {name}")
            for name, line in writes.items() if name not in declared
        )
    return findings


def policy_findings(source: Source) -> list[Finding]:
    modules, aliases = type_names(source.tree)
    findings = []
    for node in ast.walk(source.tree):
        is_any = isinstance(node, ast.Name) and node.id in aliases
        is_qualified_any = (
            isinstance(node, ast.Attribute) and node.attr == "Any"
            and isinstance(node.value, ast.Name) and node.value.id in modules
        )
        if is_any or is_qualified_any:
            findings.append(Finding(source.path, node.lineno, "policy/any", "Explicit dynamic type"))

    for root in annotation_roots(source.tree):
        expression: ast.expr = root
        if isinstance(root, ast.Constant) and isinstance(root.value, str):
            try:
                expression = ast.parse(root.value, mode="eval").body
            except SyntaxError:
                continue
            for node in ast.walk(expression):
                if (isinstance(node, ast.Name) and node.id in aliases) or (
                    isinstance(node, ast.Attribute) and node.attr == "Any"
                    and isinstance(node.value, ast.Name) and node.value.id in modules
                ):
                    findings.append(Finding(source.path, root.lineno, "policy/any", "Explicit dynamic type"))
        parametrized = {
            id(node.value) for node in ast.walk(expression) if isinstance(node, ast.Subscript)
        }
        attributes = {id(node.value) for node in ast.walk(expression) if isinstance(node, ast.Attribute)}
        qualified = parametrized | attributes
        for node in ast.walk(expression):
            name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""
            if name in BARE_TYPES and id(node) not in qualified:
                findings.append(Finding(
                    source.path, root.lineno, "policy/bare-generic", f"Specify type arguments for {name}",
                ))

    for token in tokenize.generate_tokens(io.StringIO(source.text).readline):
        if token.type == tokenize.COMMENT and IGNORE_DIRECTIVE.match(token.string):
            findings.append(Finding(source.path, token.start[0], "policy/type-ignore", "Type check suppression"))
    return findings + untyped_rebindings(source) + untyped_instance_fields(source)


def read_baseline(path: Path) -> Counter[str]:
    values: object = json.loads(path.read_text())
    if not isinstance(values, dict) or any(
        not isinstance(key, str) or type(count) is not int or count < 1 for key, count in values.items()
    ):
        raise ValueError(f"Invalid type baseline in {path}")
    return Counter(values)


def write_baseline(path: Path, counts: Counter[str]) -> None:
    path.write_text(json.dumps(dict(counts), indent=2, sort_keys=True) + "\n")


def collect_type_findings(sources: dict[str, Source]) -> list[Finding]:
    paths = list(sources)
    return (
        tool_findings(
            [sys.executable, "-m", "ty", "check", "--python", sys.executable, "--python-platform", "linux",
             "--error", "dynamic-function-decorator-return", "--error", "unsupported-dynamic-base",
             "--output-format", "concise", "--", *paths],
            TY_DIAGNOSTIC, "ty", sources,
        )
        + tool_findings(
            [sys.executable, "-m", "ruff", "check", "--select", "ANN", "--ignore", "ANN401", "--ignore-noqa",
             "--output-format", "concise", "--", *paths],
            RUFF_DIAGNOSTIC, "ruff", sources,
        )
        + [finding for source in sources.values() for finding in policy_findings(source)]
    )


DYNAMIC_PATTERN_BASELINE = {"cast": 147, "getattr": 185, "object_new": 0}
CAST_WHITELIST_FILES = {"hierachain/config/serialization.py"}


def dynamic_pattern_counts(sources: dict[str, Source]) -> Counter[str]:
    """Count dynamic-typing patterns in product code, excluding boundary files."""
    counts: Counter[str] = Counter()
    for path, source in sources.items():
        if not path.startswith("hierachain/"):
            continue
        lazy_module = any(
            isinstance(node, ast.FunctionDef) and node.name == "__getattr__"
            for node in source.tree.body
        )
        for node in ast.walk(source.tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id == "cast" and path not in CAST_WHITELIST_FILES:
                    counts["cast"] += 1
                elif node.func.id == "getattr" and not lazy_module:
                    counts["getattr"] += 1
            elif (
                isinstance(node, ast.Attribute)
                and node.attr == "__new__"
                and isinstance(node.value, ast.Name)
                and node.value.id == "object"
            ):
                counts["object_new"] += 1
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description="Check typing rules across tracked and new Python source files.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--strict", action="store_true", help="Report every finding, including the legacy baseline.")
    mode.add_argument("--prune-baseline", action="store_true", help="Remove resolved findings from the baseline.")
    parser.add_argument(
        "--strict-dynamic", action="store_true",
        help="Fail when dynamic pattern counts exceed the recorded trend baseline.",
    )
    args = parser.parse_args()

    sources = python_sources()
    findings = sorted(collect_type_findings(sources), key=lambda item: (item.path, item.line, item.rule))
    baseline = Counter[str]() if args.strict else read_baseline(BASELINE)
    remaining = baseline.copy()
    errors: int = 0
    for finding in findings:
        key = finding.key(sources[finding.path])
        if remaining[key]:
            remaining[key] -= 1
            continue
        print(f"{finding.path}:{finding.line}: {finding.rule}: {finding.message}")
        errors += 1

    matched = baseline - remaining
    if args.prune_baseline and not errors:
        write_baseline(BASELINE, matched)
    dynamic = dynamic_pattern_counts(sources)
    dynamic_errors: int = 0
    for pattern in ("cast", "getattr", "object_new"):
        count = dynamic[pattern]
        base = DYNAMIC_PATTERN_BASELINE[pattern]
        print(f"dynamic/{pattern}: {count} (baseline {base}, delta {count - base:+d})")
        if args.strict_dynamic and count > base:
            dynamic_errors += 1
    print(
        f"{len(sources)} Python files checked. "
        f"{errors} findings outside the baseline, {matched.total()} legacy findings."
    )
    return int(bool(errors or dynamic_errors))


if __name__ == "__main__":
    sys.exit(main())
