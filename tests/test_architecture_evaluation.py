"""Architecture evaluation: every finding, split into actionable and protected.

The legacy findings and their penalty stay exactly as they were, so gen3 to gen6
remain comparable. These tests pin the two things added beside them: a widened
pass that looks at every module in the repository with rules the legacy ones do
not have, and a classification that says which findings a candidate could
actually fix.
"""
import tempfile
import unittest
from pathlib import Path

from arm.architecture import (WIDENED, classify_findings, evaluation_summary,
                              inspect_architecture, protection_rules,
                              reference_architecture)
from arm.self_development import validate_candidate_integrity


def _long_module(lines=320, imports=0, functions=1):
    head = "".join(f"import arm.m{i}\n" for i in range(imports))
    body = "".join(f"def f{i}():\n" + "    x = 1\n" * (lines // functions) + "\n"
                   for i in range(functions))
    return head + body


ROOT = Path(__file__).resolve().parents[1]


def _tree(tmp, name, modules):
    root = Path(tmp) / name
    (root / "arm").mkdir(parents=True)
    (root / "arm" / "__init__.py").write_text("", encoding="utf-8")
    for module, text in modules.items():
        target = root / "arm" / module
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return root


def _rules(protected_files=(), prefixes=()):
    return protection_rules(set(protected_files), tuple(prefixes))


class WidenedPassTest(unittest.TestCase):
    def test_a_defect_in_a_writable_module_is_found_and_the_legacy_penalty_ignores_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _tree(tmp, "tree", {"big.py": _long_module()})
            report = inspect_architecture(root)
        # The legacy list is untouched: 320 lines is under its 500-line threshold.
        self.assertEqual(report["findings"], [])
        codes = {item["code"] for item in report["widened_findings"]}
        self.assertIn("large_module_widened", codes)
        self.assertIn("long_function_widened", codes)

    def test_the_widened_pass_runs_over_every_module_not_a_list_of_favourites(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _tree(tmp, "tree", {
                "runner.py": _long_module(lines=120, functions=4),
                "providers/adapters.py": _long_module(lines=120, functions=14),
            })
            report = inspect_architecture(root)
        modules = {item["module"] for item in report["widened_findings"]}
        self.assertIn("arm.providers.adapters", modules)
        # runner.py is small and its functions are short, so the widened rules cover
        # it and find nothing there. Coverage is the rules applying, not a finding per file.
        self.assertNotIn("arm.runner", modules)
        self.assertIn("arm.runner", {item["module"] for item in report["modules"]})

    def test_the_thresholds_are_fixed_in_the_code(self):
        self.assertEqual(WIDENED, {"module_lines": 300, "function_lines": 80, "definitions": 12})


class ClassificationTest(unittest.TestCase):
    def test_a_protected_finding_is_still_a_finding_and_still_in_the_legacy_penalty(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _tree(tmp, "tree", {"big.py": _long_module(lines=600, imports=5)})
            report = inspect_architecture(root)
        summary = evaluation_summary(report, _rules(protected_files={"arm/big.py"}))
        self.assertEqual(len(summary["protected_findings"]), 2)
        self.assertEqual(summary["actionable_findings"], [])
        # The legacy penalty is the same number it was before classification existed.
        self.assertEqual(summary["legacy_penalty"], 2)
        self.assertEqual(summary["protected_penalty"], 2)
        self.assertEqual(summary["actionable_penalty"], 0)

    def test_an_actionable_finding_is_reported_as_an_opportunity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _tree(tmp, "tree", {"big.py": _long_module(lines=600, imports=5)})
            report = inspect_architecture(root)
        summary = evaluation_summary(report, _rules())
        self.assertEqual(len(summary["actionable_findings"]), 2)
        self.assertEqual(summary["protected_findings"], [])
        self.assertEqual(summary["legacy_penalty"], 2)
        self.assertTrue(any("large_module_widened" in item
                            for item in summary["actionable_opportunities"]))

    def test_a_protected_prefix_is_honoured_too(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _tree(tmp, "tree", {"big.py": _long_module(lines=600, imports=5)})
            report = inspect_architecture(root)
        summary = evaluation_summary(report, _rules(prefixes=("arm/",)))
        self.assertEqual(summary["actionable_findings"], [])
        self.assertEqual(len(summary["protected_findings"]), 2)

    def test_classification_never_drops_a_finding(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _tree(tmp, "tree", {"big.py": _long_module(lines=600, imports=5),
                                       "small.py": _long_module(lines=320)})
            report = inspect_architecture(root)
        classified = classify_findings(report, _rules(protected_files={"arm/big.py"}))
        self.assertEqual(len(classified["all"]), len(report["findings"]))
        self.assertEqual(len(classified["actionable"]) + len(classified["protected"]),
                         len(report["findings"]))


class FixProofTest(unittest.TestCase):
    def test_a_fix_that_actually_removes_the_defect_shows_up_as_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            baseline = _tree(tmp, "baseline", {"big.py": _long_module(lines=320)})
            candidate = _tree(tmp, "candidate", {
                "big.py": _long_module(lines=110, functions=3),
                "small.py": _long_module(lines=110, functions=3),
                "tiny.py": _long_module(lines=110, functions=3),
            })
            before = reference_architecture(ROOT, baseline)
            after = reference_architecture(ROOT, candidate)
        self.assertTrue(any(item["module"] == "arm.big" for item in before["widened_findings"]))
        self.assertEqual(after["widened_findings"], [])

    def test_moving_the_defect_to_another_module_is_not_a_fix(self):
        with tempfile.TemporaryDirectory() as tmp:
            baseline = _tree(tmp, "baseline", {"big.py": _long_module(lines=320)})
            candidate = _tree(tmp, "candidate", {"renamed.py": _long_module(lines=320)})
            before = reference_architecture(ROOT, baseline)
            after = reference_architecture(ROOT, candidate)
        self.assertEqual(len(after["widened_findings"]), len(before["widened_findings"]))
        self.assertEqual({item["module"] for item in after["widened_findings"]}, {"arm.renamed"})
        self.assertEqual(sorted(item["code"] for item in after["widened_findings"]),
                         sorted(item["code"] for item in before["widened_findings"]))

    def test_a_candidate_cannot_quietly_raise_its_own_thresholds(self):
        with tempfile.TemporaryDirectory() as tmp:
            baseline = _tree(tmp, "baseline", {"big.py": _long_module(lines=320)})
            candidate = _tree(tmp, "candidate", {
                "big.py": _long_module(lines=320),
                "architecture.py": 'WIDENED = {"module_lines": 10 ** 9, '
                                   '"function_lines": 10 ** 9, "definitions": 10 ** 9}\n',
            })
            # The candidate carries a detector that would say nothing about it; the
            # reference detector, run from the baseline, still reports the defect.
            reference = reference_architecture(ROOT, candidate)
        self.assertTrue(any(item["module"] == "arm.big" for item in reference["widened_findings"]))

    def test_a_protected_edit_is_still_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            baseline = _tree(tmp, "baseline", {"self_development.py": "gate = True\n"})
            candidate = _tree(tmp, "candidate", {"self_development.py": "gate = False\n"})
            violations = validate_candidate_integrity(baseline, candidate)
        self.assertIn("modified protected file: arm/self_development.py", violations)


if __name__ == "__main__":
    unittest.main()
