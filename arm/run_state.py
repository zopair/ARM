"""The state machine for one task run.

A run records the task, the library, the provider and the attempt log, gates
each candidate build, promotes a passing built tool and writes the gap report
when every route is abandoned. Route planning lives in
:mod:`arm.runner_routes`; this module owns the run state and its logging and
promotion lifecycle.
"""

from __future__ import annotations

import json
import time

from arm import gates as gates_mod
from arm.library import LibraryError
from arm.runner_routes import (BELOW, COMPLETE, MAX_ROUTE_CHANGES, ROUTE_PLANS,
                               RouteHandlers, TaskFailed, _gate_record, _sample,
                               _write_candidate)


class _Run(RouteHandlers):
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
        recorded as the isolation gate. Ruff and bandit reuse the statuses saved
        at promotion when the tool file still matches its recorded fingerprint;
        old manifests, stale files and incomplete evidence fall back to running
        the live code-gate view so a passed task never reports gates as not run.
        """
        recorded = self.library.gate_evidence(hit.name)
        valid = {gates_mod.PASSED, gates_mod.FAILED, gates_mod.NOT_INSTALLED}
        if recorded and all(recorded.get(name) in valid for name in ("ruff", "bandit")):
            code = {"ruff": recorded["ruff"], "bandit": recorded["bandit"]}
        else:
            code = gates_mod.code_gates(hit.path)
        self.record["gates"] = {
            "ruff": code["ruff"],
            "bandit": code["bandit"],
            "isolation": gates_mod.PASSED if test.passed else gates_mod.FAILED,
        }

    def _promote_and_run(self, build, gates):
        try:
            entry = self.library.promote(
                name=build.name, code=build.code, entry_point=build.entry,
                purpose=build.purpose, inputs=build.inputs, outputs=build.outputs,
                keywords=build.keywords, source=build.source, licence=build.licence,
                params=build.params, test_status="passed",
                gate_status=dict(self.record["gates"]),
            )
        except LibraryError as exc:
            raise TaskFailed(str(exc)) from exc
        self._log("promote", tool=build.name, manifest="library/manifest.json", entry=entry)
        final = self._deliver(build.name, "built", gates["test"], f"route-{len(self.routes) + 1}")
        return {"passed": True, "tool": build.name, "reason": "every gate passed",
                "final": final, "gates": gates["gates"]}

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


__all__ = ["_Run"]
