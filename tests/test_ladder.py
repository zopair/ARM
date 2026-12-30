"""The replanner: routes, the change cap, and the report.

The gates are stubbed here so the planner is tested without ruff, bandit or a
model. The real gates have their own tests in test_gates.py.
"""

import json
import unittest
from pathlib import Path
from unittest import mock

from arm import gates as gates_mod
from arm import sandbox
from arm.library import Library
from arm.providers.base import BuildResult, Provider, ProviderError
from arm.runner import MAX_ROUTE_CHANGES, routes_by_task, run_task
from tests.helpers import OfflineSearch, make_root

TASK = "tasks/001-dedupe-supplier-emails.task.json"
CODE = "def run(text, params=None):\n    return {'output': text}\n"


def build(name):
    return BuildResult(name=name, code=CODE, entry="run", purpose=f"tool {name}",
                       inputs=["text: str"], outputs=["dict with output: str"],
                       keywords=["dedupe", "lines"], params={})


class ScriptedProvider(Provider):
    name = "scripted"
    supports_repair = True
    supports_escalation = True
    model = "scripted-1"

    def __init__(self, builds=(), repairs=(), escalations=(), rebuilds=(), reductions=(),
                 repair_supported=True, escalation_supported=True):
        self.queue = {"build": list(builds), "repair": list(repairs), "escalate": list(escalations),
                      "rebuild": list(rebuilds), "reduce": list(reductions)}
        self.sequence = []
        self.timeline = []
        self.calls = 0
        self.reserved = 0
        self.supports_repair = repair_supported
        self.supports_escalation = escalation_supported

    def reserve_calls(self, count=1):
        self.timeline.append("reserve")
        self.reserved = count

    def release_reservation(self):
        self.timeline.append("release")
        self.reserved = 0

    def plan(self, task):
        return {"provider": self.name, "command": task.command,
                "acceptance": task.acceptance_summary(), "steps": ["state the criteria"]}

    def _next(self, kind):
        self.sequence.append(kind)
        self.timeline.append(kind)
        self.calls += 1
        if not self.queue[kind]:
            raise ProviderError(f"the scripted provider has no {kind} left")
        return self.queue[kind].pop(0)

    def build(self, need, acceptance=None):
        return self._next("build")

    def repair(self, need, acceptance=None, code="", failure=""):
        return self._next("repair")

    def escalate(self, need, acceptance=None, code="", failure=""):
        return self._next("escalate")

    def rebuild(self, need, acceptance=None, previous=""):
        return self._next("rebuild")

    def reduce(self, need, acceptance=None, failure=""):
        return self._next("reduce")


def fake_gates(passing, actual=None):
    """Stub the gate module: a tool passes when its name is in ``passing``."""
    actual = actual or {}

    def run_gates(*, tool_path, entry, params, input_text, expected_text, timeout=20,
                  tools=None, exact=True, chunks=None):
        name = Path(tool_path).stem
        ok = name in passing
        test = sandbox.TestResult(passed=ok, reason="fake gate", isolation="fake",
                                  actual=actual.get(name, expected_text), expected=expected_text)
        return {
            "passed": ok,
            "failed": [] if ok else ["test"],
            "gates": [{"gate": "test", "passed": ok, "detail": "stub", "output": "" if ok else "output does not match"}],
            "output": "" if ok else "== test ==\noutput does not match the expected output",
            "test": test,
        }

    return run_gates


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()

    def steps(self):
        path = self.root / "logs" / "attempts.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [row["step"] for row in rows]

    def run_with(self, provider, gates):
        with mock.patch.object(gates_mod, "run_gates", gates):
            return run_task(self.root / TASK, root=self.root, provider=provider,
                            source_search=OfflineSearch())

    def test_a_first_build_that_passes_is_one_route_and_complete(self):
        provider = ScriptedProvider(builds=[build("first_tool")])
        result = self.run_with(provider, fake_gates({"first_tool"}))
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["label"], "complete")
        self.assertEqual(len(result["routes"]), 1)
        self.assertEqual(result["routes"][0]["kind"], "build")
        self.assertEqual(result["routes"][0]["outcome"], "passed")
        self.assertEqual(provider.sequence, ["build"])
        self.assertIsNotNone(Library(self.root).find("first_tool"))

    def test_a_repair_stays_inside_the_build_route(self):
        provider = ScriptedProvider(builds=[build("first_tool")], repairs=[build("repaired_tool")])
        result = self.run_with(provider, fake_gates({"repaired_tool"}))
        self.assertEqual(result["status"], "done")
        self.assertEqual(len(result["routes"]), 1)
        self.assertEqual(provider.sequence, ["build", "repair"])
        self.assertIn("repair", self.steps())
        self.assertIsNone(Library(self.root).find("first_tool"))

    def test_a_stronger_model_stays_inside_the_build_route(self):
        provider = ScriptedProvider(builds=[build("first_tool")], repairs=[build("repaired_tool")],
                                    escalations=[build("strong_tool")])
        result = self.run_with(provider, fake_gates({"strong_tool"}))
        self.assertEqual(result["status"], "done")
        self.assertEqual(len(result["routes"]), 1)
        self.assertEqual(provider.sequence, ["build", "repair", "escalate"])

    def test_a_failed_build_route_changes_to_a_different_method(self):
        provider = ScriptedProvider(builds=[build("first_tool")], repairs=[build("repaired_tool")],
                                    escalations=[build("strong_tool")], rebuilds=[build("other_tool")])
        result = self.run_with(provider, fake_gates({"other_tool"}))
        self.assertEqual(result["status"], "done")
        self.assertEqual([route["kind"] for route in result["routes"]],
                         ["build", "different-method"])
        self.assertEqual(result["routes"][0]["outcome"], "abandoned")
        self.assertTrue(result["routes"][0]["reason"])
        self.assertEqual(provider.sequence, ["build", "repair", "escalate", "rebuild"])
        self.assertIsNotNone(Library(self.root).find("other_tool"))

    def test_the_cap_stops_the_replanner_and_the_gap_report_names_every_route(self):
        provider = ScriptedProvider(builds=[build("first_tool")], repairs=[build("repaired_tool")],
                                    escalations=[build("strong_tool")], rebuilds=[build("other_tool")],
                                    reductions=[build("reduced_tool")])
        result = self.run_with(provider, fake_gates(set()))

        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["label"], "below what was asked")
        kinds = [route["kind"] for route in result["routes"]]
        self.assertEqual(kinds[0], "build")
        self.assertEqual(kinds[1], "different-method")
        self.assertLessEqual(len(result["routes"]), 1 + MAX_ROUTE_CHANGES)
        self.assertEqual(len(result["routes"]), 1 + MAX_ROUTE_CHANGES)
        report = (self.root / result["report"]).read_text(encoding="utf-8")
        for kind in kinds:
            self.assertIn(kind, report)
        self.assertIn("no route reached the acceptance criterion", report)
        self.assertEqual(Library(self.root).entries(), [])
        self.assertIn("route_cap", self.steps())
        self.assertNotIn("promote", self.steps())

    def test_the_reduced_route_delivers_below_what_was_asked_and_is_never_promoted(self):
        provider = ScriptedProvider(builds=[build("first_tool")], repairs=[build("repaired_tool")],
                                    escalations=[build("strong_tool")], rebuilds=[build("other_tool")],
                                    reductions=[build("reduced_tool")])
        gates = fake_gates({"reduced_tool"}, actual={"reduced_tool": "only part of it\n"})
        result = self.run_with(provider, gates)

        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["tool"], "reduced_tool")
        self.assertEqual(result["source"], "unpromoted")
        self.assertTrue((self.root / result["output"]).exists())
        self.assertIsNone(Library(self.root).find("reduced_tool"))
        self.assertEqual([route["kind"] for route in result["routes"]][-1], "reduced")
        self.assertIn("not_promoted", self.steps())

    def test_a_library_route_that_fails_still_changes_route(self):
        library = Library(self.root)
        library.promote(name="dedupe_lines", code=CODE, entry_point="run",
                        purpose="Remove duplicate lines from text.",
                        inputs=["text: str"], outputs=["dict with output: str"],
                        keywords=["dedupe", "unique", "duplicates", "lines"],
                        source="test", licence="in-repo")
        provider = ScriptedProvider(builds=[build("first_tool")])
        result = self.run_with(provider, fake_gates({"first_tool"}))
        self.assertEqual([route["kind"] for route in result["routes"]], ["library", "build"])
        self.assertEqual(result["routes"][0]["outcome"], "abandoned")

    def test_the_external_route_is_recorded_as_skipped_when_no_adapter_is_wired(self):
        provider = ScriptedProvider(builds=[build("first_tool")], repairs=[build("repaired_tool")],
                                    escalations=[build("strong_tool")], rebuilds=[build("other_tool")],
                                    reductions=[build("reduced_tool")])
        self.run_with(provider, fake_gates(set()))
        path = self.root / "logs" / "attempts.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        skipped = [row for row in rows if row["step"] == "route_skipped"]
        self.assertTrue(skipped)
        kinds = [item["kind"] for item in skipped]
        self.assertIn("library", kinds)
        self.assertIn("external", kinds)
        external = [item for item in skipped if item["kind"] == "external"][0]
        self.assertTrue(external["reason"])
        self.assertIn("source search", external["reason"])

    def test_the_route_record_carries_plan_tool_gates_duration_and_calls(self):
        provider = ScriptedProvider(builds=[build("first_tool")], repairs=[build("repaired_tool")],
                                    escalations=[build("strong_tool")], rebuilds=[build("other_tool")])
        result = self.run_with(provider, fake_gates({"other_tool"}))
        first = result["routes"][0]
        for key in ("id", "kind", "plan", "outcome", "reason", "tool", "gates", "duration_s",
                    "model_calls"):
            self.assertIn(key, first)
        self.assertEqual(first["tool"], "strong_tool")
        self.assertIsInstance(first["duration_s"], float)
        self.assertIsInstance(first["model_calls"], int)

    def test_a_call_is_reserved_for_the_reduced_route_and_released_there(self):
        provider = ScriptedProvider(builds=[build("first_tool")], repairs=[build("repaired_tool")],
                                    escalations=[build("strong_tool")], rebuilds=[build("other_tool")],
                                    reductions=[build("reduced_tool")])
        self.run_with(provider, fake_gates({"reduced_tool"}))
        self.assertEqual(provider.timeline[0], "reserve")
        self.assertIn("release", provider.timeline)
        self.assertLess(provider.timeline.index("release"), provider.timeline.index("reduce"))

    def test_the_report_command_groups_routes_by_task(self):
        provider = ScriptedProvider(builds=[build("first_tool")])
        self.run_with(provider, fake_gates({"first_tool"}))
        tasks = routes_by_task(self.root)
        self.assertIn("001-dedupe-supplier-emails", tasks)
        routes = tasks["001-dedupe-supplier-emails"]["routes"]
        self.assertEqual(routes[0]["kind"], "build")
        self.assertEqual(routes[0]["outcome"], "passed")
        skipped = [item["kind"] for item in tasks["001-dedupe-supplier-emails"]["skipped"]]
        self.assertIn("external", skipped)


if __name__ == "__main__":
    unittest.main()
