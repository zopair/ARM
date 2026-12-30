"""Check that a refactored module facade preserves every module-owned name.

When a large or highly connected module is split into smaller modules and the
original import path is kept as a facade, callers must still find the same
names there. The existing public API check skips names starting with an
underscore, but internal helpers and constants are often imported directly by
tests or sibling modules. This helper compares all module-owned top-level names
(classes, functions, assignments and annotated assignments, including
single-underscore helpers, excluding dunder names) against the names bound by
the candidate facade, including re-exports. It uses static AST inspection only
and never imports or executes either file.
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path


def _assignment_names(target) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        names = []
        for element in target.elts:
            names.extend(_assignment_names(element))
        return names
    return []


def _owned(name: str) -> bool:
    return not (name.startswith("__") and name.endswith("__"))


def module_owned_names(source: str) -> list[str]:
    """Names defined at module top level, including single-underscore helpers."""
    tree = ast.parse(source)
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                names.update(_assignment_names(target))
        elif isinstance(node, ast.AnnAssign):
            names.update(_assignment_names(node.target))
    return sorted(name for name in names if _owned(name))


def bound_names(source: str) -> list[str]:
    """Names bound at module top level, including imports used as re-exports."""
    tree = ast.parse(source)
    names = set(module_owned_names(source))
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module == "__future__":
                continue
            for alias in node.names:
                if alias.name != "*":
                    names.add(alias.asname or alias.name)
    return sorted(name for name in names if _owned(name))


def compare_sources(baseline_source: str, candidate_source: str) -> dict:
    """Report module-owned names from the baseline missing from the facade."""
    names = module_owned_names(baseline_source)
    available = set(bound_names(candidate_source))
    missing = sorted(name for name in names if name not in available)
    preserved = sorted(name for name in names if name in available)
    return {
        "baseline_names": names,
        "missing": missing,
        "preserved": preserved,
        "ok": not missing,
    }


def compare_files(baseline_path, candidate_path) -> dict:
    """Compare two source files on disk without importing either module."""
    before = Path(baseline_path)
    after = Path(candidate_path)
    result = compare_sources(
        before.read_text(encoding="utf-8"),
        after.read_text(encoding="utf-8"),
    )
    result["baseline"] = str(before)
    result["candidate"] = str(after)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify a split module facade preserves all module-owned names."
    )
    parser.add_argument("baseline", help="original module source file")
    parser.add_argument("candidate", help="candidate facade source file")
    args = parser.parse_args(argv)
    result = compare_files(args.baseline, args.candidate)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
