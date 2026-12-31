"""Regression tests for fail-closed concurrent promotion gates."""

import shutil
import threading
import unittest
from pathlib import Path
from unittest import mock

from arm import gates as gates_mod
from arm import sandbox
from arm.agent_tools import gate_memo, parallel_gates
from arm.library import Library
from arm.runner import run_task
from tests.helpers import OfflineSearch, make_root

TASK_ONE = "tasks/001-dedupe-supplier-emails.task.json"


def _test_result(expected, passed=True, reason="stub"):
    return sandbox.TestResult(passed, reason, "stub", 0, expected, expected)


def _passing_test_gate(**kwargs):
    expected = kwargs["expected_text"]
    return gates_mod.Gate("test", True, "", "stub"), _test_result(expected)


class ParallelGateBatchTests(unittest.TestCase):
    def setUp(self):
        gate_memo.clear()
        self.addCleanup(gate_memo.clear)

    def test_all_three_gates_overlap_and_keep_the_contract_shape(self):
        barrier = threading.Barrier(3, timeout=3.0)
        seen = []

        def gate(name):
            def run(_path):
                seen.append(name)
                barrier.wait()
                return gates_mod.Gate(name, True, "", "stub")

            return run

        def test_gate(**kwargs):
            seen.append("test")
            barrier.wait()
            return gates_mod.Gate("test", True, "", "stub"), _test_result(kwargs["expected_text"])

        with mock.patch.object(gates_mod, "ruff_gate", gate("ruff")), \
                mock.patch.object(gates_mod, "bandit_gate", gate("bandit")), \
                mock.patch.object(gates_mod, "test_gate", test_gate):
            result = parallel_gates.run_gates(
                tool_path=Path("tool.py"), entry="run", params={},
                input_text="a\n", expected_text="a\n",
            )

        self.assertTrue(result["passed"], result["output"])
        self.assertEqual(result["failed"], [])
        self.assertEqual([item["gate"] for item in result["gates"]], ["ruff", "bandit", "test"])
        self.assertEqual(sorted(seen), ["bandit", "ruff", "test"])
        self.assertEqual(result["test"].actual, "a\n")
        self.assertIsInstance(result["test"], sandbox.TestResult)

    def test_one_raising_gate_fails_closed_without_cancelling_the_others(self):
        seen = []

        def ruff(_path):
            seen.append("ruff")
            return gates_mod.Gate("ruff", True, "", "stub")

        def bandit(_path):
            seen.append("bandit")
            raise RuntimeError("bandit exploded")

        def test_gate(**kwargs):
            seen.append("test")
            return gates_mod.Gate("test", True, "", "stub"), _test_result(kwargs["expected_text"])

        with mock.patch.object(gates_mod, "ruff_gate", ruff), \
                mock.patch.object(gates_mod, "bandit_gate", bandit), \
                mock.patch.object(gates_mod, "test_gate", test_gate):
            result = parallel_gates.run_gates(
                tool_path=Path("tool.py"), entry="run", params={},
                input_text="a\n", expected_text="a\n",
            )

        self.assertFalse(result["passed"])
        self.assertEqual(result["failed"], ["bandit"])
        self.assertEqual(sorted(seen), ["bandit", "ruff", "test"])
        self.assertEqual([item["gate"] for item in result["gates"]], ["ruff", "bandit", "test"])
        self.assertIn("RuntimeError: bandit exploded", result["output"])
        self.assertIsNotNone(result["test"])

    def test_test_gate_exception_is_reported_and_a_retry_recovers(self):
        calls = {"test": 0}

        def flaky_test(**kwargs):
            calls["test"] += 1
            if calls["test"] == 1:
                raise OSError("sandbox unavailable")
            return gates_mod.Gate("test", True, "", "stub"), _test_result(kwargs["expected_text"])

        with mock.patch.object(gates_mod, "ruff_gate",
                               lambda _path: gates_mod.Gate("ruff", True, "", "stub")), \
                mock.patch.object(gates_mod, "bandit_gate",
                                  lambda _path: gates_mod.Gate("bandit", True, "", "stub")), \
                mock.patch.object(gates_mod, "test_gate", flaky_test):
            first = parallel_gates.run_gates(
                tool_path=Path("tool.py"), entry="run", params={},
                input_text="a\n", expected_text="a\n",
            )
            second = parallel_gates.run_gates(
                tool_path=Path("tool.py"), entry="run", params={},
                input_text="a\n", expected_text="a\n",
            )

        self.assertFalse(first["passed"])
        self.assertEqual(first["failed"], ["test"])
        self.assertFalse(first["test"].passed)
        self.assertIn("sandbox unavailable", first["test"].reason)
        self.assertIs(first["test"].to_dict()["passed"], False)
        self.assertTrue(second["passed"])
        self.assertEqual(second["failed"], [])
        self.assertEqual(calls["test"], 2)

    def test_invalid_gate_verdicts_fail_closed(self):
        with mock.patch.object(gates_mod, "ruff_gate", lambda _path: None), \
                mock.patch.object(gates_mod, "bandit_gate", lambda _path: "ok"), \
                mock.patch.object(gates_mod, "test_gate",
                                  lambda **_kwargs: (None, None)):
            result = parallel_gates.run_gates(
                tool_path=Path("tool.py"), entry="run", params={},
                input_text="a\n", expected_text="a\n",
            )

        self.assertFalse(result["passed"])
        self.assertEqual(result["failed"], ["ruff", "bandit", "test"])
        self.assertFalse(result["test"].passed)

    def test_host_override_of_run_gates_is_respected(self):
        calls = []

        def override(**kwargs):
            calls.append(kwargs)
            return {"passed": True, "failed": [], "gates": [], "output": "",
                    "test": None, "from_override": True}

        with mock.patch.object(gates_mod, "run_gates", override), \
                mock.patch.object(gates_mod, "ruff_gate",
                                  side_effect=AssertionError("parallel path must stand down")):
            result = parallel_gates.run_gates(
                tool_path=Path("tool.py"), entry="run", params={"x": 1},
                input_text="in", expected_text="out", timeout=7, exact=False,
                chunks=["piece"],
            )

        self.assertTrue(result["from_override"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["timeout"], 7)
        self.assertIs(calls[0]["exact"], False)
        self.assertEqual(calls[0]["chunks"], ["piece"])


class RunnerParallelGateIntegrationTests(unittest.TestCase):
    def setUp(self):
        gate_memo.clear()
        self.addCleanup(gate_memo.clear)

    def test_build_route_runs_the_three_gates_concurrently_and_promotes(self):
        root = make_root()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        barrier = threading.Barrier(3, timeout=3.0)

        def gate(name):
            def run(_path):
                barrier.wait()
                return gates_mod.Gate(name, True, "", "stub")

            return run

        def test_gate(**kwargs):
            barrier.wait()
            return gates_mod.Gate("test", True, "", "stub"), _test_result(kwargs["expected_text"])

        with mock.patch.object(gates_mod, "ruff_gate", gate("ruff")), \
                mock.patch.object(gates_mod, "bandit_gate", gate("bandit")), \
                mock.patch.object(gates_mod, "test_gate", test_gate):
            result = run_task(root / TASK_ONE, root=root, source_search=OfflineSearch())

        self.assertEqual(result["status"], "done")
        self.assertEqual(result["source"], "built")
        self.assertIsNotNone(Library(root).find("dedupe_lines"))
        self.assertEqual(gate_memo.cache_size(), 1)

    def test_failed_parallel_gates_do_not_promote_or_poison_the_memo(self):
        root = make_root()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)

        def bandit(_path):
            raise RuntimeError("bandit unavailable")

        with mock.patch.object(gates_mod, "ruff_gate",
                               lambda _path: gates_mod.Gate("ruff", True, "", "stub")), \
                mock.patch.object(gates_mod, "bandit_gate", bandit), \
                mock.patch.object(gates_mod, "test_gate", _passing_test_gate):
            result = run_task(root / TASK_ONE, root=root, source_search=OfflineSearch())

        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(Library(root).entries(), [])
        self.assertEqual(gate_memo.cache_size(), 0)
        self.assertIn("bandit", result["routes"][0]["reason"])


if __name__ == "__main__":
    unittest.main()
