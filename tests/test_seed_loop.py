"""The seed example: the loop runs end to end, then the tool is reused."""

import json
import os
import subprocess
import sys
import unittest

from arm.library import Library
from arm.runner import run_all, run_task
from tests.helpers import REPO, OfflineSearch, make_root

TASK_ONE = "tasks/001-dedupe-supplier-emails.task.json"
TASK_TWO = "tasks/002-dedupe-visited-urls.task.json"


class SeedLoopTests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()

    def steps(self, task_id):
        path = self.root / "logs" / "attempts.jsonl"
        records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [record["step"] for record in records if record["task"] == task_id]

    def records(self, task_id, step):
        path = self.root / "logs" / "attempts.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [row for row in rows if row["task"] == task_id and row["step"] == step]

    def test_first_task_builds_tests_logs_and_promotes(self):
        result = run_task(self.root / TASK_ONE, root=self.root, source_search=OfflineSearch())

        self.assertEqual(result["status"], "done")
        self.assertEqual(result["source"], "built")
        self.assertEqual(result["tool"], "dedupe_lines")

        steps = self.steps("001-dedupe-supplier-emails")
        for step in ("plan", "library_lookup", "source_search", "build", "test", "promote", "run"):
            self.assertIn(step, steps)
        self.assertLess(steps.index("plan"), steps.index("library_lookup"))
        self.assertLess(steps.index("build"), steps.index("promote"))
        self.assertLess(steps.index("test"), steps.index("promote"))

        entry = Library(self.root).find("dedupe_lines")
        self.assertIsNotNone(entry)
        self.assertEqual(entry["test_status"], "passed")
        self.assertIn("keywords", entry)
        self.assertIn("urls", entry["keywords"])

        produced = (self.root / result["output"]).read_text(encoding="utf-8")
        expected = (self.root / "fixtures" / "suppliers.expected.txt").read_text(encoding="utf-8")
        self.assertEqual(produced, expected)

    def test_second_task_reuses_the_promoted_tool_without_building(self):
        run_task(self.root / TASK_ONE, root=self.root, source_search=OfflineSearch())
        tool_file = self.root / "library" / "tools" / "dedupe_lines.py"
        code_before = tool_file.read_text(encoding="utf-8")

        result = run_task(self.root / TASK_TWO, root=self.root, source_search=OfflineSearch())

        self.assertEqual(result["source"], "library")
        self.assertEqual(result["tool"], "dedupe_lines")
        steps = self.steps("002-dedupe-visited-urls")
        self.assertIn("reuse", steps)
        self.assertNotIn("build", steps)
        self.assertNotIn("promote", steps)

        self.assertEqual(tool_file.read_text(encoding="utf-8"), code_before)
        self.assertEqual(len(Library(self.root).entries()), 1)
        self.assertEqual(Library(self.root).find("dedupe_lines")["reuse_count"], 1)

        produced = (self.root / result["output"]).read_text(encoding="utf-8")
        expected = (self.root / "fixtures" / "visited_urls.expected.txt").read_text(encoding="utf-8")
        self.assertEqual(produced, expected)

    def test_the_two_tasks_use_different_parameters(self):
        first = run_task(self.root / TASK_ONE, root=self.root, source_search=OfflineSearch())
        second = run_task(self.root / TASK_TWO, root=self.root, source_search=OfflineSearch())
        self.assertNotEqual(first["output"], second["output"])
        first_meta = first["meta"]
        second_meta = second["meta"]
        self.assertEqual(first_meta.get("removed"), 4)
        self.assertEqual(second_meta.get("removed"), 2)

    def test_entry_point_runs_a_task_end_to_end(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(self.root)
        env["ARM_OFFLINE"] = "1"
        completed = subprocess.run(
            [sys.executable, "-m", "arm", "--root", str(self.root), "run", TASK_ONE],
            cwd=self.root, env=env, capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("dedupe_lines", completed.stdout)
        self.assertTrue((self.root / "library" / "tools" / "dedupe_lines.py").exists())

    def test_run_all_builds_once_then_reuses(self):
        results = run_all(self.root / "tasks", root=self.root, source_search=OfflineSearch())
        self.assertEqual([item["status"] for item in results], ["done", "done"])
        self.assertEqual(results[0]["source"], "built")
        self.assertEqual(results[1]["source"], "library")


if __name__ == "__main__":
    unittest.main()
