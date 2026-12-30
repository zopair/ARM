"""Regression tests for content-addressed gate memoization and its reuse path."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from arm import gates as gates_mod
from arm import sandbox
from arm.agent_tools import gate_memo
from arm.runner import run_task
from tests.helpers import OfflineSearch, make_root

TASK_ONE = "tasks/001-dedupe-supplier-emails.task.json"
TASK_TWO = "tasks/002-dedupe-visited-urls.task.json"
REPO = Path(__file__).resolve().parents[1]
PASSED = {"ruff": "passed", "bandit": "passed"}


class GateMemoTests(unittest.TestCase):
    def setUp(self):
        gate_memo.clear()
        self.addCleanup(gate_memo.clear)

    def test_miss_then_pass_is_cached_per_exact_bytes_and_returns_a_copy(self):
        content = "def run(text, params=None):\n    return {'output': text}\n"
        self.assertIsNone(gate_memo.lookup(content))
        self.assertTrue(gate_memo.remember(content, dict(PASSED)))
        cached = gate_memo.lookup(content)
        self.assertEqual(cached, PASSED)
        cached["ruff"] = "failed"
        self.assertEqual(gate_memo.lookup(content), PASSED)
        self.assertIsNone(gate_memo.lookup(content + "\n"))

    def test_non_passing_outcome_is_not_cached_and_rolls_back_an_older_pass(self):
        content = "x = 1\n"
        self.assertTrue(gate_memo.remember(content, dict(PASSED)))
        self.assertFalse(gate_memo.remember(
            content, {"ruff": "passed", "bandit": "failed"}))
        self.assertIsNone(gate_memo.lookup(content))
        self.assertTrue(gate_memo.remember(content, dict(PASSED)))
        self.assertEqual(gate_memo.lookup(content), PASSED)

    def test_invalid_status_raises_without_changing_the_cache(self):
        content = "x = 1\n"
        self.assertTrue(gate_memo.remember(content, dict(PASSED)))
        with self.assertRaises(ValueError):
            gate_memo.remember(content, {"ruff": "passed", "bandit": "maybe"})
        with self.assertRaises(ValueError):
            gate_memo.remember(content, {"ruff": "passed"})
        self.assertEqual(gate_memo.lookup(content), PASSED)

    def test_malformed_cache_entry_is_dropped_and_reports_a_miss(self):
        content = "x = 1\n"
        key = gate_memo.digest(content)
        gate_memo._CACHE[key] = {"ruff": "passed"}
        self.assertIsNone(gate_memo.lookup(content))
        self.assertNotIn(key, gate_memo._CACHE)
        self.assertTrue(gate_memo.remember(content, dict(PASSED)))
        self.assertEqual(gate_memo.lookup(content), PASSED)

    def test_file_helpers_use_exact_file_bytes_and_tolerate_missing_files(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tool.py"
            path.write_text("def run(text, params=None):\n    return {'output': text}\n",
                            encoding="utf-8")
            self.assertIsNone(gate_memo.lookup_path(path))
            self.assertTrue(gate_memo.remember_path(path, dict(PASSED)))
            self.assertEqual(gate_memo.lookup_path(path), PASSED)
            path.write_text("def run(text, params=None):\n    return {'output': text.upper()}\n",
                            encoding="utf-8")
            self.assertIsNone(gate_memo.lookup_path(path))
            self.assertIsNone(gate_memo.lookup_path(path.parent / "missing.py"))

    def test_forget_and_clear_invalidate_cached_content(self):
        self.assertTrue(gate_memo.remember("a\n", dict(PASSED)))
        self.assertTrue(gate_memo.remember("b\n", dict(PASSED)))
        self.assertEqual(gate_memo.cache_size(), 2)
        self.assertTrue(gate_memo.forget("a\n"))
        self.assertFalse(gate_memo.forget("a\n"))
        self.assertIsNone(gate_memo.lookup("a\n"))
        gate_memo.clear()
        self.assertEqual(gate_memo.cache_size(), 0)
        self.assertIsNone(gate_memo.lookup("b\n"))


def _passing_run_gates(*, tool_path, entry, params, input_text, expected_text, timeout=20,
                       tools=None, exact=True, chunks=None):
    test = sandbox.TestResult(True, "fake pass", "fake", actual=expected_text,
                              expected=expected_text)
    return {
        "passed": True,
        "failed": [],
        "gates": [
            {"gate": "ruff", "passed": True, "detail": "stub", "output": ""},
            {"gate": "bandit", "passed": True, "detail": "stub", "output": ""},
            {"gate": "test", "passed": True, "detail": "stub", "output": ""},
        ],
        "output": "",
        "test": test,
    }


def _fake_run_isolated(*, tool_path, entry, params, input_text, expected_text, timeout=20,
                       expect_exact=True):
    return sandbox.TestResult(True, "fake isolation", "fake", actual=expected_text,
                              expected=expected_text)


class RunnerMemoIntegrationTests(unittest.TestCase):
    def setUp(self):
        gate_memo.clear()
        self.addCleanup(gate_memo.clear)

    def test_reuse_uses_the_memoized_pass_from_the_build_gate_run(self):
        root = make_root()
        with mock.patch.object(gates_mod, "run_gates", _passing_run_gates), \
                mock.patch.object(sandbox, "run_isolated", _fake_run_isolated):
            first = run_task(root / TASK_ONE, root=root, source_search=OfflineSearch())
            self.assertEqual(first["status"], "done")
            self.assertEqual(first["source"], "built")
            self.assertEqual(gate_memo.cache_size(), 1)
            with mock.patch.object(
                    gates_mod, "code_gates",
                    side_effect=AssertionError("memoized bytes must not rerun code gates")):
                second = run_task(root / TASK_TWO, root=root, source_search=OfflineSearch())
            self.assertEqual(second["status"], "done")
            self.assertEqual(second["source"], "library")

    def test_cold_cache_falls_back_to_code_gates_and_remembers_a_pass(self):
        root = make_root()
        with mock.patch.object(gates_mod, "run_gates", _passing_run_gates), \
                mock.patch.object(sandbox, "run_isolated", _fake_run_isolated):
            run_task(root / TASK_ONE, root=root, source_search=OfflineSearch())
        gate_memo.clear()
        calls = []

        def recorded(path):
            calls.append(path)
            return dict(PASSED)

        with mock.patch.object(sandbox, "run_isolated", _fake_run_isolated), \
                mock.patch.object(gates_mod, "code_gates", recorded):
            second = run_task(root / TASK_TWO, root=root, source_search=OfflineSearch())
        self.assertEqual(second["status"], "done")
        self.assertEqual(second["source"], "library")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].name, "dedupe_lines.py")
        self.assertEqual(gate_memo.cache_size(), 1)

    def test_explicit_search_does_not_load_the_default_source_modules(self):
        script = (
            "import sys\n"
            "from arm.runner_environment import search_sources\n"
            "class Search:\n"
            "    wired = True\n"
            "    enabled = False\n"
            "    def search(self, need):\n"
            "        return {'wired': True, 'enabled': False, 'results': []}\n"
            "result = search_sources(Search(), {'capability': 'x'})\n"
            "assert result['enabled'] is False\n"
            "assert 'arm.sources' not in sys.modules, sorted(sys.modules)\n"
            "assert 'arm.source_core' not in sys.modules\n"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO)
        completed = subprocess.run(
            [sys.executable, "-c", script], cwd=str(REPO), env=env,
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)


if __name__ == "__main__":
    unittest.main()
