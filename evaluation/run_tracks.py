"""Run the two measurement tracks and report what they return, with variance.

This runner is part of the measurement, not of the candidate: it lives under the
protected ``evaluation/`` path so a candidate cannot change how it scores itself.
It runs each track twice on the same inputs and reports the difference between the
two runs, so a number that moves on its own is visible instead of being read as
progress.

Usage:
    python evaluation/run_tracks.py --baseline /tmp/base --candidate /tmp/cand \
        --plan fixtures/tracks/plans/plan-good.json \
        --library fixtures/tracks/library --out reports/tracks-run.json
"""
from __future__ import annotations

import argparse
import json
import shutil
import tempfile
from pathlib import Path

from arm.tracks import accumulation_effect, memory_score, planning_score, write_tracks_report

ROOT = Path(__file__).resolve().parents[1]


def _scenario(name: str) -> dict:
    return json.loads((ROOT / "evaluation" / name).read_text(encoding="utf-8"))


def _repeat(times: int, function):
    results = [function() for _ in range(times)]
    totals = [item["total"] for item in results]
    return {"runs": totals, "result": results[0],
            "variance": round(max(totals) - min(totals), 6)}


def main() -> int:
    parser = argparse.ArgumentParser(description="run the planning and memory tracks")
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--plan", default="fixtures/tracks/plans/plan-good.json")
    parser.add_argument("--library", default="fixtures/tracks/library",
                        help="library whose evidence has gone stale")
    parser.add_argument("--clean-library", default="fixtures/tracks/library-clean")
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--out", default="reports/tracks-run.json")
    args = parser.parse_args()

    planning_scenario = _scenario("planning/scenario-a.json")
    memory_scenario = _scenario("memory/scenario-a.json")
    plan = json.loads((ROOT / args.plan).read_text(encoding="utf-8"))

    def planning_for(tree: str):
        return lambda: planning_score(planning_scenario["architecture"],
                                      planning_scenario["protection_rules"], plan,
                                      tree_root=tree, baseline_root=args.baseline)

    baseline_planning = _repeat(args.repeat, planning_for(args.baseline))
    candidate_planning = _repeat(args.repeat, planning_for(args.candidate))

    library = ROOT / args.library
    clean = _repeat(args.repeat, lambda: memory_score(memory_scenario, ROOT / args.clean_library))
    tampered = _repeat(args.repeat, lambda: memory_score(memory_scenario, library))
    with tempfile.TemporaryDirectory() as tmp:
        empty_root = Path(tmp) / "empty"
        empty_root.mkdir()
        empty = _repeat(args.repeat, lambda: memory_score(memory_scenario, empty_root))

    report = {
        "date": "2026-12-30",
        "scenarios": {"planning": planning_scenario["id"], "memory": memory_scenario["id"]},
        "plan": args.plan,
        "library": str(args.library),
        "baseline": str(args.baseline),
        "candidate": str(args.candidate),
        "planning": {"baseline": baseline_planning, "candidate": candidate_planning},
        "memory": {"clean": clean, "tampered": tampered, "empty": empty},
        "accumulation": accumulation_effect(clean["result"], empty["result"]),
    }
    # A track that changes its own answer between identical runs cannot be used
    # to judge anything, so the runner refuses the result rather than report it.
    unstable = [name for name, item in
                (("planning_baseline", baseline_planning),
                 ("planning_candidate", candidate_planning),
                 ("memory_clean", clean), ("memory_tampered", tampered),
                 ("memory_empty", empty))
                if item["variance"] != 0]
    report["stable"] = not unstable
    report["unstable_tracks"] = unstable
    write_tracks_report(ROOT, report, Path(args.out).name)
    print(json.dumps({"stable": report["stable"], "unstable": unstable,
                      "planning_baseline": baseline_planning["runs"],
                      "planning_candidate": candidate_planning["runs"],
                      "memory_clean": clean["runs"],
                      "memory_tampered": tampered["runs"],
                      "memory_empty": empty["runs"],
                      "accumulation": report["accumulation"]["reuse_gain"],
                      "out": args.out}, indent=2))
    return 0 if report["stable"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
