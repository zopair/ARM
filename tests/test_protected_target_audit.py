"""Tests for protection-boundary auditing and protection-aware planning."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from arm.agent_tools import protected_target_audit as audit
from arm.development_plan import build_development_plan


def write_rules(root: Path) -> None:
    (root / "arm").mkdir(parents=True, exist_ok=True)
    (root / "arm" / "self_development.py").write_text(
        "PROTECTED_FILES = {'arm/cli.py', 'arm/self_development.py'}\n"
        "PROTECTED_EVIDENCE = {'reports/versions.json'}\n"
        "PROTECTED_PREFIXES = ('tests/', '.github/workflows/', 'fixtures/')\n"
        "PROTECTED_TASK_DIR = 'tasks/'\n",
        encoding="utf-8",
    )


class ProtectedTargetAuditTests(unittest.TestCase):
    def test_loads_protection_rules_without_importing_self_development(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_rules(root)

            rules = audit.load_protection_rules(root)

            self.assertTrue(rules["loaded"])
            self.assertIn("arm/cli.py", rules["protected_files"])
            self.assertIn("reports/versions.json", rules["protected_evidence"])
            self.assertTrue(audit.is_protected_path("arm/cli.py", rules))
            self.assertTrue(audit.is_protected_path("tests/test_x.py", rules))
            self.assertTrue(audit.is_protected_path("tasks/001-seed.task.json", rules))
            self.assertFalse(audit.is_protected_path("tasks/trials/001.task.json", rules))
            self.assertFalse(audit.is_protected_path("arm/runner.py", rules))

    def test_classifies_findings_against_architecture_paths_and_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_rules(root)
            rules = audit.load_protection_rules(root)
            architecture = {
                "modules": [
                    {"module": "arm.cli", "path": "arm/cli.py"},
                    {"module": "arm.runner", "path": "arm/runner.py"},
                ],
                "findings": [
                    {"code": "high_fan_out", "module": "arm.cli", "severity": "medium"},
                    {"code": "large_module", "module": "arm.runner", "severity": "medium"},
                    {"code": "large_module", "module": "arm.cli", "severity": "medium"},
                ],
            }

            rows = audit.classify_findings(architecture, rules)

            self.assertEqual(rows[0]["action"], "blocked")
            self.assertEqual(rows[0]["protected_paths"], ["arm/cli.py"])
            self.assertIn("arm/cli.py", rows[0]["reason"])
            self.assertEqual(rows[1]["action"], "actionable")
            self.assertEqual(rows[1]["protected_paths"], [])
            # A finding without module metadata still resolves arm.cli to its file.
            self.assertEqual(rows[2]["action"], "blocked")

    def test_audit_tree_and_cli_report_blocked_and_actionable_findings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_rules(root)
            (root / "arm" / "__init__.py").write_text("", encoding="utf-8")
            (root / "arm" / "cli.py").write_text(
                "from arm.m1 import value\n"
                "from arm.m2 import value as other\n"
                "from arm.m3 import value as third\n"
                "from arm.m4 import value as fourth\n",
                encoding="utf-8",
            )
            (root / "arm" / "runner.py").write_text("VALUE = 1\n", encoding="utf-8")

            result = audit.audit_tree(root)

            self.assertTrue(result["rules_loaded"])
            self.assertIn("high_fan_out:arm.cli", result["blocked"])
            self.assertEqual(result["actionable"], [])

            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = audit.main([str(root)])
            self.assertEqual(status, 1)
            payload = json.loads(output.getvalue())
            self.assertEqual(payload["blocked"], ["high_fan_out:arm.cli"])

    def test_missing_or_broken_rules_fail_open_without_crashing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            missing = audit.load_protection_rules(root)
            self.assertFalse(missing["loaded"])
            self.assertFalse(audit.is_protected_path("arm/cli.py", missing))

            (root / "arm").mkdir(parents=True, exist_ok=True)
            (root / "arm" / "self_development.py").write_text(
                "def broken(:\n", encoding="utf-8")
            broken = audit.load_protection_rules(root)
            self.assertFalse(broken["loaded"])
            self.assertFalse(audit.is_protected_path("arm/cli.py", broken))

            plan = build_development_plan(
                {"findings": [{"code": "high_fan_out", "module": "arm.cli",
                               "severity": "medium"}]},
                {},
                root=root,
            )
            self.assertEqual(plan["tasks"][0]["status"], "pending")
            self.assertEqual(plan["tasks"][0]["target_finding"]["id"],
                             "high_fan_out:arm.cli")

            rows = audit.classify_findings(
                {"findings": ["malformed", {"module": "arm.runner"}]}, broken)
            self.assertEqual(len(rows), 1)
            self.assertIsNone(rows[0]["id"])
            self.assertEqual(rows[0]["action"], "actionable")

    def test_planner_cancels_protected_findings_and_keeps_actionable_work_first(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_rules(root)
            plan = build_development_plan(
                {
                    "findings": [
                        {"code": "high_fan_out", "module": "arm.cli",
                         "severity": "medium", "evidence": "13 internal imports"},
                        {"code": "large_module", "module": "arm.runner",
                         "severity": "medium", "evidence": "600 source lines"},
                    ]
                },
                {"tasks_passed": 2, "tasks_total": 2, "architecture_penalty": 3,
                 "median_duration_ms": 1.0},
                root=root,
            )

            first, second, tooling = plan["tasks"]
            self.assertEqual(first["target_finding"]["id"], "large_module:arm.runner")
            self.assertEqual(first["status"], "pending")
            self.assertEqual(second["target_finding"]["id"], "high_fan_out:arm.cli")
            self.assertEqual(second["status"], "cancelled")
            self.assertIn("protected path", second["evidence"][0])
            self.assertIn("arm/cli.py", second["evidence"][0])
            self.assertEqual(tooling["id"], "CAP-001")
            self.assertEqual(tooling["dependencies"], [first["id"]])
            self.assertEqual(tooling["priority"], "low")

    def test_planner_with_only_protected_findings_does_not_depend_on_a_cancelled_task(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_rules(root)
            plan = build_development_plan(
                {
                    "findings": [
                        {"code": "large_module", "module": "arm.self_development",
                         "severity": "medium", "evidence": "546 source lines"},
                    ]
                },
                {},
                root=root,
            )

            first, tooling = plan["tasks"]
            self.assertEqual(first["status"], "cancelled")
            self.assertIn("arm/self_development.py", first["evidence"][0])
            self.assertEqual(tooling["id"], "CAP-001")
            self.assertEqual(tooling["dependencies"], [])
            self.assertEqual(tooling["priority"], "medium")


if __name__ == "__main__":
    unittest.main()
