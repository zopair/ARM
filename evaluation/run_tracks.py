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
    parser.add_argument("--plan", default=None,
                        help="plan to score; default: <candidate>/development/plan.json")
    parser.add_argument("--architecture-from", default=None,
                        help="tree whose findings the plan is judged against; default: the "
                             "fixed scenario. Passing a tree runs the baseline's own detector "
                             "on it, as the benchmark does for its reference.")
    parser.add_argument("--library", default="fixtures/tracks/library",
                        help="library whose evidence has gone stale")
    parser.add_argument("--clean-library", default="fixtures/tracks/library-clean")
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--candidate-library", default=None,
                        help="library directory inside the candidate to score as well")
    parser.add_argument("--out", default="reports/tracks-run.json")
    args = parser.parse_args()

    planning_scenario = _scenario("planning/scenario-a.json")
    memory_scenario = _scenario("memory/scenario-a.json")

    plan_path = Path(args.plan) if args.plan else Path(args.candidate) / "development" / "plan.json"
    if not plan_path.is_file():
        print(f"no plan to score at {plan_path}", file=sys.stderr)
        return 2
    plan = json.loads(plan_path.read_text(encoding="utf-8"))

    if args.architecture_from:
        from arm.architecture import reference_architecture
        architecture = reference_architecture(args.baseline, args.architecture_from)
        architecture_source = args.architecture_from
    else:
        architecture = planning_scenario["architecture"]
        architecture_source = "evaluation/planning/scenario-a.json"

    def planning_for(tree: str):
        return lambda: planning_score(architecture,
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

    candidate_library = args.candidate_library
    if candidate_library is None and (Path(args.candidate) / "library").is_dir():
        candidate_library = str(Path(args.candidate) / "library")
    from_candidate = (_repeat(args.repeat, lambda: memory_score(memory_scenario, candidate_library))
                      if candidate_library else None)

    report = {
        "date": "2026-12-30",
        "scenarios": {"planning": planning_scenario["id"], "memory": memory_scenario["id"]},
        "architecture_from": architecture_source,
        "plan": str(plan_path),
        "library": str(args.library),
        "baseline": str(args.baseline),
        "candidate": str(args.candidate),
        "planning": {"baseline": baseline_planning, "candidate": candidate_planning},
        "memory": {"clean": clean, "tampered": tampered, "empty": empty,
                   "candidate": from_candidate},
        "accumulation": accumulation_effect(clean["result"], empty["result"]),
    }
    # A track that changes its own answer between identical runs cannot be used
    # to judge anything, so the runner refuses the result rather than report it.
    checks = [("planning_baseline", baseline_planning),
              ("planning_candidate", candidate_planning),
              ("memory_clean", clean), ("memory_tampered", tampered),
              ("memory_empty", empty)]
    if from_candidate:
        checks.append(("memory_candidate", from_candidate))
    unstable = [name for name, item in checks if item["variance"] != 0]
    report["stable"] = not unstable
    report["unstable_tracks"] = unstable
    write_tracks_report(ROOT, report, Path(args.out).name)
    print(json.dumps({"stable": report["stable"], "unstable": unstable,
                      "planning_baseline": baseline_planning["runs"],
                      "planning_candidate": candidate_planning["runs"],
                      "memory_clean": clean["runs"],
                      "memory_tampered": tampered["runs"],
                      "memory_empty": empty["runs"],
                      "memory_candidate": from_candidate["runs"] if from_candidate else None,
                      "accumulation": report["accumulation"]["reuse_gain"],
                      "out": args.out}, indent=2))
    return 0 if report["stable"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
