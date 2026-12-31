"""Task-run entry points: plan, look up, search, execute, and log.

This module is the thin orchestration layer. Task I/O and log views live in
:mod:`arm.task_inputs`, default collaborators in :mod:`arm.runner_environment`,
and the state machine in :mod:`arm.run_state`.
"""

from __future__ import annotations

from pathlib import Path

from arm.runner_environment import make_library, resolve_provider, search_sources
from arm.run_state import _Run
from arm.task_inputs import (DEFAULT_ROOT, TaskFailed, TaskSpecError, experience_for, load_task,
                             log_lines, open_log, read_inputs, read_log, routes_by_task)


def run_task(task_path, root=None, provider=None, timeout=20, source_search=None) -> dict:
    root = Path(root) if root else DEFAULT_ROOT
    task = load_task(task_path)
    library = make_library(root)
    log = open_log(root)
    provider = resolve_provider(provider)
    if hasattr(provider, "start_task"):
        provider.start_task(task.id)
    if hasattr(provider, "attach"):
        provider.attach(task.id, log)
    if hasattr(provider, "reserve_calls"):
        # the reduced route is the one that still delivers something, so it keeps a call
        provider.reserve_calls(1)

    plan = provider.plan(task)
    log.append(task.id, "plan", provider=provider.name, steps=plan["steps"],
               acceptance=plan["acceptance"])

    input_text, expected_text = read_inputs(task, root)
    need = task.need

    hits = library.search(need)
    log.append(task.id, "library_lookup", capability=need["capability"],
               keywords=need["keywords"],
               hits=[{"name": hit.name, "score": hit.score} for hit in hits])
    search = search_sources(source_search, need)
    log.append(task.id, "source_search", wired=search.get("wired"),
               enabled=search.get("enabled", True), query=search.get("query"),
               sources={name: (state.get("status") if isinstance(state, dict) else state)
                        for name, state in (search.get("sources") or {}).items()},
               results=len(search.get("results") or []), reason=search.get("reason"))

    experience = experience_for(log, need["capability"])
    if experience:
        log.append(task.id, "experience_retrieved", capability=need["capability"],
                   lessons=len(experience), lessons_used=experience)

    run = _Run(task, root, provider, timeout, input_text, expected_text, log, library,
               hits, search.get("wired"), search, experience)
    return run.execute()


def run_all(tasks_dir, root=None, provider=None, timeout=20, source_search=None) -> list:
    root = Path(root) if root else DEFAULT_ROOT
    results = []
    for path in sorted(Path(tasks_dir).glob("*.task.json")):
        try:
            results.append(run_task(path, root=root, provider=provider, timeout=timeout,
                                    source_search=source_search))
        except (TaskFailed, TaskSpecError) as exc:
            results.append({"task": path.name, "status": "failed", "label": "failed",
                            "reason": str(exc), "missing": [str(exc)], "routes": []})
    return results


__all__ = [
    "DEFAULT_ROOT",
    "TaskFailed",
    "TaskSpecError",
    "log_lines",
    "read_log",
    "routes_by_task",
    "run_all",
    "run_task",
]
