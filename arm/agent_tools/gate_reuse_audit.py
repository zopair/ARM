"""Audit whether library tools carry reusable gate evidence.

Promoted tools record the outcome of the promotion gates together with a digest
of the exact source that passed them. Library reuse may skip the lint and
security subprocesses only while that evidence exists and still matches the
tool file. This local, offline helper reports which manifest entries can reuse
their evidence and which need a live gate run or a fresh promotion.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from arm.library import code_fingerprint

VALID_STATUSES = {"passed", "failed", "not installed"}
REQUIRED_GATES = ("ruff", "bandit")


def audit_entry(entry: dict, tools_dir) -> dict:
    """Classify one manifest entry as reusable or needing a live recheck."""
    name = entry.get("name")
    result = {"name": name, "status": "needs_recheck", "reusable": False, "reasons": []}
    if not isinstance(name, str) or not name:
        result["reasons"].append("missing_tool_name")
        return result
    tool_path = Path(tools_dir) / f"{name}.py"
    if not tool_path.is_file():
        result["reasons"].append("missing_tool_file")
        return result
    try:
        text = tool_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        result["reasons"].append("unreadable_tool_file")
        return result
    digest = entry.get("code_sha256")
    if not isinstance(digest, str) or not digest:
        result["reasons"].append("missing_fingerprint")
    elif digest != code_fingerprint(text):
        result["reasons"].append("stale_fingerprint")
    gate_status = entry.get("gate_status")
    if not isinstance(gate_status, dict):
        result["reasons"].append("missing_gate_status")
    else:
        for gate in REQUIRED_GATES:
            if gate_status.get(gate) not in VALID_STATUSES:
                result["reasons"].append(f"invalid_{gate}_status")
    if not result["reasons"]:
        result["status"] = "reusable"
        result["reusable"] = True
    return result


def audit_manifest(manifest_path) -> dict:
    """Audit every tool entry of a library manifest without running any gate."""
    path = Path(manifest_path)
    tools_dir = path.parent / "tools"
    report = {"manifest": str(path), "entries": [], "reusable": 0,
              "needs_recheck": 0, "ok": False}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        report["error"] = str(exc)
        return report
    if not isinstance(data, dict) or not isinstance(data.get("tools", []), list):
        report["error"] = "manifest must be a JSON object with a tools list"
        return report
    entries = [item for item in data.get("tools", []) if isinstance(item, dict)]
    report["entries"] = [audit_entry(item, tools_dir) for item in entries]
    report["reusable"] = sum(1 for item in report["entries"] if item["reusable"])
    report["needs_recheck"] = len(report["entries"]) - report["reusable"]
    report["ok"] = report["needs_recheck"] == 0
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Audit library manifest gate evidence for safe reuse."
    )
    parser.add_argument("manifest", help="path to library/manifest.json")
    args = parser.parse_args(argv)
    report = audit_manifest(args.manifest)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
