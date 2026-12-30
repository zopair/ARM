"""Regression tests for the runner module split and its facade contract tool."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from arm import gates
from arm.agent_tools import facade_contract_check
from arm.runner import (BELOW, COMPLETE, DEFAULT_ROOT, MAX_ROUTE_CHANGES, ROUTE_ORDER, ROUTE_PLANS,
                        SPLIT_PIECES, TaskFailed, _Run, _gate_record, _model_of, _pieces, _read,
                        _sample, _write_candidate, log_lines, read_log, routes_by_task, run_all,
                        run_task)


class FacadeContractCheckTests(unittest.TestCase):
    def test_module_owned_names_include_private_helpers_and_ignore_imports(self):
        baseline = (
            "LIMIT = 3\n"
            "class Worker:\n"
            "    pass\n"
            "def _helper():\n"
            "    return None\n"
            "def run():\n"
            "    return _helper()\n"
            "from os import path\n"
        )
        facade = "from arm.parts import LIMIT, Worker, _helper, run\n"

        result = facade_contract_check.compare_sources(baseline, facade)

        self.assertTrue(result["ok"])
        self.assertEqual(result["missing"], [])
        self.assertEqual(result["baseline_names"], ["LIMIT", "Worker", "_helper", "run"])
        self.assertEqual(result["preserved"], ["LIMIT", "Worker", "_helper", "run"])

    def test_missing_private_helper_is_reported(self):
        baseline = "def _helper():\n    pass\ndef run():\n    pass\n"
        facade = "def run():\n    pass\n"

        result = facade_contract_check.compare_sources(baseline, facade)

        self.assertFalse(result["ok"])
        self.assertEqual(result["missing"], ["_helper"])
        self.assertEqual(result["preserved"], ["run"])

    def test_compare_files_and_cli_report_real_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            baseline = root / "baseline.py"
            candidate = root / "candidate.py"
            baseline.write_text("VALUE = 1\ndef _helper():\n    return VALUE\n",
                                encoding="utf-8")
            candidate.write_text("from arm.parts import VALUE, _helper\n", encoding="utf-8")

            direct = facade_contract_check.compare_files(baseline, candidate)
            self.assertTrue(direct["ok"])
            self.assertEqual(direct["missing"], [])

            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = facade_contract_check.main([str(baseline), str(candidate)])
            self.assertEqual(status, 0)
            self.assertTrue(json.loads(output.getvalue())["ok"])

            candidate.write_text("VALUE = 1\n", encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = facade_contract_check.main([str(baseline), str(candidate)])
            self.assertEqual(status, 1)
            self.assertEqual(json.loads(output.getvalue())["missing"], ["_helper"])


class RunnerSplitTests(unittest.TestCase):
    def test_facade_keeps_the_runtime_contract(self):
        self.assertIsInstance(DEFAULT_ROOT, Path)
        self.assertEqual(ROUTE_ORDER, ("library", "external", "build", "different-method",
                                       "split", "reduced"))
        self.assertEqual(MAX_ROUTE_CHANGES, 3)
        self.assertEqual(SPLIT_PIECES, 4)
        self.assertEqual(COMPLETE, "complete")
        self.assertEqual(BELOW, "below what was asked")
        self.assertTrue(callable(run_task))
        self.assertTrue(callable(run_all))
        self.assertTrue(issubclass(TaskFailed, RuntimeError))
        for route in ROUTE_ORDER:
            self.assertIn(route, ROUTE_PLANS)
            self.assertTrue(ROUTE_PLANS[route])

    def test_extracted_helpers_preserve_behavior(self):
        self.assertEqual(_pieces("a\nb\nc\nd\n"), ["a\n", "b\n", "c\n", "d\n"])
        self.assertIsNone(_pieces("one line"))
        self.assertEqual(_sample("one\ntwo\nthree", lines=2), "one\ntwo")
        self.assertEqual(_model_of(SimpleNamespace(last_model=None, model="scripted")), "scripted")
        self.assertEqual(_model_of(SimpleNamespace(last_model="last", model="scripted")), "last")
        record = _gate_record([
            {"gate": "ruff", "passed": True},
            {"gate": "bandit", "passed": False},
        ])
        self.assertEqual(record, {"ruff": gates.PASSED, "bandit": gates.FAILED,
                                  "isolation": gates.NOT_RUN})

    def test_write_candidate_and_missing_read_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build = SimpleNamespace(name="tool", code="x = 1\n")
            path = _write_candidate(root, 1, build)
            self.assertEqual(path, root / "candidate" / "attempt-1" / "tool.py")
            self.assertEqual(path.read_text(encoding="utf-8"), "x = 1\n")
            with self.assertRaises(TaskFailed):
                _read(root / "missing.txt")

    def test_log_helpers_work_on_an_empty_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(read_log(root), [])
            self.assertEqual(log_lines(root), "")
            self.assertEqual(routes_by_task(root), {})

    def test_run_state_keeps_route_handlers_mixin(self):
        self.assertTrue(hasattr(_Run, "route_library"))
        self.assertTrue(hasattr(_Run, "route_build"))
        self.assertTrue(hasattr(_Run, "_promote_and_run"))


if __name__ == "__main__":
    unittest.main()
