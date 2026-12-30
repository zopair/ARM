"""The harness: one task file in, one logged plan of routes out.

A **route** is one concrete way to reach the acceptance criterion. ARM plans the
first route, runs it, and when it fails it replans onto a materially different
one instead of repeating the same attempt:

  library          a tool already in the library
  external         a ready tool from the free external sources
  build            the provider writes the tool (with one repair and one
                   stronger-model attempt inside this route, same method)
  different-method a fresh build that must not repeat the approach that failed
  split            the same goal on smaller pieces of the input, outputs joined
  reduced          the smallest useful piece, labelled below what was asked

At most ``MAX_ROUTE_CHANGES`` changes are allowed, so a task cannot loop. Every
route is logged when it starts and when it ends, with its plan, the tool or
method it used, its gate results, its duration, its model calls and the reason it
was abandoned. When the cap is reached the task comes back ``incomplete`` with a
gap report naming every route and why each failed.

Nothing is ever promoted from a failed route, and a reduced output is never
presented as the requested result.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path

from arm import gates as gates_mod
from arm import sandbox
from arm.library import Library, LibraryError
from arm.logs import AttemptLog
from arm.providers import DryRunProvider, ProviderError
from arm.sources import SourceSearch
from arm.task import Task, TaskSpecError
from arm.learning import prior_experience

DEFAULT_ROOT = Path(__file__).resolve().parents[1]
COMPLETE = "complete"
BELOW = "below what was asked"

ROUTE_ORDER = ("library", "external", "build", "different-method", "split", "reduced")
MAX_ROUTE_CHANGES = 3
SPLIT_PIECES = 4

ROUTE_PLANS = {
    "library": "use the tool already in the library",
    "external": "use a ready tool from the free external sources",
    "build": "the provider writes the tool for the gap (one repair and one stronger model inside)",
    "different-method": "a fresh build that must not repeat the approach that failed",
    "split": "the same goal on smaller pieces of the input, the outputs joined in order",
    "reduced": "the smallest useful piece, labelled below what was asked",
}


class TaskFailed(RuntimeError):
    pass


def _read(path: Path) -> str:
    if not path.exists():
        raise TaskFailed(f"missing file: {path}")
    return path.read_text(encoding="utf-8")


def _sample(text: str, lines: int = 12, chars: int = 600) -> str:
    """A short excerpt of the real input, so a model provider sees the shape."""
    return "\n".join(text.splitlines()[:lines])[:chars]


def _model_of(provider) -> str:
    return getattr(provider, "last_model", None) or getattr(provider, "model", None) or ""


def _pieces(text: str, count: int = SPLIT_PIECES):
    """Split the input into line-aligned pieces, keeping every newline."""
    lines = text.splitlines(keepends=True)
    if len(lines) < 2:
        return None
    size = max(1, math.ceil(len(lines) / count))
    return ["".join(lines[start:start + size]) for start in range(0, len(lines), size)]


def _gate_record(gate_results) -> dict:
    """The attempt record's three gate fields, from a list of gate results."""
    statuses = {gate["gate"]: (gates_mod.PASSED if gate["passed"] else gates_mod.FAILED)
                for gate in gate_results}
    return {
        "ruff": statuses.get("ruff", gates_mod.NOT_RUN),
        "bandit": statuses.get("bandit", gates_mod.NOT_RUN),
        "isolation": statuses.get("test", gates_mod.NOT_RUN),
    }


def _write_candidate(run_dir: Path, attempt_no: int, build) -> Path:
    path = run_dir / "candidate" / f"attempt-{attempt_no}" / f"{build.name}.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(build.code, encoding="utf-8")
    path.chmod(0o644)
    return path


class _Run:
    """One task, its routes, and the evidence they leave."""

    def __init__(self, task, root, provider, timeout, input_text, expected_text, log, library,
                 hits, wired, search=None, experience=None):
        self.task = task
        self.root = root
        self.provider = provider
        self.timeout = timeout
        self.input_text = input_text
        self.expected_text = expected_text
        self.log = log
        self.library = library
        self.hits = hits
        self.wired = wired
        self.search = search or {}
        self.run_dir = root / "runs" / task.id
        self.acceptance = task.acceptance_summary()
        self.acceptance["input_sample"] = _sample(input_text)
        self.experience = list(experience or [])
        if self.experience:
            self.acceptance["prior_experience"] = self.experience
        self.routes = []
        self.attempt_no = 0
        self.state = {"build": None, "gates": None}
        self.notes = []
        self.started = time.monotonic()
        self.attempt = sum(1 for record in log.read()
                           if record.get("task") == task.id
                           and record.get("step") == "attempt") + 1
        self.record = {"tool": None, "source": None, "result": "failed",
                       "gates": {"ruff": gates_mod.NOT_RUN, "bandit": gates_mod.NOT_RUN,
                                 "isolation": gates_mod.NOT_RUN},
                       "cause": None}

    # -- logging helpers -------------------------------------------------
    def _log(self, step, **fields):
        self.log.append(self.task.id, step, **fields)

    def _calls(self) -> int:
        return getattr(self.provider, "calls", 0) or 0

    def finish(self, status, blocker=None, cause=None, result=None) -> dict:
        """One "attempt" record per run, the row `python -m arm report` reads."""
        return self.log.append(
            self.task.id, "attempt",
            attempt=self.attempt,
            task_type=getattr(self.task, "task_type", "general"),
            capability=self.task.need["capability"],
            acceptance={"criteria": list(self.task.success),
                        "result": result or self.record["result"]},
            tool={"name": self.record["tool"], "source": self.record["source"]},
            duration_ms=int((time.monotonic() - self.started) * 1000),
            model_calls=int(self._calls()),
            gates=self.record["gates"],
            status=status,
            blocker=blocker,
            cause=cause or self.record["cause"],
            remedy="; ".join(self.notes) or "none",
            routes=[{"id": route["id"], "kind": route["kind"], "outcome": route["outcome"],
                     "reason": route["reason"], "model_calls": route["model_calls"]}
                    for route in self.routes],
        )

    # -- delivery --------------------------------------------------------
    def _deliver(self, tool_name, source, test, route_id):
        self.record.update({"tool": tool_name, "source": source, "result": "passed"})
        output_path = self.run_dir / self.task.output_name
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(test.actual, encoding="utf-8")
        self._log("run", tool=tool_name, source=source, output=str(output_path.relative_to(self.root)),
                  meta=test.meta, route=route_id)
        return {
            "task": self.task.id,
            "status": "done",
            "label": COMPLETE,
            "provider": self.provider.name,
            "tool": tool_name,
            "source": source,
            "isolation": test.isolation,
            "output": str(output_path.relative_to(self.root)),
            "log": str(self.log.path.relative_to(self.root)),
            "meta": test.meta,
            "exact_match": bool(test.passed and test.actual == self.expected_text),
            "missing": [],
            "routes": self.routes,
        }

    def _gate(self, build, exact=True, chunks=None, log_step="build"):
        """Write the candidate, gate it, log the attempt. Returns the gate result."""
        self.attempt_no += 1
        path = _write_candidate(self.run_dir, self.attempt_no, build)
        self._log(log_step, tool=build.name, provider=self.provider.name,
                  capability=self.task.need["capability"], candidate=str(path.relative_to(self.root)),
                  calls_used=getattr(self.provider, "calls", None),
                  call_trace=getattr(self.provider, "call_log", None))
        gates = gates_mod.run_gates(tool_path=path, entry=build.entry,
                                    params=self.task.need["params"], input_text=self.input_text,
                                    expected_text=self.expected_text, timeout=self.timeout,
                                    exact=exact, chunks=chunks)
        self._log("gates", tool=build.name, attempt=self.attempt_no, passed=gates["passed"],
                  failed=gates["failed"], gates=gates["gates"], exact=exact,
                  calls_used=getattr(self.provider, "calls", None),
                  call_trace=getattr(self.provider, "call_log", None))
        self._log("test", tool=build.name, source="built", **gates["test"].to_dict())
        self.state["build"], self.state["gates"] = build, gates
        self.record["tool"], self.record["source"] = build.name, "built"
        self.record["gates"] = _gate_record(gates["gates"])
        return gates

    # -- routes ----------------------------------------------------------
    def _record_library_gates(self, hit, test) -> None:
        """Put the library route's gates in the attempt record.

        The library route runs the isolation test only: the tool was gated when
        it was promoted, and a reuse is not a promotion. The test's own result is
        recorded as the isolation gate, and ruff and bandit are recorded as a
        view of the reused file (`gates.code_gates` never decides anything), so a
        passed task never reports its gates as not run.
        """
        code = gates_mod.code_gates(hit.path)
        self.record["gates"] = {
            "ruff": code["ruff"],
            "bandit": code["bandit"],
            "isolation": gates_mod.PASSED if test.passed else gates_mod.FAILED,
        }

    def route_library(self):
        if not self.hits:
            return {"passed": False, "reason": "the library has no tool for this gap"}
        hit = self.hits[0]
        test = sandbox.run_isolated(tool_path=hit.path, entry=hit.entry_point,
                                    params=self.task.need["params"], input_text=self.input_text,
                                    expected_text=self.expected_text, timeout=self.timeout)
        self._log("test", tool=hit.name, source="library", **test.to_dict())
        self._record_library_gates(hit, test)
        if not test.passed:
            self._log("refused", tool=hit.name, source="library",
                      reason="library tool failed its isolation test, so it was not used")
            self.notes.append(f"library tool {hit.name} failed its isolation test; built instead")
            return {"passed": False, "tool": hit.name, "reason": test.reason,
                    "gates": [{"gate": "test", "passed": False, "detail": test.reason, "output": ""}]}
        entry = self.library.record_reuse(hit.name)
        self._log("reuse", tool=hit.name, reuse_count=entry.get("reuse_count", 1))
        final = self._deliver(hit.name, "library", test, f"route-{len(self.routes) + 1}")
        return {"passed": True, "tool": hit.name, "reason": "the library tool passed",
                "final": final, "gates": [{"gate": "test", "passed": True, "detail": test.isolation, "output": ""}]}

    def route_external(self):
        return {"passed": False, "tool": None, "reason": self._external_reason()}

    def _external_reason(self) -> str:
        """Why the external route cannot be taken, in the search's own words."""
        search = self.search
        if not search.get("wired"):
            return "no source adapter is wired"
        if not search.get("enabled", True):
            return f"the source search is off: {search.get('reason') or 'disabled'}"
        found = len(search.get("results") or [])
        if found:
            return (f"{found} candidate(s) found, but adopting a third-party tool automatically "
                    "is not built, so nothing from outside is used")
        return f"the search found no ready tool: {search.get('reason') or 'no results'}"

    def _first_route(self) -> str:
        for kind in ROUTE_ORDER:
            if kind == "library":
                if self.hits:
                    return kind
                self._log("route_skipped", kind=kind, reason="the library has no tool for this gap")
            elif kind == "external":
                self._log("route_skipped", kind=kind, reason=self._external_reason())
            else:
                return kind
        return "build"

    def _ladder(self, need, acceptance, first_build):
        """One method, its repair and its stronger-model attempt. Same route."""
        gates = None
        build = None
        try:
            build = first_build()
        except ProviderError as exc:
            self._log("refused", source="provider", rung="build", reason=str(exc))
            return None, None, str(exc)
        gates = self._gate(build)
        if gates["passed"]:
            return build, gates, ""
        if getattr(self.provider, "supports_repair", False):
            try:
                build = self.provider.repair(need, acceptance=acceptance, code=build.code,
                                             failure=gates["output"])
                self._log("repair", tool=build.name, reason="one repair with the exact gate output")
                gates = self._gate(build, log_step="repair")
                if gates["passed"]:
                    return build, gates, ""
            except ProviderError as exc:
                self._log("refused", source="provider", rung="repair", reason=str(exc))
        if getattr(self.provider, "supports_escalation", False):
            try:
                build = self.provider.escalate(need, acceptance=acceptance, code=build.code,
                                               failure=gates["output"])
                self._log("escalate", tool=build.name, reason="one attempt on the stronger model")
                gates = self._gate(build, log_step="escalate")
                if gates["passed"]:
                    return build, gates, ""
            except ProviderError as exc:
                self._log("refused", source="provider", rung="stronger model", reason=str(exc))
        return build, gates, (gates["failed"] and "failed gates: " + ", ".join(gates["failed"])) or "no build"

    def route_build(self):
        build, gates, reason = self._ladder(self.task.need, self.acceptance,
                                            lambda: self.provider.build(self.task.need, acceptance=self.acceptance))
        if gates is None:
            return {"passed": False, "reason": reason, "gates": None, "tool": None}
        if not gates["passed"]:
            return {"passed": False, "reason": reason, "tool": build.name,
                    "gates": gates["gates"], "detail": gates["output"]}
        return self._promote_and_run(build, gates)

    def route_different_method(self):
        previous = ""
        if self.state["build"] is not None and self.state["gates"] is not None:
            previous = (f"a tool named {self.state['build'].name} written by "
                        f"{self.provider.name}; its gates reported: "
                        + ", ".join(self.state["gates"]["failed"] or ["nothing"]))
        try:
            build = self.provider.rebuild(self.task.need, acceptance=self.acceptance, previous=previous)
        except ProviderError as exc:
            self._log("refused", source="provider", rung="different method", reason=str(exc))
            return {"passed": False, "reason": str(exc), "gates": None, "tool": None}
        gates = self._gate(build, log_step="rebuild")
        if not gates["passed"]:
            return {"passed": False, "reason": "failed gates: " + ", ".join(gates["failed"]),
                    "tool": build.name, "gates": gates["gates"], "detail": gates["output"]}
        return self._promote_and_run(build, gates)

    def route_split(self):
        chunks = _pieces(self.input_text)
        if not chunks:
            return {"passed": False, "reason": "the input is too short to split into pieces"}
        acceptance = dict(self.acceptance)
        acceptance["input_sample"] = _sample(chunks[0])
        acceptance["pieces"] = len(chunks)
        try:
            build = self.provider.build(self.task.need, acceptance=acceptance)
        except ProviderError as exc:
            self._log("refused", source="provider", rung="split", reason=str(exc))
            return {"passed": False, "reason": str(exc), "gates": None, "tool": None}
        gates = self._gate(build, chunks=chunks, log_step="split")
        if not gates["passed"]:
            return {"passed": False, "reason": "failed gates on the pieces: " + ", ".join(gates["failed"]),
                    "tool": build.name, "gates": gates["gates"], "detail": gates["output"]}
        return self._promote_and_run(build, gates)

    def route_reduced(self):
        if hasattr(self.provider, "release_reservation"):
            self.provider.release_reservation()
        failure = "no build was produced"
        if self.state["gates"] is not None:
            failure = self.state["gates"]["output"]
        try:
            build = self.provider.reduce(self.task.need, acceptance=self.acceptance, failure=failure)
        except ProviderError as exc:
            self._log("refused", source="provider", rung="reduced tool", reason=str(exc))
            return {"passed": False, "reason": str(exc), "gates": None, "tool": None}
        gates = self._gate(build, exact=False, log_step="reduce")
        if not gates["passed"]:
            return {"passed": False, "reason": "failed gates: " + ", ".join(gates["failed"]),
                    "tool": build.name, "gates": gates["gates"], "detail": gates["output"]}
        test = gates["test"]
        if test.actual == self.expected_text:
            self._log("not_promoted", tool=build.name, reason="reduced scope kept as evidence")
            return self._promote_and_run(build, gates)
        self._log("not_promoted", tool=build.name,
                  reason="reduced scope: kept as evidence, never promoted on a partial pass")
        output_path = self.run_dir / self.task.output_name
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(test.actual, encoding="utf-8")
        self._log("run", tool=build.name, source="unpromoted",
                  output=str(output_path.relative_to(self.root)), meta=test.meta, label=BELOW)
        return {"passed": False, "partial": True, "tool": build.name,
                "reason": "the reduced tool ran but its output does not match the expected output",
                "gates": gates["gates"], "output": str(output_path.relative_to(self.root)),
                "isolation": test.isolation, "meta": test.meta}

    def _promote_and_run(self, build, gates):
        try:
            entry = self.library.promote(
                name=build.name, code=build.code, entry_point=build.entry,
                purpose=build.purpose, inputs=build.inputs, outputs=build.outputs,
                keywords=build.keywords, source=build.source, licence=build.licence,
                params=build.params, test_status="passed",
            )
        except LibraryError as exc:
            raise TaskFailed(str(exc)) from exc
        self._log("promote", tool=build.name, manifest="library/manifest.json", entry=entry)
        final = self._deliver(build.name, "built", gates["test"], f"route-{len(self.routes) + 1}")
        return {"passed": True, "tool": build.name, "reason": "every gate passed",
                "final": final, "gates": gates["gates"]}

    # -- the replanner ---------------------------------------------------
    def _next_route(self, current, tried) -> str | None:
        start = ROUTE_ORDER.index(current) + 1
        for kind in ROUTE_ORDER[start:]:
            if kind in tried:
                continue
            if kind == "library" and not self.hits:
                self._log("route_skipped", kind=kind, reason="the library has no tool for this gap")
                continue
            if kind == "external":
                self._log("route_skipped", kind=kind, reason=self._external_reason())
                continue
            if kind == "split" and not _pieces(self.input_text):
                self._log("route_skipped", kind=kind, reason="the input is too short to split")
                continue
            return kind
        return None

    def execute(self) -> dict:
        handlers = {"library": self.route_library, "external": self.route_external,
                    "build": self.route_build, "different-method": self.route_different_method,
                    "split": self.route_split, "reduced": self.route_reduced}
        route = self._first_route()
        tried = set()
        changes = 0
        partial = None
        while route is not None:
            route_id = f"route-{len(self.routes) + 1}"
            plan = ROUTE_PLANS[route]
            self._log("route_start", route=route_id, kind=route, plan=plan, change=changes)
            started = time.monotonic()
            calls_before = self._calls()
            tried.add(route)
            outcome = handlers[route]()
            record = {
                "id": route_id,
                "kind": route,
                "plan": plan,
                "outcome": "passed" if outcome["passed"] else "abandoned",
                "reason": outcome.get("reason") or "",
                "tool": outcome.get("tool"),
                "gates": outcome.get("gates"),
                "duration_s": round(time.monotonic() - started, 2),
                "model_calls": self._calls() - calls_before,
            }
            if outcome.get("output"):
                record["output"] = outcome["output"]
            self.routes.append(record)
            self._log("route_end", route=record["id"], kind=record["kind"], plan=record["plan"],
                      outcome=record["outcome"], reason=record["reason"], tool=record["tool"],
                      gates=record["gates"], duration_s=record["duration_s"],
                      model_calls=record["model_calls"])
            if outcome["passed"]:
                self.finish("done", result="passed")
                return outcome["final"]
            if outcome.get("partial"):
                partial = outcome
            if changes >= MAX_ROUTE_CHANGES:
                self._log("route_cap", routes=len(self.routes), changes=changes,
                          reason="the route-change cap was reached")
                break
            following = self._next_route(route, tried)
            if following is None:
                break
            changes += 1
            route = following
        return self._report(partial)

    # -- the gap report --------------------------------------------------
    def _report(self, partial) -> dict:
        outcome_lines = []
        for record in self.routes:
            line = f"- {record['id']} {record['kind']}: {record['outcome']}"
            if record["tool"]:
                line += f" (tool {record['tool']})"
            line += f", {record['duration_s']}s, {record['model_calls']} model calls"
            if record["reason"]:
                line += f"; {record['reason']}"
            outcome_lines.append(line)
        if partial:
            reason = ("the gap was reduced to its smallest useful piece and that tool passed the gates, "
                      "but its output does not match the expected output, so it is below what was asked; "
                      "it was not promoted")
        else:
            reason = ("no route reached the acceptance criterion, so nothing was promoted and no output "
                      "was produced; the gap report lists every route and why each failed")
        cause = "gates"
        if self.state["build"] is None:
            cause = "build"
        elif self.record["gates"]["isolation"] == gates_mod.FAILED:
            cause = f"isolation test of built tool {self.state['build'].name}"
        if partial:
            self.notes.append("the gap was reduced to its smallest useful piece")
        blocker = ""
        if self.state["gates"] is not None:
            blocker = self.state["gates"].get("output") or ""
        if not blocker and self.routes:
            # the first route's reason is the root cause; the last one is only the symptom
            blocker = self.routes[0].get("reason") or ""
        self.finish("incomplete", blocker=blocker or reason, cause=cause, result="failed")
        report_path = self.run_dir / "gap-report.md"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(self._gap_report(outcome_lines, reason), encoding="utf-8")
        self._log("gap_report", report=str(report_path.relative_to(self.root)),
                  routes=len(self.routes), missing=reason)
        return {
            "task": self.task.id,
            "status": "incomplete",
            "label": BELOW,
            "provider": self.provider.name,
            "tool": (partial or {}).get("tool"),
            "source": "unpromoted" if partial else None,
            "isolation": (partial or {}).get("isolation"),
            "output": (partial or {}).get("output"),
            "report": str(report_path.relative_to(self.root)),
            "log": str(self.log.path.relative_to(self.root)),
            "meta": (partial or {}).get("meta") or {},
            "missing": [reason],
            "routes": self.routes,
        }

    def _gap_report(self, outcome_lines, reason) -> str:
        need = self.task.need
        lines = [
            f"# ARM gap report: {self.task.id}",
            "",
            f"Command: {self.task.command}",
            "",
            "## The gap",
            f"- capability: {need['capability']}",
            f"- keywords: {', '.join(need['keywords']) or 'none'}",
            f"- params: {json.dumps(need['params'], ensure_ascii=False)}",
            "",
            "## Acceptance criteria",
            f"- input: {self.acceptance['input']['format']} at {self.acceptance['input']['path']}",
            f"- output: {self.acceptance['output']['path']} ({self.acceptance['output']['format']})",
            "- success:",
        ]
        for position, condition in enumerate(self.acceptance.get("success") or [], start=1):
            lines.append(f"  {position}. {condition}")
        lines += ["", "## Routes tried", *outcome_lines, ""]
        failing = ""
        for record in reversed(self.routes):
            if record.get("gates"):
                for gate in record["gates"]:
                    if not gate["passed"] and gate.get("output"):
                        failing = f"{record['id']} {record['kind']} / {gate['gate']}\n{gate['output']}"
                        break
            if failing:
                break
        if not failing and self.state["gates"] is not None:
            failing = self.state["gates"]["output"]
        lines += ["## Failing gate output (last attempt that produced one)", "```",
                  (failing or "(none)").strip(), "```", "", "## Outcome", reason]
        return "\n".join(lines) + "\n"


def run_task(task_path, root=None, provider=None, timeout=20, source_search=None) -> dict:
    root = Path(root) if root else DEFAULT_ROOT
    task = Task.load(task_path)
    library = Library(root)
    log = AttemptLog(root)
    provider = provider or DryRunProvider()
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

    input_text = _read(root / task.input_path)
    expected_text = _read(root / task.expected_path)
    need = task.need

    hits = library.search(need)
    log.append(task.id, "library_lookup", capability=need["capability"],
               keywords=need["keywords"],
               hits=[{"name": hit.name, "score": hit.score} for hit in hits])
    search = (source_search or SourceSearch()).search(need)
    log.append(task.id, "source_search", wired=search.get("wired"),
               enabled=search.get("enabled", True), query=search.get("query"),
               sources={name: (state.get("status") if isinstance(state, dict) else state)
                        for name, state in (search.get("sources") or {}).items()},
               results=len(search.get("results") or []), reason=search.get("reason"))

    experience = prior_experience(log.read(), need["capability"])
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


def read_log(root=None) -> list:
    root = Path(root) if root else DEFAULT_ROOT
    return AttemptLog(root).read()


def log_lines(root=None) -> str:
    path = AttemptLog(root or DEFAULT_ROOT).path
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8")


def routes_by_task(root=None) -> dict:
    """Every route of every task in the attempt log, ready for the report command."""
    tasks = {}
    for record in read_log(root):
        task_id = record.get("task")
        bucket = tasks.setdefault(task_id, {"task": task_id, "routes": [], "skipped": [],
                                            "outcome": None})
        if record["step"] == "route_start":
            bucket["routes"].append({"id": record.get("route"), "kind": record.get("kind"),
                                     "plan": record.get("plan"), "outcome": "running",
                                     "reason": "", "tool": None, "gates": None,
                                     "duration_s": None, "model_calls": None})
        elif record["step"] == "route_end":
            for route in bucket["routes"]:
                if route["id"] == record.get("route"):
                    route.update({key: record.get(key) for key in
                                  ("outcome", "reason", "tool", "gates", "duration_s", "model_calls")})
        elif record["step"] == "route_skipped":
            bucket["skipped"].append({"kind": record.get("kind"), "reason": record.get("reason")})
        elif record["step"] in ("run", "gap_report"):
            bucket["outcome"] = record["step"]
    return tasks
