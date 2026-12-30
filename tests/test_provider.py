import socket
import unittest

from arm.providers import DryRunProvider, ProviderError
from arm.task import Task
from tests.helpers import make_root


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()
        self.task = Task.load(self.root / "tasks" / "001-dedupe-supplier-emails.task.json")
        self.provider = DryRunProvider()

    def test_plan_states_acceptance_before_work(self):
        plan = self.provider.plan(self.task)
        self.assertIn("acceptance", plan)
        self.assertEqual(plan["acceptance"]["input"]["path"], "fixtures/suppliers.txt")
        self.assertTrue(plan["steps"])
        self.assertEqual(plan["steps"][0], "state the acceptance criteria (input, exact output, success conditions)")

    def test_dry_run_makes_no_network_calls(self):
        original = socket.socket

        def blocked(*args, **kwargs):
            raise AssertionError("the dry-run provider opened a socket")

        socket.socket = blocked
        try:
            self.provider.plan(self.task)
            build = self.provider.build(self.task.need)
        finally:
            socket.socket = original
        self.assertIn("def run(", build.code)
        self.assertEqual(build.entry, "run")

    def test_unknown_capability_fails_loudly(self):
        with self.assertRaises(ProviderError):
            self.provider.build({"capability": "ocr a scanned arabic lease", "keywords": ["ocr"]})


if __name__ == "__main__":
    unittest.main()
