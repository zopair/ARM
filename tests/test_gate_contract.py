"""What a promotion gate promises its caller.

A gate reports a verdict. It does not raise because a path was wrong, because the
caller may be an executor running several gates at once, and one bad path must not
cancel the others or leave the run with no verdict at all.

This file was written from a real failure: an agent-built parallel gate runner passed
a bare relative name to `ruff_gate`, `_readable_copy` raised FileNotFoundError, and the
worker thread's exception cancelled the whole batch, so no gate reported anything.
"""
import tempfile
import unittest
from pathlib import Path

from arm.gates import Gate, bandit_gate, ruff_gate

GOOD = "def add(a, b):\n    return a + b\n"
UNTIDY = "import os\ndef add( a,b ):\n  return a+b\n"


class MissingToolTest(unittest.TestCase):
    def test_a_missing_tool_is_a_failed_gate_and_not_an_exception(self):
        with tempfile.TemporaryDirectory() as tmp:
            gate = ruff_gate(Path(tmp) / "tool.py")
        self.assertIsInstance(gate, Gate)
        self.assertFalse(gate.passed)
        self.assertIn("tool.py", gate.detail)

    def test_a_relative_name_that_does_not_exist_is_reported_the_same_way(self):
        gate = ruff_gate("tool.py")
        self.assertFalse(gate.passed)
        self.assertIn("tool.py", gate.detail)

    def test_bandit_reports_a_missing_tool_the_same_way(self):
        with tempfile.TemporaryDirectory() as tmp:
            gate = bandit_gate(Path(tmp) / "tool.py")
        self.assertFalse(gate.passed)
        self.assertIn("tool.py", gate.detail)


class VerdictTest(unittest.TestCase):
    def test_a_clean_tool_passes_both_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tool.py"
            path.write_text(GOOD)
            ruff = ruff_gate(path)
            bandit = bandit_gate(path)
        self.assertTrue(ruff.passed, ruff.output)
        self.assertTrue(bandit.passed, bandit.output)

    def test_an_untidy_tool_fails_the_ruff_gate_with_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tool.py"
            path.write_text(UNTIDY)
            gate = ruff_gate(path)
        self.assertFalse(gate.passed)
        self.assertTrue(gate.output.strip())


class BatchTest(unittest.TestCase):
    def test_one_missing_path_does_not_cancel_the_other_gates(self):
        """The failure the candidate hit: a batch where one path is wrong."""
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "good.py"
            good.write_text(GOOD)
            paths = [good, Path(tmp) / "missing.py", good]
            results = [ruff_gate(path) for path in paths]
        self.assertEqual([gate.passed for gate in results], [True, False, True])
        self.assertTrue(all(isinstance(gate, Gate) for gate in results))


if __name__ == "__main__":
    unittest.main()
