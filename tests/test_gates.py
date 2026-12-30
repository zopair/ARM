"""The promotion gates: order, partial pass, smoke mode, fail closed.

The tests that need the real ruff and bandit skip when they are not installed,
so a checkout without the dev dependencies still runs the rest of the suite.
The promotion path itself never skips: a missing gate tool fails closed.
"""

import tempfile
import unittest

from arm import gates
from arm.gates import Gate
from tests.helpers import make_root

CLEAN = '''def run(text, params=None):
    return {"output": text.upper()}
'''

UNUSED = '''def run(text, params=None):
    unused = 1
    return {"output": text.upper()}
'''

SHELL = '''import subprocess


def run(text, params=None):
    subprocess.run(["echo", "hi"])
    return {"output": text.upper()}
'''


def have(tool):
    with tempfile.TemporaryDirectory(prefix="arm-gate-test-") as cache:
        code, _ = gates._run(gates._resolve(tool) + ["--version"], cache)
    return code == 0


HAS_RUFF = have("ruff")
HAS_BANDIT = have("bandit")


class GateTests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()
        self.tools = self.root / "library" / "tools"
        self.tools.mkdir(parents=True, exist_ok=True)

    def write(self, name, code):
        path = self.tools / name
        path.write_text(code, encoding="utf-8")
        path.chmod(0o644)
        return path

    def gates_for(self, path, expected="HELLO\n", exact=True, tools=None):
        return gates.run_gates(tool_path=path, entry="run", params={}, input_text="hello\n",
                               expected_text=expected, timeout=20, tools=tools, exact=exact)

    @unittest.skipUnless(HAS_RUFF and HAS_BANDIT, "ruff and bandit are not installed")
    def test_clean_tool_passes_every_gate(self):
        result = self.gates_for(self.write("clean.py", CLEAN))
        self.assertTrue(result["passed"], result["output"])
        self.assertEqual(result["failed"], [])
        self.assertEqual([gate["gate"] for gate in result["gates"]], ["ruff", "bandit", "test"])

    @unittest.skipUnless(HAS_RUFF, "ruff is not installed")
    def test_unused_variable_fails_the_ruff_gate(self):
        result = self.gates_for(self.write("unused.py", UNUSED))
        self.assertFalse(result["passed"])
        self.assertIn("ruff", result["failed"])
        self.assertIn("F841", result["output"])

    @unittest.skipUnless(HAS_BANDIT, "bandit is not installed")
    def test_subprocess_fails_the_bandit_gate(self):
        result = self.gates_for(self.write("shell.py", SHELL))
        self.assertFalse(result["passed"])
        self.assertIn("bandit", result["failed"])
        self.assertIn("subprocess", result["output"].lower())

    def test_a_partial_pass_is_a_failure(self):
        path = self.write("clean2.py", CLEAN)
        tools = {"ruff": lambda p: Gate("ruff", True),
                 "bandit": lambda p: Gate("bandit", False, "B603 subprocess call", "bandit -q")}
        result = self.gates_for(path, tools=tools)
        self.assertFalse(result["passed"])
        self.assertEqual(result["failed"], ["bandit"])
        self.assertIn("B603", result["output"])

    def test_smoke_mode_does_not_compare_the_output(self):
        path = self.write("smoke.py", CLEAN)
        tools = {"ruff": lambda p: Gate("ruff", True), "bandit": lambda p: Gate("bandit", True)}
        result = self.gates_for(path, expected="something else entirely\n", exact=False, tools=tools)
        self.assertTrue(result["passed"], result["output"])
        self.assertEqual(result["test"].actual, "HELLO\n")

    def test_a_missing_gate_tool_fails_closed(self):
        with tempfile.TemporaryDirectory(prefix="arm-gate-test-") as cache:
            code, output = gates._run(["definitely-not-a-real-gate-tool"], cache)
        self.assertEqual(code, 127)
        self.assertIn("not installed", output)

    def test_every_gate_runs_in_order(self):
        path = self.write("order.py", CLEAN)
        seen = []

        def recorder(name):
            def gate(_path):
                seen.append(name)
                return Gate(name, True)

            return gate

        tools = {"ruff": recorder("ruff"), "bandit": recorder("bandit")}
        self.gates_for(path, tools=tools)
        self.assertEqual(seen, ["ruff", "bandit"])


if __name__ == "__main__":
    unittest.main()
