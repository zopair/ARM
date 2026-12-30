import tempfile
import unittest
from pathlib import Path
from arm.development_plan import build_development_plan, write_development_plan

class DevelopmentPlanTests(unittest.TestCase):
    def test_findings_become_prioritized_tasks(self):
        plan = build_development_plan(
            {"findings": [{"code": "large_module", "module": "arm.runner",
                           "severity": "high", "evidence": "628 lines"}]},
            {"tasks_passed": 2, "tasks_total": 2})
        self.assertEqual(plan["tasks"][0]["id"], "ARCH-001")
        self.assertEqual(plan["tasks"][0]["priority"], "high")
        self.assertTrue(plan["tasks"][0]["acceptance_criteria"])
        self.assertTrue(any(task["id"] == "CAP-001" for task in plan["tasks"]))

    def test_structural_finding_is_prioritized_and_named_before_tooling(self):
        plan = build_development_plan(
            {"findings": [
                {"code": "high_fan_out", "module": "arm.cli",
                 "severity": "medium", "evidence": "10 internal imports"},
                {"code": "large_module", "module": "arm.runner",
                 "severity": "medium", "evidence": "629 source lines"},
            ]},
            {"tasks_passed": 2, "tasks_total": 2},
        )
        first, second, tooling = plan["tasks"]
        self.assertEqual(first["target_finding"]["id"], "large_module:arm.runner")
        self.assertEqual(first["priority"], "high")
        self.assertIn(
            "Remove the named finding large_module:arm.runner from the candidate architecture report.",
            first["acceptance_criteria"],
        )
        self.assertEqual(second["target_finding"]["id"], "high_fan_out:arm.cli")
        self.assertEqual(tooling["priority"], "low")
        self.assertEqual(tooling["dependencies"], [first["id"]])
        # The owner's decision: the seed list is evidence, not an assignment. The
        # instructions must still state the structural requirement and the proof
        # it needs, and must not impose an order on the agent's own plan.
        self.assertTrue(any("You decide which defect to fix" in item
                            for item in plan["agent_instructions"]))
        self.assertTrue(any("named finding disappears" in item
                            for item in plan["agent_instructions"]))
        self.assertFalse(any("First select the highest-priority" in item
                             for item in plan["agent_instructions"]))

    def test_empty_findings_create_discovery_task(self):
        plan = build_development_plan({"findings": []}, {})
        self.assertEqual(plan["tasks"][0]["id"], "DISC-001")

    def test_plan_is_written_inside_candidate_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            path = write_development_plan(directory, {"schema_version": 1, "tasks": []})
            self.assertEqual(path.relative_to(Path(directory)).as_posix(), "development/plan.json")
            self.assertTrue(path.read_text(encoding="utf-8").endswith("\n"))

if __name__ == "__main__":
    unittest.main()
