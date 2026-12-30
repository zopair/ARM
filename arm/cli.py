"""Command line entry point: python -m arm <run|run-all|library>."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from arm.library import Library
from arm.report import write_report
from arm.runner import DEFAULT_ROOT, TaskFailed, run_all, run_task
from arm.task import TaskSpecError


def _print_result(result: dict) -> None:
    if result.get("status") != "done":
        print(f"task {result.get('task')}: FAILED - {result.get('reason')}")
        return
    print(f"task {result['task']}")
    print(f"  tool:      {result['tool']} ({result['source']})")
    print(f"  isolation: {result['isolation']}")
    print(f"  output:    {result['output']}")
    print(f"  log:       {result['log']}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="arm", description="ARM, the execution arm")
    parser.add_argument("--root", default=str(DEFAULT_ROOT), help="repository root to work in")
    sub = parser.add_subparsers(dest="command", required=True)

    run_parser = sub.add_parser("run", help="run one task file end to end")
    run_parser.add_argument("task")

    all_parser = sub.add_parser("run-all", help="run every task file in a directory, in order")
    all_parser.add_argument("tasks_dir", nargs="?", default="tasks")

    sub.add_parser("library", help="print the tool library index")

    report_parser = sub.add_parser("report", help="print and write one table over every task from the attempt log")
    report_parser.add_argument("--out", default=None, help="where to write the table (default reports/attempts.md)")

    args = parser.parse_args(argv)
    root = Path(args.root).resolve()

    if args.command == "run":
        try:
            result = run_task(args.task, root=root)
        except (TaskFailed, TaskSpecError) as exc:
            print(f"task failed: {exc}", file=sys.stderr)
            return 1
        _print_result(result)
        return 0

    if args.command == "run-all":
        results = run_all(args.tasks_dir, root=root)
        for result in results:
            _print_result(result)
        return 0 if all(item.get("status") == "done" for item in results) else 1

    if args.command == "report":
        text, path = write_report(root, args.out)
        print(text, end="")
        print(f"written: {path}")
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
