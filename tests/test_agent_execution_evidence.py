import json
import tempfile
import unittest
from pathlib import Path

from arm.self_development import _inspect_agent_execution


class AgentExecutionEvidenceTests(unittest.TestCase):
    def test_requires_self_authored_plan_completed_task_tool_and_new_test(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            baseline = root / "baseline"
            candidate = root / "candidate"
            (baseline / "tests").mkdir(parents=True)
            (baseline / "tests" / "test_existing.py").write_text("import unittest\n")
            (candidate / "tests").mkdir(parents=True)
            (candidate / "tests" / "test_existing.py").write_text("import unittest\n")
            (candidate / "tests" / "test_agent_tool.py").write_text(
                "import unittest\n"
                "from arm.agent_tools import inspector\n\n"
                "class InspectorTests(unittest.TestCase):\n"
                "    def test_run_returns_true(self):\n"
                "        self.assertTrue(inspector.run())\n")
            (candidate / "arm" / "agent_tools").mkdir(parents=True)
            (candidate / "arm" / "agent_tools" / "inspector.py").write_text(
                "def run():\n    return True\n")
            seed = {"tasks": [{"id": "T-1", "status": "pending"}]}
            plan = {"tasks": [{"id": "T-1", "status": "completed",
                               "evidence": ["arm/agent_tools/inspector.py",
                                            "tests/test_agent_tool.py ran and passed"]}]}
            plan_path = candidate / "development" / "plan.json"
            plan_path.parent.mkdir(parents=True)
            plan_path.write_text(json.dumps(plan), encoding="utf-8")

            result = _inspect_agent_execution(candidate, baseline, seed)

            self.assertTrue(result["passed"])
            self.assertEqual(result["created_tools"], ["arm/agent_tools/inspector.py"])
            self.assertEqual(result["new_test_files"], ["tests/test_agent_tool.py"])

    def test_rejects_seed_plan_without_agent_created_tool_and_test(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            baseline, candidate = root / "baseline", root / "candidate"
            (baseline / "tests").mkdir(parents=True)
            (baseline / "tests" / "test_existing.py").write_text("import unittest\n")
            (candidate / "tests").mkdir(parents=True)
            (candidate / "tests" / "test_existing.py").write_text("import unittest\n")
            seed = {"tasks": [{"id": "T-1", "status": "pending"}]}
            plan_path = candidate / "development" / "plan.json"
            plan_path.parent.mkdir(parents=True)
            plan_path.write_text(json.dumps(seed), encoding="utf-8")

            result = _inspect_agent_execution(candidate, baseline, seed)

            self.assertFalse(result["passed"])


if __name__ == "__main__":
    unittest.main()
