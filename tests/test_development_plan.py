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
