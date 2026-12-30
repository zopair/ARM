"""Audit architecture findings against a tree's protected-path boundary.

The development planner receives architecture findings by module name. Some
findings sit in files a candidate is forbidden to edit (the evaluation harness,
the CLI, the gates). Turning those into normal work items wastes a cycle because
no candidate change can resolve them.

This helper reads the protection rules statically from the tree's own
``arm/self_development.py``. It never imports that module, so it cannot create a
new dependency cycle, and it stays local and offline.
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path

RULE_NAMES = (
    "PROTECTED_FILES",
    "PROTECTED_EVIDENCE",
    "PROTECTED_PREFIXES",
    "PROTECTED_TASK_DIR",
)
DEFAULT_TASK_DIR = "tasks/"


def _string_tuple(value):
    if isinstance(value, str):
        return (value,)
    if isinstance(value, (list, tuple, set, frozenset)):
        return tuple(sorted(str(item) for item in value if isinstance(item, str)))
    return ()


def _empty_rules(source=None) -> dict:
    return {
        "source": str(source) if source else None,
        "loaded": False,
        "protected_files": [],
        "protected_evidence": [],
        "protected_prefixes": [],
        "protected_task_dir": DEFAULT_TASK_DIR,
    }


def load_protection_rules(root) -> dict:
    """Read the protection constants from ``<root>/arm/self_development.py``.

    A missing or unreadable file falls back to empty rules so callers keep the
    previous planner behavior instead of crashing mid-cycle.
    """
    root = Path(root)
    source = root / "arm" / "self_development.py"
    rules = _empty_rules(source)
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return rules

    found = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id in RULE_NAMES:
                try:
                    found[target.id] = ast.literal_eval(node.value)
                except (ValueError, SyntaxError, TypeError):
                    continue
    if not found:
        return rules

    rules["loaded"] = True
    rules["protected_files"] = list(_string_tuple(found.get("PROTECTED_FILES")))
    rules["protected_evidence"] = list(_string_tuple(found.get("PROTECTED_EVIDENCE")))
    rules["protected_prefixes"] = list(_string_tuple(found.get("PROTECTED_PREFIXES")))
    task_dir = found.get("PROTECTED_TASK_DIR", DEFAULT_TASK_DIR)
    rules["protected_task_dir"] = task_dir if isinstance(task_dir, str) else DEFAULT_TASK_DIR
    return rules


def is_protected_path(relative, rules) -> bool:
    """Apply the same path rules a candidate integrity check uses."""
    if isinstance(relative, Path):
        path = relative.as_posix()
    else:
        path = str(relative).replace("\\", "/")
    if path.startswith("./"):
        path = path[2:]
    if path in rules.get("protected_files", []):
        return True
    if path in rules.get("protected_evidence", []):
        return True
    prefixes = tuple(rules.get("protected_prefixes") or ())
    if prefixes and path.startswith(prefixes):
        return True
    task_dir = rules.get("protected_task_dir") or ""
    return bool(task_dir and path.startswith(task_dir) and path.count("/") == 1)


def target_paths(module_name, architecture=None) -> list:
    """Map a module name to the source path(s) the architecture model knows."""
    paths = []
    if isinstance(architecture, dict):
        for item in architecture.get("modules", []):
            if isinstance(item, dict) and item.get("module") == module_name:
                path = item.get("path")
                if isinstance(path, str) and path:
                    paths.append(path)
    if not paths and isinstance(module_name, str) and module_name:
        parts = module_name.split(".")
        if parts[0] == "arm":
            paths.append("/".join(parts) + ".py")
            paths.append("/".join(parts) + "/__init__.py")
    seen, unique = set(), []
    for path in paths:
        if path not in seen:
            seen.add(path)
            unique.append(path)
    return unique


def is_protected_finding(finding, architecture, rules) -> tuple:
    """Return ``(is_protected, protected_paths)`` for one finding dict."""
    module_name = finding.get("module") if isinstance(finding, dict) else None
    paths = target_paths(module_name, architecture)
    protected = [path for path in paths if is_protected_path(path, rules)]
    return bool(protected), protected


def classify_findings(architecture, rules) -> list:
    """Classify each architecture finding as actionable or blocked."""
    rows = []
    for finding in (architecture or {}).get("findings", []):
        if not isinstance(finding, dict):
            continue
        code, module_name = finding.get("code"), finding.get("module")
        identity = (
            f"{code}:{module_name}"
            if isinstance(code, str) and isinstance(module_name, str)
            else None
        )
        paths = target_paths(module_name, architecture)
        protected, protected_paths = is_protected_finding(finding, architecture, rules)
        if protected:
            reason = (
                f"finding {identity or module_name} targets protected path(s) "
                + ", ".join(protected_paths)
                + "; a candidate may not modify them"
            )
            action = "blocked"
        else:
            reason = ""
            action = "actionable"
        rows.append({
            "id": identity,
            "code": code,
            "module": module_name,
            "severity": finding.get("severity"),
            "paths": paths,
            "protected_paths": protected_paths,
            "protected": protected,
            "action": action,
            "reason": reason,
        })
    return rows


def audit_tree(root) -> dict:
    """Inspect a tree and report which findings are blocked by protection rules."""
    from arm.architecture import inspect_architecture

    root = Path(root).resolve()
    architecture = inspect_architecture(root)
    rules = load_protection_rules(root)
    findings = classify_findings(architecture, rules)
    return {
        "root": str(root),
        "rules_loaded": rules["loaded"],
        "rules_source": rules["source"],
        "protected_files": rules["protected_files"],
        "protected_prefixes": rules["protected_prefixes"],
        "protected_task_dir": rules["protected_task_dir"],
        "findings": findings,
        "actionable": [row["id"] for row in findings if row["action"] == "actionable"],
        "blocked": [row["id"] for row in findings if row["action"] == "blocked"],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Classify architecture findings as actionable or blocked by protected paths."
    )
    parser.add_argument("root", nargs="?", default=".", help="repository root to inspect")
    args = parser.parse_args(argv)
    result = audit_tree(args.root)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 1 if result["blocked"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
