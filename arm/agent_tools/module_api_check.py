"""Check that splitting a Python module did not drop its public API.

When a large module is split into smaller cohesive modules, the original module
is usually kept as a facade that re-exports the names callers already import.
This helper compares the public top-level definitions of a baseline source file
with the names still bound in a candidate file, using only the standard library
and static AST inspection. It never imports or executes either file.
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


def public_definitions(source: str) -> list[str]:
    """Public names defined at module top level (classes, functions, constants)."""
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
    return sorted(name for name in names if not name.startswith("_"))


def bound_names(source: str) -> list[str]:
    """Public names bound at module top level, including facade re-exports."""
    tree = ast.parse(source)
    names = set(public_definitions(source))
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
    return sorted(name for name in names if not name.startswith("_"))


def compare_sources(baseline_source: str, candidate_source: str) -> dict:
    """Report which public baseline definitions are no longer bound in the candidate."""
    definitions = public_definitions(baseline_source)
    available = set(bound_names(candidate_source))
    missing = sorted(name for name in definitions if name not in available)
    preserved = sorted(name for name in definitions if name in available)
    return {
        "baseline_definitions": definitions,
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
        description="Verify that a split module still binds every public baseline symbol."
    )
    parser.add_argument("baseline", help="original module source file")
    parser.add_argument("candidate", help="candidate module source file")
    args = parser.parse_args(argv)
    result = compare_files(args.baseline, args.candidate)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
