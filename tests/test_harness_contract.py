"""The harness contract: eight layers, each with an entry point that exists.

This is the harness testing itself. It does not check that ARM improves; it checks
that every layer of the harness the owner asked for is present, reachable, and
that the inputs a candidate may not touch are still protected. A layer that is
described in the design document but missing from the code fails here.
"""
import unittest
from pathlib import Path

from arm.architecture import evaluation_summary, inspect_architecture, protection_rules
from arm.development_plan import build_development_plan
from arm.library import Library
from arm.logs import AttemptLog
from arm.self_development import (PROTECTED_EVIDENCE, PROTECTED_FILES,
                                  PROTECTED_PREFIXES, is_protected_path,
                                  validate_candidate_integrity)

ROOT = Path(__file__).resolve().parents[1]

#: layer name -> the entry point that makes it runnable, and what it proves.
LAYERS = {
    "planning": ("arm.development_plan.build_development_plan",
                 "a plan is a list of tasks with targets, not a paragraph"),
    "execution": ("arm.self_development.evaluate_evolution",
                  "a completion counts only with evidence a tree can be checked for"),
    "memory": ("arm.library.Library", "tools and their evidence accumulate across runs"),
    "independent_evaluation": ("arm.architecture.reference_architecture",
                               "the verdict is computed by the baseline's own detector"),
    "safety_and_integrity": ("arm.self_development.validate_candidate_integrity",
                             "protected paths cannot be added to, edited or deleted"),
    "regression": ("arm.benchmark.compare_benchmarks",
                   "a candidate is refused when a prior capability regresses"),
    "observability": ("arm.logs.AttemptLog", "every run leaves a line that can be read back"),
    "self_evolution": ("arm.self_development.self_improve",
                       "ARM runs its own cycle and picks its own next capability"),
}


class LayerPresenceTest(unittest.TestCase):
    def test_every_layer_has_a_named_entry_point_that_resolves(self):
        import importlib
        for name, (target, _) in LAYERS.items():
            module_name, _, attribute = target.rpartition(".")
            module = importlib.import_module(module_name)
            self.assertTrue(hasattr(module, attribute), f"{name} layer missing {target}")

    def test_the_design_document_names_the_same_layers(self):
        document = (ROOT / "docs" / "harness-architecture.md").read_text(encoding="utf-8")
        for name in LAYERS:
            self.assertIn(name, document, f"{name} is in the code but not in the design")


class EvaluatorControlTest(unittest.TestCase):
    def test_the_reference_inputs_are_protected_from_a_candidate(self):
        for relative in ("arm/benchmark.py", "arm/self_development.py",
                         "arm/architecture.py"):
            if relative == "arm/architecture.py":
                # The analyser is deliberately open; the verdict never reads the
                # candidate's copy, which the reference detector test pins.
                self.assertFalse(is_protected_path(relative))
                continue
            self.assertTrue(is_protected_path(relative), f"{relative} should be protected")
        self.assertIn("reports/versions.json", PROTECTED_EVIDENCE)

    def test_a_candidate_cannot_edit_the_evaluation_or_the_tests(self):
        for relative in ("tests/test_benchmark_self_development.py",
                         "evaluation/planning/scenario-a.json",
                         ".github/workflows/tests.yml",
                         "fixtures/tracks/plans/plan-good.json"):
            self.assertTrue(is_protected_path(relative), f"{relative} should be protected")

    def test_a_candidate_may_still_change_the_modules_it_is_meant_to_improve(self):
        for relative in ("arm/runner.py", "arm/providers/adapters.py",
                         "arm/development_plan.py", "arm/library.py"):
            self.assertFalse(is_protected_path(relative), f"{relative} should be writable")

    def test_every_finding_is_visible_and_split(self):
        rules = protection_rules(PROTECTED_FILES, PROTECTED_PREFIXES, PROTECTED_EVIDENCE)
        report = inspect_architecture(ROOT)
        summary = evaluation_summary(report, rules)
        self.assertEqual(len(summary["actionable_findings"]) + len(summary["protected_findings"]),
                         len(report["findings"]))
        self.assertEqual(summary["legacy_penalty"],
                         summary["protected_penalty"] + summary["actionable_penalty"])


class ProtectedPathTest(unittest.TestCase):
    def test_a_new_file_in_a_protected_directory_is_refused(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            source, candidate = Path(tmp) / "s", Path(tmp) / "c"
            for root in (source, candidate):
                (root / "evaluation" / "planning").mkdir(parents=True)
                (root / "evaluation" / "planning" / "scenario-a.json").write_text("{}")
            (candidate / "evaluation" / "planning" / "scenario-b.json").write_text("{}")
            self.assertIn("added protected file: evaluation/planning/scenario-b.json",
                          validate_candidate_integrity(source, candidate))


class RecordedVerdictTest(unittest.TestCase):
    def test_the_accepted_version_record_cannot_be_rewritten_by_a_candidate(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            source, candidate = Path(tmp) / "s", Path(tmp) / "c"
            for root in (source, candidate):
                (root / "reports").mkdir(parents=True)
                (root / "reports" / "versions.json").write_text('{"versions": []}')
            (candidate / "reports" / "versions.json").write_text(
                '{"versions": [{"id": "gen7-fake", "accepted": true}]}')
            violations = validate_candidate_integrity(source, candidate)
        self.assertIn("modified protected file: reports/versions.json", violations)

    def test_a_candidate_report_is_not_evidence_of_anything(self):
        # The verdict is computed from the tree and the baseline's own tools; a
        # report a candidate writes about itself is not an input. This pins the
        # shape of that rule: nothing in the evaluation path reads reports/ from the
        # candidate.
        source = (ROOT / "arm" / "self_development.py").read_text(encoding="utf-8")
        self.assertNotIn('candidate / "reports"', source)
        self.assertNotIn("candidate_root / 'reports'", source)


class LayerShapeTest(unittest.TestCase):
    def test_the_planning_layer_returns_tasks_with_targets(self):
        architecture = {"findings": [{"code": "large_module", "module": "arm.x",
                                      "severity": "medium", "evidence": "600 lines"}]}
        plan = build_development_plan(architecture, {"tasks_passed": 2, "tasks_total": 2})
        self.assertTrue(plan["tasks"])
        self.assertIn("target_finding", plan["tasks"][0])

    def test_the_memory_layer_indexes_a_tool_with_its_evidence(self):
        for attribute in ("load", "save", "find", "search", "promote"):
            self.assertTrue(hasattr(Library, attribute), f"Library missing {attribute}")

    def test_the_observability_layer_writes_a_line_per_attempt(self):
        for attribute in ("append", "read"):
            self.assertTrue(hasattr(AttemptLog, attribute), f"AttemptLog missing {attribute}")


if __name__ == "__main__":
    unittest.main()
