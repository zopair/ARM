"""The attempt log is called by the runner, so it is tested through the runner.

A unit test of `AttemptLog.append` proves the class works when called the way the
test calls it. It says nothing about whether the runner's calls still fit, and that
is exactly what broke: an agent changed `append`'s signature, every unit test stayed
green, and the first benchmark task died with
`AttemptLog.append() got an unexpected keyword argument 'provider'`.

These tests run a real task through the entry point and read the log the runner
wrote, so a signature change that no caller supports fails here.
"""
import json
import tempfile
import unittest
from pathlib import Path

from arm.logs import AttemptLog
from arm.providers.dry_run import DryRunProvider
from arm.runner import run_task

ROOT = Path(__file__).resolve().parents[1]
TASKS = sorted((ROOT / "tasks").glob("*.task.json"))


class CallSiteContractTest(unittest.TestCase):
    def test_every_keyword_the_runner_passes_is_one_the_log_accepts(self):
        """Static guard for the exact break that happened: a caller keyword the
        signature no longer has. It reads the real call sites, not a copy of them."""
        import ast
        import inspect

        from arm import runner_entry, run_state

        signature = inspect.signature(AttemptLog.append)
        parameters = set(signature.parameters)
        accepts_any = any(item.kind is inspect.Parameter.VAR_KEYWORD
                          for item in signature.parameters.values())
        seen = set()
        for module in (runner_entry, run_state):
            tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "append"):
                    seen |= {keyword.arg for keyword in node.keywords if keyword.arg}
        self.assertTrue(seen, "no append call sites found; the guard would be vacuous")
        if not accepts_any:
            self.assertEqual(sorted(seen - parameters), [],
                             "the runner passes a field the log does not accept")


class RunnerCallPathTest(unittest.TestCase):
    def test_a_real_task_writes_a_log_the_runner_can_read_back(self):
        self.assertTrue(TASKS, "the seed tasks are missing")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("arm", "tasks", "fixtures"):
                source = ROOT / name
                if source.exists():
                    (root / name).symlink_to(source)
            (root / "library").mkdir()
            run_task(TASKS[0], root=root, provider=DryRunProvider())
            lines = AttemptLog(root).read()
        self.assertTrue(lines)
        plan = next(line for line in lines if line.get("step") == "plan")
        # The field that broke: the runner passes provider= and the log must keep it.
        self.assertIn("provider", plan)
        self.assertEqual(plan["provider"], "dry-run")
        self.assertIn("steps", plan)

    def test_every_field_the_runner_passes_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = AttemptLog(Path(tmp))
            record = log.append("task-1", "plan", provider="dry-run", steps=[1, 2],
                                acceptance={"a": 1})
            again = AttemptLog(Path(tmp)).read()[-1]
        self.assertEqual(record["provider"], "dry-run")
        self.assertEqual(again["provider"], "dry-run")
        self.assertEqual(again["steps"], [1, 2])
        self.assertEqual(again["acceptance"], {"a": 1})

    def test_the_log_refuses_to_invent_a_field_it_was_not_given(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = AttemptLog(Path(tmp)).append("task-1", "plan", provider="dry-run")
        self.assertNotIn("acceptance", record)

    def test_a_positional_signature_break_is_caught_by_the_runner_path(self):
        # If append's first two parameters ever stop being (task_id, step), this call
        # shape — the one the runner uses — must fail loudly rather than silently
        # write a record with the fields in the wrong place.
        with tempfile.TemporaryDirectory() as tmp:
            log = AttemptLog(Path(tmp))
            log.append("task-1", "plan", provider="dry-run")
            line = json.loads((Path(tmp) / "logs" / "attempts.jsonl").read_text().splitlines()[-1])
        self.assertEqual(line["task"], "task-1")
        self.assertEqual(line["step"], "plan")


if __name__ == "__main__":
    unittest.main()
