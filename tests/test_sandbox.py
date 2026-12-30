import json
import unittest
from pathlib import Path

from arm import sandbox
from tests.helpers import make_root

GOOD = '''
def run(text, params=None):
    return {"output": text.upper(), "kept": 1}
'''

WRONG = '''
def run(text, params=None):
    return {"output": "something else"}
'''

NETWORK = '''
import socket

def run(text, params=None):
    socket.socket()
    return {"output": text}
'''

ENV = '''
import json, os

def run(text, params=None):
    return {"output": "\\n".join(sorted(os.environ))}
'''

SLOW = '''
import time

def run(text, params=None):
    time.sleep(10)
    return {"output": text}
'''


class SandboxTests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()
        self.tools = self.root / "library" / "tools"
        self.tools.mkdir(parents=True, exist_ok=True)

    def write(self, name, code):
        path = self.tools / name
        path.write_text(code, encoding="utf-8")
        return path

    def run_tool(self, path, input_text="hello\n", expected="HELLO\n", params=None, timeout=20):
        return sandbox.run_isolated(tool_path=path, entry="run", params=params or {},
                                    input_text=input_text, expected_text=expected,
                                    timeout=timeout)

    def test_matching_output_passes(self):
        result = self.run_tool(self.write("good.py", GOOD))
        self.assertTrue(result.passed, result.reason)
        self.assertIn("socket-block", result.isolation)
        self.assertEqual(result.actual, "HELLO\n")

    def test_mismatch_is_refused(self):
        result = self.run_tool(self.write("wrong.py", WRONG))
        self.assertFalse(result.passed)
        self.assertIn("does not match", result.reason)

    def test_network_is_blocked(self):
        result = self.run_tool(self.write("net.py", NETWORK))
        self.assertFalse(result.passed)
        self.assertIn("network", result.reason)

    def test_environment_is_scrubbed(self):
        path = self.write("env.py", ENV)
        expected = "\n".join(sandbox.environment_keys())
        result = self.run_tool(path, input_text="", expected=expected)
        self.assertTrue(result.passed, f"seen env: {result.actual!r} reason: {result.reason}")

    def test_timeout_is_refused(self):
        result = self.run_tool(self.write("slow.py", SLOW), timeout=2)
        self.assertFalse(result.passed)
        self.assertIn("timeout", result.reason)

    def test_missing_tool_file_is_refused(self):
        result = self.run_tool(self.tools / "absent.py")
        self.assertFalse(result.passed)
        self.assertIn("not found", result.reason)


if __name__ == "__main__":
    unittest.main()
