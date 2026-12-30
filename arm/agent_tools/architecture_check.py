"""Compare named static architecture findings against a baseline tree.

The benchmark reports findings as ``code:module`` identities. While changing
the source it is useful to check a tree directly for the same identities:
which findings disappeared, which appeared, and how the weighted penalty moved.
This helper is local and offline; it reads Python source through the existing
architecture inspector and never touches the network.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from arm.architecture import inspect_architecture

PENALTY_WEIGHTS = {"high": 3, "medium": 1, "low": 0}


def finding_id(item: dict) -> str | None:
    """Stable identity for one named finding, matching the benchmark's form."""
    code, module = item.get("code"), item.get("module")
    if not isinstance(code, str) or not isinstance(module, str):
        return None
    return f"{code}:{module}"


def finding_ids(report: dict) -> list[str]:
    """Sorted, de-duplicated identities of the named findings in a report."""
    return sorted({
        identity
        for identity in (finding_id(item) for item in report.get("findings", []))
        if identity is not None
    })


def architecture_penalty(report: dict) -> int:
    """The same weighted penalty the benchmark assigns to a report."""
    return sum(
        PENALTY_WEIGHTS.get(item.get("severity"), 1)
        for item in report.get("findings", [])
    )


def diff_reports(baseline: dict, candidate: dict) -> dict:
    """Named findings resolved/introduced and whether the candidate is no worse."""
    before, after = set(finding_ids(baseline)), set(finding_ids(candidate))
    resolved, introduced = sorted(before - after), sorted(after - before)
    before_penalty = architecture_penalty(baseline)
    after_penalty = architecture_penalty(candidate)
    return {
        "resolved": resolved,
        "introduced": introduced,
        "baseline_penalty": before_penalty,
        "candidate_penalty": after_penalty,
        "no_worse": not introduced and after_penalty <= before_penalty,
        "resolved_cycle": any(item.startswith("dependency_cycle:") for item in resolved),
    }


def check_tree(candidate_root, baseline_root=None) -> dict:
    """Inspect a candidate tree, optionally comparing it with a baseline tree."""
    candidate_path = Path(candidate_root)
    candidate = inspect_architecture(candidate_path)
    result = {
        "candidate": str(candidate_path.resolve()),
        "findings": finding_ids(candidate),
        "penalty": architecture_penalty(candidate),
    }
    if baseline_root is not None:
        baseline_path = Path(baseline_root)
        baseline = inspect_architecture(baseline_path)
        result["baseline"] = str(baseline_path.resolve())
        result["baseline_findings"] = finding_ids(baseline)
        result["baseline_penalty"] = architecture_penalty(baseline)
        result["comparison"] = diff_reports(baseline, candidate)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Check a tree's named architecture findings against a baseline."
    )
    parser.add_argument("candidate", help="candidate repository root")
    parser.add_argument("--baseline", help="baseline repository root to compare with")
    args = parser.parse_args(argv)
    result = check_tree(args.candidate, args.baseline)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    comparison = result.get("comparison")
    if comparison is not None and not comparison["no_worse"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
