"""Route planning helpers and route handlers for the task runner.

The route handlers only depend on the route contract: they call methods the
run state provides (logging, gates, delivery, promotion) and on the small set
of helpers here. Keeping them separate from the state machine keeps both
modules below the architecture size and coupling budgets.
"""

from __future__ import annotations

import math
from pathlib import Path

from arm import gates as gates_mod
from arm import sandbox
from arm.providers import ProviderError
from arm.task_inputs import TaskFailed, _read as _read_file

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


def _read(path: Path) -> str:
    return _read_file(path)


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


class RouteHandlers:
    """The route methods of a run, mixed into the run state machine."""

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


__all__ = [
    "BELOW",
    "COMPLETE",
    "MAX_ROUTE_CHANGES",
    "ROUTE_ORDER",
    "ROUTE_PLANS",
    "RouteHandlers",
    "SPLIT_PIECES",
    "TaskFailed",
    "_gate_record",
    "_model_of",
    "_pieces",
    "_read",
    "_sample",
    "_write_candidate",
    "gates_mod",
    "sandbox",
]
