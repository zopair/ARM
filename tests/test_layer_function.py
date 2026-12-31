"""All eight harness layers do their job, on real inputs.

tests/test_harness_contract.py checks that each layer exists and is protected. This
checks that each one actually works: it runs the layer on a small real input and
looks at the output, so a layer cannot pass by having a file and a shape test.
"""
import tempfile
import unittest
from pathlib import Path

from arm.architecture import reference_architecture
from arm.benchmark import compare_benchmarks
from arm.cycle_record import CycleRecord, load, replay
from arm.development_plan import build_development_plan, write_development_plan
from arm.library import Library
from arm.logs import AttemptLog
from arm.self_development import (is_allowed_new_test, prepare_evolution,
                                  validate_candidate_integrity, _exercises_created_tool,
                                  _imported_tool_modules, _tool_functions)

ROOT = Path(__file__).resolve().parents[1]


def _fixture_tree(tmp, name, modules):
    root = Path(tmp) / name
    (root / "arm").mkdir(parents=True)
    (root / "arm" / "__init__.py").write_text("")
    for relative, text in modules.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return root


class PlanningLayerTest(unittest.TestCase):
    def test_it_turns_findings_into_a_prioritised_backlog_on_disk(self):
        architecture = {"findings": [
            {"code": "large_module", "module": "arm.a", "severity": "medium",
             "evidence": "600 lines"},
            {"code": "dependency_cycle", "module": "arm.b", "severity": "high",
             "evidence": "component of 2: arm.b, arm.c"},
        ]}
        plan = build_development_plan(architecture, {"tasks_passed": 2, "tasks_total": 2})
        targets = [task.get("target_finding", {}).get("id") for task in plan["tasks"]]
        self.assertIn("dependency_cycle:arm.b", targets)
        self.assertIn("large_module:arm.a", targets)
        self.assertEqual(targets[0], "dependency_cycle:arm.b")  # highest severity first
        with tempfile.TemporaryDirectory() as tmp:
            path = write_development_plan(Path(tmp), plan)
            self.assertTrue(path.is_file())


class ExecutionLayerTest(unittest.TestCase):
    def test_a_tool_counts_only_when_a_test_imports_it_calls_it_and_asserts(self):
        tool = ("def dedupe(lines):\n"
                "    seen, out = set(), []\n"
                "    for line in lines:\n"
                "        if line not in seen:\n"
                "            seen.add(line)\n"
                "            out.append(line)\n"
                "    return out\n")
        with tempfile.TemporaryDirectory() as tmp:
            root = _fixture_tree(tmp, "tree", {
                "arm/agent_tools/dedupe.py": tool,
                "tests/test_dedupe.py": (
                    "import unittest\n"
                    "from arm.agent_tools.dedupe import dedupe\n\n"
                    "class DedupeTest(unittest.TestCase):\n"
                    "    def test_dedupes(self):\n"
                    "        self.assertEqual(dedupe(['a', 'a', 'b']), ['a', 'b'])\n"),
                "tests/test_hollow.py": "from arm.agent_tools.dedupe import dedupe\n",
            })
            names = _tool_functions(root / "arm" / "agent_tools" / "dedupe.py")
            self.assertIn("dedupe", names)
            # the proof takes a module -> functions map, keyed by the imported name
            functions = {"dedupe": names}
            self.assertIn("dedupe", _imported_tool_modules(
                __import__("ast").parse((root / "tests" / "test_dedupe.py").read_text())))
            proven = _exercises_created_tool(root, "tests/test_dedupe.py", functions)
            hollow = _exercises_created_tool(root, "tests/test_hollow.py", functions)
        self.assertTrue(proven["passed"])
        self.assertFalse(hollow["passed"])


class MemoryLayerTest(unittest.TestCase):
    def test_a_tool_and_its_evidence_survive_a_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = Library(Path(tmp))
            library.promote(name="dedupe_lines",
                            code="def dedupe_lines(lines):\n    return list(dict.fromkeys(lines))\n",
                            entry_point="dedupe_lines", purpose="remove duplicate lines",
                            inputs=["lines"], outputs=["lines"], keywords=["dedupe", "lines"],
                            source="test", licence="MIT")
            found = Library(Path(tmp)).find("dedupe_lines")
            self.assertIsNotNone(found)
            self.assertEqual(found["name"], "dedupe_lines")
            self.assertTrue(library.tool_path(found["name"]).is_file())
            hits = library.search({"keywords": ["dedupe", "lines"]})
            self.assertTrue(any(hit.name == "dedupe_lines" for hit in hits))


class IndependentEvaluationLayerTest(unittest.TestCase):
    def test_the_reference_detector_reports_the_tree_it_is_given(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = _fixture_tree(tmp, "tree", {
                "arm/big.py": "".join(f"def f{i}():\n" + "    x = 1\n" * 60 + "\n"
                                      for i in range(10))})
            report = reference_architecture(ROOT, tree)
        self.assertTrue(any(item["module"] == "arm.big" for item in report["widened_findings"]))


class SafetyLayerTest(unittest.TestCase):
    def test_a_new_development_test_is_allowed_and_a_modified_one_is_not(self):
        # The name rule decides what a candidate may add; the gate decides what it
        # may change. Both are checked below.
        self.assertTrue(is_allowed_new_test("tests/test_new_development.py"))
        with tempfile.TemporaryDirectory() as tmp:
            baseline = _fixture_tree(tmp, "b", {"tests/test_existing.py": "assert True\n"})
            added = _fixture_tree(tmp, "c", {
                "tests/test_existing.py": "assert True\n",
                "tests/test_new_development.py": "assert True\n"})
            edited = _fixture_tree(tmp, "d", {"tests/test_existing.py": "assert False\n"})
            self.assertEqual(validate_candidate_integrity(baseline, added), [])
            self.assertIn("modified protected file: tests/test_existing.py",
                          validate_candidate_integrity(baseline, edited))


class RegressionLayerTest(unittest.TestCase):
    def test_a_candidate_that_loses_a_pass_is_refused(self):
        baseline = {"tasks_total": 2, "tasks_passed": 2, "exact_matches": 2,
                    "reuse_rate": 0.5, "architecture_penalty": 3, "median_duration_ms": 100}
        worse = dict(baseline, tasks_passed=1, exact_matches=1)
        better = dict(baseline, median_duration_ms=80, reuse_rate=0.6)
        self.assertFalse(compare_benchmarks(baseline, worse)["accepted"])
        self.assertTrue(compare_benchmarks(baseline, better)["accepted"])


class ObservabilityLayerTest(unittest.TestCase):
    def test_the_attempt_log_and_the_cycle_record_can_be_read_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = AttemptLog(Path(tmp))
            log.append("task-1", "run", status="passed", seconds=1.2)
            lines = AttemptLog(Path(tmp)).read()
            self.assertTrue(any(line.get("task") == "task-1" for line in lines))
            record = CycleRecord("cycle-1")
            record.stage("prepare", baseline="abc")
            record.verdict(False, ["no_measurable_improvement"])
            path = record.write(Path(tmp) / "cycles")
            reloaded = load(path)
        self.assertEqual(replay(reloaded)["stages"], ["prepare"])
        self.assertFalse(replay(reloaded)["complete"])


class SelfEvolutionLayerTest(unittest.TestCase):
    def test_prepare_builds_a_candidate_a_plan_and_a_prompt_without_a_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            prepared = prepare_evolution(ROOT, Path(tmp) / "candidate")
            self.assertTrue(Path(prepared["candidate"]).is_dir())
            self.assertTrue(Path(prepared["plan_path"]).is_file())
        self.assertGreater(len(prepared["prompt"]), 1000)
        self.assertIn("tasks", prepared["seed_plan"])


if __name__ == "__main__":
    unittest.main()
