"""The harness: one task file in, one logged attempt out.

Order of work, fixed:
  plan -> library lookup -> free source search -> build the gap ->
  isolated test -> log -> promote -> run

Every run also writes one "attempt" record: the task type and capability, the
acceptance criteria and their result, the tool and where it came from, the
wall-clock duration, the model calls the provider made, the gates, the attempt
number, and the blocker, its cause and the remedy when the run failed. That
record is what `python -m arm report` reads.
"""

from __future__ import annotations

import time
from pathlib import Path

from arm import gates
from arm import sandbox
from arm.library import Library, LibraryError
from arm.logs import AttemptLog
from arm.providers import DryRunProvider, ProviderError
from arm.sources import SourceSearch
from arm.task import Task, TaskSpecError

DEFAULT_ROOT = Path(__file__).resolve().parents[1]


class TaskFailed(RuntimeError):
    pass


def _read(path: Path) -> str:
    if not path.exists():
        raise TaskFailed(f"missing file: {path}")
    return path.read_text(encoding="utf-8")


def _attempt_count(log: AttemptLog, task_id: str) -> int:
    return sum(1 for record in log.read()
               if record.get("task") == task_id and record.get("step") == "attempt")


def run_task(task_path, root=None, provider=None, timeout=20, source_search=None) -> dict:
    root = Path(root) if root else DEFAULT_ROOT
    task = Task.load(task_path)
    library = Library(root)
    log = AttemptLog(root)
    provider = provider or DryRunProvider()

    started = time.monotonic()
    attempt = _attempt_count(log, task.id) + 1
    state = {
        "tool": None,
        "source": None,
        "result": "failed",
        "gates": {"ruff": gates.NOT_RUN, "bandit": gates.NOT_RUN, "isolation": gates.NOT_RUN},
        "notes": [],
    }
    stage = "plan"

    def finish(status: str, blocker=None, cause=None) -> dict:
        return log.append(
            task.id, "attempt",
            attempt=attempt,
            task_type=task.task_type,
            capability=task.need["capability"],
            acceptance={"criteria": list(task.success), "result": state["result"]},
            tool={"name": state["tool"], "source": state["source"]},
            duration_ms=int((time.monotonic() - started) * 1000),
            model_calls=int(getattr(provider, "model_calls", 0)),
            gates=state["gates"],
            status=status,
            blocker=blocker,
            cause=cause,
            remedy="; ".join(state["notes"]) or "none",
        )

    try:
        plan = provider.plan(task)
        log.append(task.id, "plan", provider=provider.name, steps=plan["steps"],
                   acceptance=plan["acceptance"])

        input_text = _read(root / task.input_path)
        expected_text = _read(root / task.expected_path)

        need = task.need
        stage = "library lookup"
        hits = library.search(need)
        log.append(task.id, "library_lookup", capability=need["capability"],
                   keywords=need["keywords"],
                   hits=[{"name": hit.name, "score": hit.score} for hit in hits])

        tool_name = None
        source = None
        result = None

        if hits:
            hit = hits[0]
            stage = f"isolation test of library tool {hit.name}"
            test = sandbox.run_isolated(tool_path=hit.path, entry=hit.entry_point,
                                        params=need["params"], input_text=input_text,
                                        expected_text=expected_text, timeout=timeout)
            log.append(task.id, "test", tool=hit.name, source="library", **test.to_dict())
            state["tool"], state["source"] = hit.name, "library"
            state["gates"] = {**gates.code_gates(hit.path),
                              "isolation": gates.PASSED if test.passed else gates.FAILED}
            if test.passed:
                entry = library.record_reuse(hit.name)
                log.append(task.id, "reuse", tool=hit.name, reuse_count=entry.get("reuse_count", 1))
                tool_name, source, result = hit.name, "library", test
            else:
                log.append(task.id, "refused", tool=hit.name, source="library",
                           reason="library tool failed its isolation test, so it was not used")
                state["notes"].append(
                    f"library tool {hit.name} failed its isolation test ({test.reason}); "
                    "the gap was built instead and the library entry was left as it was")

        if tool_name is None:
            stage = "free source search"
            search = (source_search or SourceSearch()).search(need)
            log.append(task.id, "source_search", wired=search["wired"],
                       enabled=search.get("enabled", True), query=search.get("query", ""),
                       results=len(search["results"]),
                       sources={name: state["status"] for name, state in search.get("sources", {}).items()},
                       reason=search["reason"])
            stage = "build"
            try:
                build = provider.build(need)
            except ProviderError as exc:
                log.append(task.id, "refused", source="provider", reason=str(exc))
                raise TaskFailed(str(exc)) from exc

            candidate_dir = root / "runs" / task.id / "candidate"
            candidate_dir.mkdir(parents=True, exist_ok=True)
            candidate_path = candidate_dir / f"{build.name}.py"
            candidate_path.write_text(build.code, encoding="utf-8")
            log.append(task.id, "build", tool=build.name, provider=provider.name,
                       capability=need["capability"], candidate=str(candidate_path.relative_to(root)))

            stage = f"isolation test of built tool {build.name}"
            test = sandbox.run_isolated(tool_path=candidate_path, entry=build.entry,
                                        params=need["params"], input_text=input_text,
                                        expected_text=expected_text, timeout=timeout)
            log.append(task.id, "test", tool=build.name, source="built", **test.to_dict())
            state["tool"], state["source"] = build.name, "built"
            state["gates"] = {**gates.code_gates(candidate_path),
                              "isolation": gates.PASSED if test.passed else gates.FAILED}
            if not test.passed:
                log.append(task.id, "refused", tool=build.name, source="built", reason=test.reason)
                raise TaskFailed(f"{build.name} failed its isolation test: {test.reason}")

            stage = "promote"
            try:
                entry = library.promote(
                    name=build.name, code=build.code, entry_point=build.entry,
                    purpose=build.purpose, inputs=build.inputs, outputs=build.outputs,
                    keywords=build.keywords, source=build.source, licence=build.licence,
                    params=build.params, test_status="passed",
                )
            except LibraryError as exc:
                raise TaskFailed(str(exc)) from exc
            log.append(task.id, "promote", tool=build.name, manifest="library/manifest.json",
                       entry=entry)
            tool_name, source, result = build.name, "built", test

        stage = "run"
        output_path = root / "runs" / task.id / task.output_name
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(result.actual, encoding="utf-8")
        log.append(task.id, "run", tool=tool_name, source=source,
                   output=str(output_path.relative_to(root)), meta=result.meta)

        state["result"] = "passed"
        finish("done")

        return {
            "task": task.id,
            "status": "done",
            "tool": tool_name,
            "source": source,
            "isolation": result.isolation,
            "output": str(output_path.relative_to(root)),
            "log": str(log.path.relative_to(root)),
            "meta": result.meta,
        }
    except (TaskFailed, TaskSpecError) as exc:
        finish("failed", blocker=str(exc), cause=stage)
        raise


def run_all(tasks_dir, root=None, provider=None, timeout=20, source_search=None) -> list:
    root = Path(root) if root else DEFAULT_ROOT
    results = []
    for path in sorted(Path(tasks_dir).glob("*.task.json")):
        try:
            results.append(run_task(path, root=root, provider=provider, timeout=timeout,
                                    source_search=source_search))
        except (TaskFailed, TaskSpecError) as exc:
            results.append({"task": path.name, "status": "failed", "reason": str(exc)})
    return results


def read_log(root=None) -> list:
    root = Path(root) if root else DEFAULT_ROOT
    return AttemptLog(root).read()


def log_lines(root=None) -> str:
    path = AttemptLog(root or DEFAULT_ROOT).path
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8")
