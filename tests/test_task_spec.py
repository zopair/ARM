import json
import unittest
from pathlib import Path

from arm.task import Task, TaskSpecError
from tests.helpers import REPO, make_root


class TaskSpecTests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()
        self.task_dir = self.root / "tasks"

    def write(self, name, payload):
        path = self.task_dir / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def base(self):
        return json.loads((self.task_dir / "001-dedupe-supplier-emails.task.json").read_text(encoding="utf-8"))

    def test_example_task_loads_with_acceptance(self):
        task = Task.load(self.task_dir / "001-dedupe-supplier-emails.task.json")
        self.assertEqual(task.id, "001-dedupe-supplier-emails")
        self.assertGreaterEqual(len(task.success), 3)
        self.assertEqual(task.input_path, "fixtures/suppliers.txt")

    def test_missing_acceptance_is_refused(self):
        payload = self.base()
        payload.pop("acceptance")
        with self.assertRaises(TaskSpecError) as caught:
            Task.load(self.write("bad.task.json", payload))
        self.assertIn("acceptance", str(caught.exception))

    def test_empty_success_list_is_refused(self):
        payload = self.base()
        payload["acceptance"]["success"] = []
        with self.assertRaises(TaskSpecError) as caught:
            Task.load(self.write("bad2.task.json", payload))
        self.assertIn("success", str(caught.exception))

    def test_missing_output_path_is_refused(self):
        payload = self.base()
        payload["acceptance"]["output"] = {"format": "text/plain"}
        with self.assertRaises(TaskSpecError) as caught:
            Task.load(self.write("bad3.task.json", payload))
        self.assertIn("output", str(caught.exception))

    def test_missing_need_is_refused(self):
        payload = self.base()
        payload.pop("need")
        with self.assertRaises(TaskSpecError):
            Task.load(self.write("bad4.task.json", payload))

    def test_broken_json_is_refused(self):
        path = self.task_dir / "broken.task.json"
        path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(TaskSpecError):
            Task.load(path)


if __name__ == "__main__":
    unittest.main()
