"""Command line entry point: python -m arm <run|run-all|report|library>."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from arm.library import Library
from arm.providers import DryRunProvider, GeminiProvider, OpenCodeProvider
from arm.runner import DEFAULT_ROOT, TaskFailed, routes_by_task, run_all, run_task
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
    print(f"  routes:    {len(result.get('routes') or [])} (python -m arm report {result['task']})")
    print(f"  log:       {result['log']}")


def _print_report(tasks: dict, only=None) -> None:
    shown = 0
    for task_id in sorted(tasks):
        bucket = tasks[task_id]
        if only and task_id != only:
            continue
        shown += 1
        routes = bucket["routes"]
        print(f"task {task_id}: {len(routes)} route(s)")
        for route in routes:
            head = f"  {route['id'] or '-'} {route['kind']}"
            outcome = route["outcome"]
            timing = ""
            if route["duration_s"] is not None:
                timing = f" {route['duration_s']}s"
            calls = ""
            if route["model_calls"] is not None:
                calls = f" {route['model_calls']} call(s)"
            tool = f" tool: {route['tool']}" if route["tool"] else ""
            print(f"{head:<26} {outcome}{timing}{calls}{tool}")
            if route["plan"]:
                print(f"      plan: {route['plan']}")
            if route["reason"]:
                print(f"      why:  {route['reason']}")
        for skipped in bucket.get("skipped") or []:
            print(f"  (skipped {skipped['kind']}: {skipped['reason']})")
    if not shown:
        print("no routes in the attempt log yet")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="arm", description="ARM, the execution arm")
    parser.add_argument("--root", default=str(DEFAULT_ROOT), help="repository root to work in")
    parser.add_argument("--provider", choices=("dry-run", "gemini", "opencode"), default="dry-run",
                        help="which provider builds a missing tool (opencode writes the file itself)")
    sub = parser.add_subparsers(dest="command", required=True)

    run_parser = sub.add_parser("run", help="run one task file end to end")
    run_parser.add_argument("task")

    all_parser = sub.add_parser("run-all", help="run every task file in a directory, in order")
    all_parser.add_argument("tasks_dir", nargs="?", default="tasks")

    report_parser = sub.add_parser("report", help="show the routes of every task in the attempt log")
    report_parser.add_argument("task", nargs="?", default=None, help="only this task id")
    report_parser.add_argument("--json", action="store_true", help="print the routes as JSON")

    sub.add_parser("library", help="print the tool library index")

    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    provider = {"dry-run": DryRunProvider,
                "gemini": GeminiProvider,
                "opencode": OpenCodeProvider}[args.provider]()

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
        return 0 if result.get("status") == "done" else 1 if all(item.get("status") == "done" for item in results) else 1

    if args.command == "report":
        tasks = routes_by_task(root)
        if args.json:
            print(json.dumps(tasks, indent=2, ensure_ascii=False))
        else:
            _print_report(tasks, only=args.task)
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
