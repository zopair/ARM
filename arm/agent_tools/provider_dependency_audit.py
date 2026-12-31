"""Audit direct internal import coupling of modules against a fan-out budget.

The static architecture model reports a ``high_fan_out`` finding once a module
imports four or more internal modules. When splitting a high-fan-out module it
helps to see the exact collaborators of each affected module and to enforce a
stricter budget on the extracted pieces too. This helper is local, offline and
read-only; it reads source through :func:`arm.architecture.inspect_architecture`.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from arm.architecture import inspect_architecture

FAN_OUT_THRESHOLD = 4


def module_coupling(report: dict, module: str, max_imports: int = 3) -> dict:
    """The direct internal imports of one module and whether they fit the budget."""
    for item in report.get("modules", []):
        if item.get("module") != module:
            continue
        imports = sorted(item.get("internal_imports") or [])
        count = len(imports)
        return {
            "module": module,
            "internal_imports": imports,
            "count": count,
            "within_budget": count <= max_imports,
        }
    return {
        "module": module,
        "internal_imports": [],
        "count": 0,
        "within_budget": False,
        "missing": True,
    }


def _finding_ids(report: dict) -> list[str]:
    found = set()
    for item in report.get("findings", []):
        code, module = item.get("code"), item.get("module")
        if isinstance(code, str) and isinstance(module, str):
            found.add(f"{code}:{module}")
    return sorted(found)


def audit_tree(root, modules=None, max_imports: int = 3, baseline_root=None) -> dict:
    """Audit selected modules (or every module) and optionally compare to a baseline."""
    report = inspect_architecture(root)
    if modules:
        selected = sorted(dict.fromkeys(modules))
    else:
        selected = sorted(item["module"] for item in report.get("modules", []))
    rows = [module_coupling(report, name, max_imports) for name in selected]
    violations = [
        row["module"] for row in rows
        if row.get("missing") or not row["within_budget"]
    ]
    result = {
        "root": str(Path(root).resolve()),
        "max_imports": max_imports,
        "fan_out_threshold": FAN_OUT_THRESHOLD,
        "modules": rows,
        "violations": violations,
        "passed": not violations,
    }
    if baseline_root is not None:
        baseline_report = inspect_architecture(baseline_root)
        baseline_ids = set(_finding_ids(baseline_report))
        candidate_ids = set(_finding_ids(report))
        result["baseline_findings"] = sorted(baseline_ids)
        result["candidate_findings"] = sorted(candidate_ids)
        result["resolved_findings"] = sorted(baseline_ids - candidate_ids)
        result["introduced_findings"] = sorted(candidate_ids - baseline_ids)
        result["no_worse"] = not result["introduced_findings"]
        result["baseline_modules"] = [
            module_coupling(baseline_report, name, max_imports)
            for name in selected
        ]
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Audit direct internal import coupling of ARM modules."
    )
    parser.add_argument("candidate", help="repository root to audit")
    parser.add_argument("--baseline", help="baseline repository root to compare with")
    parser.add_argument("--module", action="append", dest="modules",
                        help="module name to audit (repeatable; default: every module)")
    parser.add_argument("--max-imports", type=int, default=3,
                        help="maximum direct internal imports allowed per module (default: 3)")
    args = parser.parse_args(argv)
    result = audit_tree(args.candidate, args.modules, args.max_imports, args.baseline)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if not result["passed"]:
        return 1
    if result.get("no_worse") is False:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
