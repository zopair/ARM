"""The verdict, written where a reader of the run cannot miss it.

A green workflow says the tests passed. It says nothing about whether the candidate
was accepted, and a rejected candidate in a green run reads like success unless the
run says otherwise. This writes the three things apart: the structural tests (which
are the other jobs), whether the agent produced a candidate at all, and what the
evaluator decided, with the reasons.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def render(report: dict | None, run_id: str = "") -> str:
    lines = ["## Self-development cycle", ""]
    if run_id:
        lines += [f"Run: {run_id}", ""]
    lines += ["| Layer | Result |", "| --- | --- |",
              "| Structural tests | see the test jobs of this run |"]
    if not report:
        lines += ["| Agent run | no report produced: the model run did not complete |",
                  "| Candidate | NOT EVALUATED |"]
        return "\n".join(lines) + "\n"
    proposal = report.get("proposal") or {}
    produced = bool(proposal.get("changed_files"))
    accepted = bool(report.get("accepted"))
    reasons = ", ".join(report.get("decision_reasons") or []) or "none recorded"
    lines += [f"| Agent run | {'produced a candidate' if produced else 'produced no change'} |",
              f"| Candidate verdict | {'ACCEPTED' if accepted else 'REJECTED'} |",
              f"| Reasons | {reasons} |"]
    reference = report.get("reference") or {}
    if reference.get("sha"):
        lines += [f"| Evidence SHA | {reference['sha']} |"]
    if not accepted:
        lines += ["", "A rejected candidate is not a successful cycle, whatever colour "
                      "this run is."]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    path = Path(argv[0]) if argv else None
    report = None
    if path and path.is_file():
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            report = None
    sys.stdout.write(render(report, argv[1] if len(argv) > 1 else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
