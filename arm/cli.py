"""Command line entry point: python -m arm <run|run-all|library|search|sources|report>."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from arm.library import Library
from arm.providers import DryRunProvider, GeminiProvider, OpenCodeProvider, RegistryProvider
from arm.providers import registry as registry_data
from arm.providers.registry_provider import ledger_snapshot
from arm.report import write_report
from arm.runner import DEFAULT_ROOT, TaskFailed, run_all, run_task
from arm.sources import SourceSearch, terms
from arm.task import TaskSpecError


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
    parser.add_argument("--provider", choices=("dry-run", "gemini", "opencode", "registry"),
                        default="dry-run",
                        help="which provider builds a missing tool (opencode writes the file itself)")
    sub = parser.add_subparsers(dest="command", required=True)

    run_parser = sub.add_parser("run", help="run one task file end to end")
    run_parser.add_argument("task")

    all_parser = sub.add_parser("run-all", help="run every task file in a directory, in order")
    all_parser.add_argument("tasks_dir", nargs="?", default="tasks")

    sub.add_parser("library", help="print the tool library index")

    search_parser = sub.add_parser("search", help="search the free sources for a capability")
    search_parser.add_argument("query", help="what to look for, in words")
    search_parser.add_argument("--limit", type=int, default=5, help="results per source")
    search_parser.add_argument("--timeout", type=float, default=8.0, help="seconds per request")
    search_parser.add_argument("--offline", action="store_true", help="contact nothing")
    search_parser.add_argument("--json", action="store_true", help="print the raw result object")

    sub.add_parser("sources", help="what each free source is and what its limits are")

    providers_parser = sub.add_parser("providers",
                                      help="the provider registry, its free limits and its counters")
    providers_parser.add_argument("--json", action="store_true", help="print the rows as JSON")

    report_parser = sub.add_parser("report", help="print and write one table over every task from the attempt log")
    report_parser.add_argument("--out", default=None, help="where to write the table (default reports/attempts.md)")

    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    provider = {"dry-run": DryRunProvider, "gemini": GeminiProvider,
                "opencode": OpenCodeProvider, "registry": RegistryProvider}[args.provider]()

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
        text, path = write_report(root, args.out)
        print(text, end="")
        print(f"written: {path}")
        return 0

    if args.command == "search":
        need = {"capability": args.query, "keywords": terms({"capability": args.query}, 5)}
        search = SourceSearch(limit=args.limit, timeout=args.timeout, offline=args.offline).search(need)
        if args.json:
            print(json.dumps(search, indent=2, ensure_ascii=False))
        else:
            _print_search(search)
        return 0 if search["results"] else 1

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

    return 2
