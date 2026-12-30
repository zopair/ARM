"""Tests for the local provider/module coupling audit tool."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from arm.agent_tools import provider_dependency_audit

REPO = Path(__file__).resolve().parents[1]


def write_tree(root: Path, files: dict) -> Path:
    (root / "arm").mkdir(parents=True, exist_ok=True)
    for name, source in files.items():
        (root / "arm" / name).write_text(source, encoding="utf-8")
    return root


def imports(*names: str) -> str:
    return "".join(f"from arm.{name} import value\n" for name in names)


class ProviderDependencyAuditTests(unittest.TestCase):
    def test_flags_over_budget_module_and_passes_after_dependency_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_tree(root, {
                "__init__.py": "",
                "big.py": imports("m0", "m1", "m2", "m3"),
                "m0.py": "value = 0\n",
                "m1.py": "value = 1\n",
                "m2.py": "value = 2\n",
                "m3.py": "value = 3\n",
            })
            before = provider_dependency_audit.audit_tree(root, ["arm.big"])
            self.assertFalse(before["passed"])
            self.assertEqual(before["violations"], ["arm.big"])
            row = before["modules"][0]
            self.assertEqual(row["count"], 4)
            self.assertFalse(row["within_budget"])
            self.assertEqual(row["internal_imports"],
                             ["arm.m0", "arm.m1", "arm.m2", "arm.m3"])

            (root / "arm" / "big.py").write_text(imports("m0", "m1"), encoding="utf-8")
            after = provider_dependency_audit.audit_tree(root, ["arm.big"])
            self.assertTrue(after["passed"])
            self.assertEqual(after["violations"], [])
            self.assertEqual(after["modules"][0]["count"], 2)
            self.assertTrue(after["modules"][0]["within_budget"])

    def test_missing_module_is_a_violation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = write_tree(Path(directory), {"__init__.py": "", "a.py": "value = 1\n"})
            result = provider_dependency_audit.audit_tree(root, ["arm.nope"])
            self.assertFalse(result["passed"])
            self.assertEqual(result["violations"], ["arm.nope"])
            self.assertTrue(result["modules"][0]["missing"])

    def test_custom_budget_flags_module_below_the_architecture_threshold(self):
        with tempfile.TemporaryDirectory() as directory:
            root = write_tree(Path(directory), {
                "__init__.py": "",
                "a.py": imports("m0", "m1"),
                "m0.py": "value = 0\n",
                "m1.py": "value = 1\n",
            })
            self.assertTrue(provider_dependency_audit.audit_tree(root, ["arm.a"])["passed"])
            strict = provider_dependency_audit.audit_tree(root, ["arm.a"], max_imports=1)
            self.assertFalse(strict["passed"])
            self.assertEqual(strict["violations"], ["arm.a"])

    def test_baseline_comparison_reports_resolved_and_introduced_findings(self):
        with tempfile.TemporaryDirectory() as directory:
            base = write_tree(Path(directory) / "base", {
                "__init__.py": "",
                "big.py": imports("m0", "m1", "m2", "m3"),
                "m0.py": "value = 0\n",
                "m1.py": "value = 1\n",
                "m2.py": "value = 2\n",
                "m3.py": "value = 3\n",
            })
            clean = write_tree(Path(directory) / "clean", {
                "__init__.py": "",
                "big.py": imports("m0", "m1"),
                "m0.py": "value = 0\n",
                "m1.py": "value = 1\n",
            })
            resolved = provider_dependency_audit.audit_tree(
                clean, ["arm.big"], baseline_root=base)
            self.assertTrue(resolved["passed"])
            self.assertTrue(resolved["no_worse"])
            self.assertIn("high_fan_out:arm.big", resolved["baseline_findings"])
            self.assertIn("high_fan_out:arm.big", resolved["resolved_findings"])
            self.assertEqual(resolved["introduced_findings"], [])
            self.assertFalse(resolved["baseline_modules"][0]["within_budget"])

            worse = write_tree(Path(directory) / "worse", {
                "__init__.py": "",
                "big.py": imports("m0", "m1"),
                "m0.py": "value = 0\n",
                "m1.py": "value = 1\n",
                "other.py": imports("m0", "m1", "m2", "m3"),
                "m2.py": "value = 2\n",
                "m3.py": "value = 3\n",
            })
            introduced = provider_dependency_audit.audit_tree(
                worse, ["arm.big"], baseline_root=base)
            self.assertTrue(introduced["passed"])
            self.assertFalse(introduced["no_worse"])
            self.assertIn("high_fan_out:arm.other", introduced["introduced_findings"])

    def test_main_returns_failure_for_violation_and_success_when_clean(self):
        with tempfile.TemporaryDirectory() as directory:
            root = write_tree(Path(directory), {
                "__init__.py": "",
                "big.py": imports("m0", "m1", "m2", "m3"),
                "m0.py": "value = 0\n",
                "m1.py": "value = 1\n",
                "m2.py": "value = 2\n",
                "m3.py": "value = 3\n",
            })
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = provider_dependency_audit.main([str(root), "--module", "arm.big"])
            self.assertEqual(status, 1)
            payload = json.loads(output.getvalue())
            self.assertIn("arm.big", payload["violations"])

            (root / "arm" / "big.py").write_text(imports("m0"), encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = provider_dependency_audit.main([str(root), "--module", "arm.big"])
            self.assertEqual(status, 0)
            self.assertTrue(json.loads(output.getvalue())["passed"])

    def test_actual_provider_split_stays_within_coupling_budget(self):
        modules = ["arm.providers.registry_provider",
                   "arm.providers.rotation_call",
                   "arm.providers.tool_requests"]
        result = provider_dependency_audit.audit_tree(REPO, modules)
        self.assertTrue(result["passed"], result)
        for row in result["modules"]:
            self.assertLessEqual(row["count"], 3, row)
        by_name = {row["module"]: row for row in result["modules"]}
        self.assertEqual(
            by_name["arm.providers.registry_provider"]["internal_imports"],
            ["arm.providers", "arm.providers.rotation_call",
             "arm.providers.tool_requests"],
        )


if __name__ == "__main__":
    unittest.main()
