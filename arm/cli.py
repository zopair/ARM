"""Command line entry point for task execution and controlled self-evolution."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from arm.architecture import inspect_architecture, write_architecture_report
from arm.benchmark import run_benchmark
from arm.self_development import evaluate_evolution, prepare_evolution, self_improve
from arm.evolution import create_candidate, evaluate_candidate, promote_candidate, write_evaluation
from arm.library import Library
from arm.providers import DryRunProvider, GeminiProvider, OpenCodeProvider, RegistryProvider
from arm.providers.openai_workspace import OpenAIWorkspaceProvider
from arm.providers import registry as registry_data
from arm.providers.registry_provider import ledger_snapshot
from arm.report import write_report
from arm.runner import DEFAULT_ROOT, TaskFailed, run_all, run_task
from arm.sources import SourceSearch, terms
from arm.task import TaskSpecError


#: sent to OpenCode when a later slice continues the session the previous one opened
CONTINUE_PROMPT = (
    "Continue the same task from where you stopped. Finish the remaining steps of the plan you "
    "wrote (the new test file for the tool you created, and any task evidence still missing), "
    "then end with the concise summary of changed files, rationale and remaining uncertainty."
)


def _print_result(result: dict) -> None:
    status = result.get("status")
    if status == "failed":
        print(f"task {result.get('task')}: FAILED - {result.get('reason')}")
        return
    print(f"task {result['task']}")
    print(f"  provider:  {result.get('provider', 'dry-run')}")
    if result.get("tool"):
        print(f"  tool:      {result['tool']} ({result['source']})")
    if status == "done":
        print(f"  label:     {result.get('label')}")
        print(f"  isolation: {result.get('isolation')}")
        print(f"  output:    {result['output']}")
    else:
        print(f"  status:    {status}")
        print(f"  label:     {result.get('label')} - not a complete result")
        for item in result.get("missing") or []:
            print(f"  missing:   {item}")
        if result.get("output"):
            print(f"  output:    {result['output']} (below what was asked)")
        if result.get("report"):
            print(f"  report:    {result['report']}")
    print(f"  routes:    {len(result.get('routes') or [])} (python -m arm report)")
    print(f"  log:       {result['log']}")


def _print_search(search: dict) -> None:
    if not search.get("enabled", True):
        print(f"query: {search.get('query') or '-'}")
        print(f"  {search['reason']}")
        return
    print(f"query: {search['query']}")
    for name, state in search["sources"].items():
        print(f"  {name:<12} {state['status']:<12} {state['results']:>2}  {state['reason']}")
        if state.get("retry_after_seconds") is not None:
            print(f"  {'':<12} retry after {state['retry_after_seconds']}s")
    if not search["results"]:
        print("no results")
        return
    print()
    for item in search["results"]:
        print(f"[{item['source']}] {item['name']} - {item['licence'] or 'no licence stated'}")
        if item["description"]:
            print(f"    {item['description']}")
        print(f"    {item['url']}")


def _print_sources() -> None:
    for source in SourceSearch().describe():
        print(f"{source['source']}: up to {source['results_per_search']} results per search")
        print(f"  {source['limit']}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="arm", description="ARM, the execution arm")
    parser.add_argument("--root", default=str(DEFAULT_ROOT), help="repository root to work in")
    parser.add_argument("--provider", choices=("dry-run", "gemini", "opencode", "registry",
                                               "openai_workspace"),
                        default="dry-run",
                        help="which provider builds a missing tool (opencode writes the file itself)")
    sub = parser.add_subparsers(dest="command", required=True)

    run_parser = sub.add_parser("run", help="run one task file end to end")
    run_parser.add_argument("task")
    all_parser = sub.add_parser("run-all", help="run every task file in a directory, in order")
    all_parser.add_argument("tasks_dir", nargs="?", default="tasks")
    sub.add_parser("library", help="print the tool library index")

    search_parser = sub.add_parser("search", help="search the free sources for a capability")
    search_parser.add_argument("query")
    search_parser.add_argument("--limit", type=int, default=5)
    search_parser.add_argument("--timeout", type=float, default=8.0)
    search_parser.add_argument("--offline", action="store_true")
    search_parser.add_argument("--json", action="store_true")
    sub.add_parser("sources", help="what each free source is and what its limits are")

    providers_parser = sub.add_parser("providers",
                                      help="the provider registry, its free limits and its counters")
    providers_parser.add_argument("--json", action="store_true", help="print the rows as JSON")

    report_parser = sub.add_parser("report", help="print and write one table over every task from the attempt log")
    report_parser.add_argument("--out", default=None, help="where to write the table (default reports/attempts.md)")

    architecture_parser = sub.add_parser("architecture", help="inspect ARM's static module architecture")
    architecture_parser.add_argument("--out", default=None, help="write JSON report (default reports/architecture.json)")
    architecture_parser.add_argument("--json", action="store_true", help="print complete JSON model")

    candidate_parser = sub.add_parser("candidate-create", help="create a clean, separate candidate workspace")
    candidate_parser.add_argument("path", help="candidate directory path")
    candidate_parser.add_argument("--from-version", default=None,
                                  help="start from a previously accepted .arm/versions/<id> archive")

    evaluate_parser = sub.add_parser("candidate-evaluate", help="regression-test and conditionally archive a candidate")
    evaluate_parser.add_argument("path", help="candidate directory previously created and modified")
    evaluate_parser.add_argument("--version", required=True, help="unique recovery version identifier")
    evaluate_parser.add_argument("--timeout", type=int, default=180)
    evaluate_parser.add_argument("--baseline", default=None,
                                 help="baseline checkout/archive to compare against (default: --root)")

    sub.add_parser("benchmark", help="run repeated offline acceptance and tool-reuse benchmark")

    evaluation_parser = sub.add_parser("evaluation", help="every architecture finding, split into actionable and protected")
    evaluation_parser.add_argument("--root-tree", default=None, help="tree to inspect; default: the repository root")
    evaluation_parser.add_argument("--json", action="store_true")

    tracks_parser = sub.add_parser("tracks", help="the planning and memory measurement tracks, separate from the benchmark")
    tracks_parser.add_argument("--planning-scenario", default=None)
    tracks_parser.add_argument("--plan", default=None, help="the plan JSON to score")
    tracks_parser.add_argument("--candidate-root", default=None, help="tree the plan was applied to")
    tracks_parser.add_argument("--baseline-root", default=None, help="tree it started from")
    tracks_parser.add_argument("--memory-scenario", default=None)
    tracks_parser.add_argument("--library", default=None, help="library directory to score")
    tracks_parser.add_argument("--out", default="reports/tracks-latest.json")
    tracks_parser.add_argument("--json", action="store_true")

    versions_parser = sub.add_parser("versions", help="the accepted versions, their fingerprints and their archives")
    versions_parser.add_argument("--verify", action="store_true",
                                 help="re-hash every archived version against its record")
    versions_parser.add_argument("--restore", default=None, metavar="ID",
                                 help="copy an archived version into --to and prove it matches")
    versions_parser.add_argument("--to", default=None, help="destination for --restore/--materialise (must not exist)")
    versions_parser.add_argument("--pin", default=None, metavar="ID",
                                 help="write an archived version as a tagged commit so a clean clone can retrieve it")
    versions_parser.add_argument("--materialise", default=None, metavar="ID",
                                 help="write a pinned version out of Git, without the local archive")
    versions_parser.add_argument("--json", action="store_true")

    improve_parser = sub.add_parser("self-improve", help="ask OpenCode to improve ARM in an isolated candidate")
    improve_parser.add_argument("path", help="separate candidate workspace path")
    improve_parser.add_argument("--version", required=True, help="accepted archive identifier")
    improve_parser.add_argument("--timeout", type=int, default=180)
    improve_parser.add_argument("--from-version", default=None,
                                help="evolve from a previously accepted .arm/versions/<id> archive")
    improve_parser.add_argument("--stage", choices=("all", "prepare", "evolve", "evaluate"),
                                default="all",
                                help="run the whole cycle, or one resumable stage kept in --state")
    improve_parser.add_argument("--state", default=None,
                                help="path of the state file a staged cycle keeps between stages")
    improve_parser.add_argument("--session", default=None,
                                help="OpenCode session name, so a later --stage evolve continues it")

    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    provider = {"dry-run": DryRunProvider, "gemini": GeminiProvider,
                "opencode": OpenCodeProvider, "registry": RegistryProvider,
                "openai_workspace": OpenAIWorkspaceProvider}[args.provider]()

    if args.command == "run":
        try:
            result = run_task(args.task, root=root, provider=provider)
        except (TaskFailed, TaskSpecError) as exc:
            print(f"task failed: {exc}", file=sys.stderr)
            return 1
        _print_result(result)
        return 0 if result.get("status") == "done" else 1
    if args.command == "run-all":
        results = run_all(args.tasks_dir, root=root, provider=provider)
        for result in results:
            _print_result(result)
        return 0 if all(item.get("status") == "done" for item in results) else 1
    if args.command == "report":
        report_text, path = write_report(root, args.out)
        print(report_text, end="")
        print(f"written: {path}")
        return 0
    if args.command == "search":
        need = {"capability": args.query, "keywords": terms({"capability": args.query}, 5)}
        search = SourceSearch(limit=args.limit, timeout=args.timeout, offline=args.offline).search(need)
        print(json.dumps(search, indent=2, ensure_ascii=False) if args.json else "")
        if not args.json:
            _print_search(search)
        return 0 if search["results"] else 1
        return 0

    if args.command == "providers":
        from arm.logs import AttemptLog
        rows = ledger_snapshot(registry_data.entries(), AttemptLog(root).read())
        if args.json:
            print(json.dumps({"providers": rows, "dropped": registry_data.DROPPED},
                             indent=2, ensure_ascii=False))
            return 0
        for row in rows:
            capacity = row["capacity"]
            used = f"{row['used']}/{capacity['limit']} this {capacity['window']}" if capacity else "uncounted"
            print(f"{row['provider']:<12} {row['route']:<11} {row['vendor']:<26} {used}")
            print(f"  {row['capacity_text']}")
            if row.get("budget") and row["budget"] != row["provider"]:
                print(f"  draws on the {row['budget']} budget")
            if row.get("exhausted_until"):
                print(f"  out until {row['exhausted_until']}")
            if row.get("cooling_until"):
                print(f"  cooling down until {row['cooling_until']}")
        if registry_data.DROPPED:
            print()
            print("not in the registry:")
            for item in registry_data.DROPPED:
                print(f"  {item['vendor']}: {item['reason']}")
        return 0

    if args.command == "sources":
        _print_sources()
        return 0
    if args.command == "library":
        entries = Library(root).entries()
        if not entries:
            print("library is empty")
            return 0
        for entry in entries:
            print(f"{entry['name']}: {entry['purpose']}")
            print(f"  keywords: {', '.join(entry['keywords'])}")
            print(f"  test: {entry['test_status']} | source: {entry['source']} | reused {entry.get('reuse_count', 0)}x")
        return 0
    if args.command == "evaluation":
        from arm.architecture import evaluation_summary, inspect_architecture, protection_rules
        from arm.self_development import PROTECTED_EVIDENCE, PROTECTED_FILES, PROTECTED_PREFIXES
        report = inspect_architecture(args.root_tree or root)
        summary = evaluation_summary(report, protection_rules(PROTECTED_FILES, PROTECTED_PREFIXES,
                                                              PROTECTED_EVIDENCE))
        if args.json:
            print(json.dumps(summary, indent=2, ensure_ascii=False))
        else:
            print(f"legacy penalty {summary['legacy_penalty']} "
                  f"({summary['protected_penalty']} protected, {summary['actionable_penalty']} actionable)")
            print("protected findings: " + (", ".join(summary["protected_findings"]) or "none"))
            print("actionable opportunities: " + (", ".join(summary["actionable_opportunities"]) or "none"))
        return 0


    if args.command == "tracks":
        from arm import tracks as tracks_mod
        result = {}
        if args.planning_scenario and args.plan:
            scenario = json.loads(Path(args.planning_scenario).read_text(encoding="utf-8"))
            plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
            result["planning"] = tracks_mod.planning_score(
                scenario["architecture"], scenario["protection_rules"], plan,
                tree_root=args.candidate_root, baseline_root=args.baseline_root)
        if args.memory_scenario:
            scenario = json.loads(Path(args.memory_scenario).read_text(encoding="utf-8"))
            result["memory"] = tracks_mod.memory_score(scenario, args.library or root)
        if not result:
            print("nothing to score: pass --planning-scenario/--plan and/or --memory-scenario",
                  file=sys.stderr)
            return 2
        path = tracks_mod.write_tracks_report(root, result, Path(args.out).name)
        print(json.dumps(result, indent=2, ensure_ascii=False) if args.json
              else "\n".join(f"{name}: total {value['total']} {value['metrics']}"
                              for name, value in result.items()) + f"\nwritten: {path}")
        return 0

    if args.command == "versions":
        from arm import versions as version_log
        if args.pin:
            result = version_log.pin(root, args.pin)
            print(json.dumps(result, indent=2) if args.json else
                  f"pinned {result['id']} at {result.get('tag')} ({result.get('commit', '')[:12]})")
            return 0
        if args.materialise:
            if not args.to:
                print("--materialise needs --to", file=sys.stderr)
                return 2
            result = version_log.materialise(root, args.materialise, args.to)
            print(json.dumps(result, indent=2) if args.json else
                  f"materialised {result['id']} to {result['path']}: {result['fingerprint']['files']} files "
                  f"{result['fingerprint']['sha256'][:12]}")
            return 0
        if args.restore:
            if not args.to:
                print("--restore needs --to", file=sys.stderr)
                return 2
            result = version_log.restore(root, args.restore, args.to)
            print(json.dumps(result, indent=2) if args.json else
                  f"restored {result['id']} to {result['path']}: matches record {result['matches_record']}")
            return 0 if result["matches_record"] else 1
        if args.verify:
            result = version_log.verify(root)
            print(json.dumps(result, indent=2) if args.json else
                  "\n".join(f"{item['id']}: {'ok' if item['ok'] else item['reason']}"
                             for item in result["results"]) or "no versions recorded")
            return 0 if result["passed"] else 1
        log = version_log.load(root)
        print(json.dumps(log, indent=2) if args.json else
              "\n".join(f"{item['id']}: {item.get('commit', '')} {item.get('fingerprint', {}).get('sha256', '')[:12]}"
                         for item in log["versions"]) or "no versions recorded")
        return 0

    if args.command == "benchmark":
        result = run_benchmark(root)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if result["tasks_passed"] == result["tasks_total"] else 1
    if args.command == "self-improve":
        if args.provider not in ("opencode", "openai_workspace"):
            print("self-improve requires --provider opencode or openai_workspace",
                  file=sys.stderr)
            return 2
        baseline = (root / ".arm" / "versions" / args.from_version
                    if args.from_version else root)
        if args.stage != "all" and not args.state:
            print("a staged cycle needs --state FILE", file=sys.stderr)
            return 2
        state = Path(args.state) if args.state else None
        try:
            if args.stage == "prepare":
                prepared = prepare_evolution(root, args.path, baseline)
                state.write_text(json.dumps(prepared, indent=2), encoding="utf-8")
                print(f"candidate: {prepared['candidate']}")
                print(f"prompt: {len(prepared['prompt'])} characters, kept in {state}")
                print("next: --stage evolve")
                return 0
            if args.stage == "evolve":
                prepared = json.loads(state.read_text(encoding="utf-8"))
                session = prepared.get("session") or args.session
                continuing = bool(prepared.get("proposals"))
                prompt = CONTINUE_PROMPT if continuing else prepared["prompt"]
                proposal = provider.evolve_architecture(prepared["candidate"], prompt,
                                                        session=session)
                prepared.setdefault("proposals", []).append(proposal)
                prepared["session"] = proposal.get("session") or session
                changed = sorted({name for item in prepared["proposals"]
                                  for name in item.get("changed_files", [])})
                prepared["proposal"] = {
                    "model": proposal.get("model"), "changed_files": changed,
                    "slices": len(prepared["proposals"]),
                    "seconds": round(sum(item.get("seconds") or 0
                                         for item in prepared["proposals"]), 1),
                    "returncode": 0, "session": prepared["session"],
                }
                state.write_text(json.dumps(prepared, indent=2), encoding="utf-8")
                print(f"slice {len(prepared['proposals'])}: changed files so far: "
                      f"{', '.join(changed) or 'none'}")
                print("next: --stage evolve to continue, or --stage evaluate when the work is done")
                return 0
            if args.stage == "evaluate":
                prepared = json.loads(state.read_text(encoding="utf-8"))
                if "proposal" not in prepared:
                    print("no proposal in the state file; run --stage evolve first", file=sys.stderr)
                    return 2
                result = evaluate_evolution(prepared, args.version, prepared["proposal"],
                                            timeout=args.timeout)
            else:
                result = self_improve(root, args.path, args.version, provider,
                                      timeout=args.timeout, baseline_root=baseline)
        except Exception as exc:
            print(f"self-improvement stopped: {exc}", file=sys.stderr)
            return 1
        # One record per cycle, written from the same result the verdict comes from.
        from arm.cycle_record import CycleRecord, inconsistencies, replay
        record = CycleRecord(args.version)
        prepared_for_record = {}
        if args.state:
            prepared_for_record = json.loads(Path(args.state).read_text(encoding="utf-8"))
        if prepared_for_record.get("proposal"):
            record.stage("prepare", baseline=str(baseline),
                     sha=(result.get("reference") or {}).get("sha"),
                     plan=prepared_for_record.get("plan_path"))
            record.stage("plan", path=prepared_for_record.get("plan_path"))
            record.stage("evolve", changed=prepared_for_record["proposal"].get("changed_files", []),
                         slices=prepared_for_record["proposal"].get("slices"))
        record.stage("evaluate", integrity=result["integrity"]["passed"],
                     regression=result["regression"]["comparison"]["accepted"])
        if result.get("archive"):
            record.stage("archive", archive_id=result["archive"].get("id"),
                         files=result["archive"].get("files"),
                         fingerprint=result["archive"].get("fingerprint"))
        else:
            record.skip("archive", "candidate rejected: nothing was accepted, so nothing "
                                   "was archived")
        if result.get("restore"):
            record.stage("verify", restored=result["restore"].get("restored"),
                         fingerprint=result["restore"].get("fingerprint"))
        else:
            record.skip("verify", "nothing was archived, so there was nothing to restore")
        record.verdict(result["accepted"],
                       result.get("decision_reasons") or result.get("reasons") or [],
                       benchmark=result["benchmark_comparison"],
                       tracks=result.get("tracks"),
                       archive=(result.get("archive") or {}).get("id"),
                       verify=result.get("restore"),
                       evidence_sha=(result.get("reference") or {}).get("sha"))
        record_path = record.write(Path(root) / "reports" / "cycles")
        print(f"cycle record: {record_path}")
        print(f"replay: {replay(record.to_dict())}")
        for problem in inconsistencies(record.to_dict()):
            print(f"record inconsistency: {problem}")
        print(f"baseline: {baseline}")
        print(f"source changes: {', '.join(result['proposal'].get('changed_files', []))}")
        print(f"integrity: {'PASS' if result['integrity']['passed'] else 'FAIL'}")
        print(f"regression: {'PASS' if result['regression']['comparison']['accepted'] else 'FAIL'}")
        print(f"benchmark: {'IMPROVED' if result['benchmark_comparison']['improved'] else 'NO GAIN'}")
        print(f"decision: {'ACCEPT' if result['accepted'] else 'REJECT'}")
        if result.get("archive"):
            print(f"recovery archive: {result['archive']['version_path']}")
        else:
            print("reasons: " + ", ".join(result.get("rejection_reasons", [])))
        print(f"evidence: reports/self-improvement-{args.version}.json")
        return 0 if result["accepted"] else 1
    if args.command == "architecture":
        model = inspect_architecture(root)
        if args.json:
            print(json.dumps(model, indent=2, ensure_ascii=False))
        else:
            path = write_architecture_report(root, args.out)
            print(f"modules: {model['summary']['python_modules']}")
            print(f"internal dependency edges: {model['summary']['internal_edges']}")
            print(f"findings: {model['summary']['findings']}")
            for finding in model["findings"]:
                print(f"- [{finding['severity']}] {finding['code']} {finding['module']}: {finding['evidence']}")
                print(f"  recommendation: {finding['recommendation']}")
            print(f"written: {path}")
        return 0
    if args.command == "candidate-create":
        source = root / ".arm" / "versions" / args.from_version if args.from_version else root
        candidate = create_candidate(source, args.path)
        print(f"candidate workspace: {candidate}")
        print(f"baseline source: {source}")
        print("source checkout unchanged; modify the candidate, then run candidate-evaluate")
        return 0
    if args.command == "candidate-evaluate":
        baseline = Path(args.baseline).resolve() if args.baseline else root
        result = evaluate_candidate(baseline, args.path, timeout=args.timeout)
        path = write_evaluation(root, result)
        print(f"baseline: {'PASS' if result['baseline']['passed'] else 'FAIL'} ({result['baseline']['duration_ms']} ms)")
        print(f"baseline source: {baseline}")
        print(f"candidate: {'PASS' if result['candidate']['passed'] else 'FAIL'} ({result['candidate']['duration_ms']} ms)")
        print(f"decision: {'ACCEPT' if result['comparison']['accepted'] else 'REJECT'}")
        if result["comparison"]["accepted"]:
            archived = promote_candidate(root, args.path, args.version)
            print(f"recovery archive: {archived['version_path']}")
        else:
            print("reasons: " + ", ".join(result["comparison"]["reasons"]))
        print(f"evidence: {path}")
        return 0 if result["comparison"]["accepted"] else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
