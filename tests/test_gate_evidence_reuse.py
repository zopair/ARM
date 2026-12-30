"""Regression tests for reusable library gate evidence and its audit tool."""

import contextlib
import io
import json
import unittest
from unittest import mock

from arm import gates as gates_mod
from arm import sandbox
from arm.agent_tools import gate_reuse_audit
from arm.library import Library
from arm.runner import read_log, run_task
from tests.helpers import OfflineSearch, make_root

TASK_ONE = "tasks/001-dedupe-supplier-emails.task.json"
TASK_TWO = "tasks/002-dedupe-visited-urls.task.json"
TOOL_CODE = "def run(text, params=None):\n    return {'output': text}\n"

PROMOTE_FIELDS = dict(
    name="dedupe_lines",
    code=TOOL_CODE,
    entry_point="run",
    purpose="Remove duplicate lines from text.",
    inputs=["text: str"],
    outputs=["dict with output: str"],
    keywords=["dedupe", "unique", "duplicates", "lines", "list"],
    source="test",
    licence="in-repo",
)

PASSED_GATES = {"ruff": gates_mod.PASSED, "bandit": gates_mod.PASSED,
                "isolation": gates_mod.PASSED}


def passing_run_gates(*, tool_path, entry, params, input_text, expected_text, timeout=20,
                      tools=None, exact=True, chunks=None):
    test = sandbox.TestResult(True, "fake gate passed", "fake", 0,
                              expected_text, expected_text, "", "", {})
    return {
        "passed": True,
        "failed": [],
        "gates": [
            {"gate": "ruff", "passed": True, "detail": "fake", "output": ""},
            {"gate": "bandit", "passed": True, "detail": "fake", "output": ""},
            {"gate": "test", "passed": True, "detail": "fake", "output": ""},
        ],
        "output": "",
        "test": test,
    }


def fake_isolated(*, tool_path, entry, params, input_text, expected_text, timeout=20,
                  expect_exact=True):
    return sandbox.TestResult(True, "fake isolation passed", "fake", 0,
                              expected_text, expected_text, "", "", {})


class GateEvidenceReuseTests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()

    def promote(self, **overrides):
        fields = dict(PROMOTE_FIELDS)
        fields.update(overrides)
        return Library(self.root).promote(**fields)

    def attempts(self):
        return [record for record in read_log(self.root) if record["step"] == "attempt"]

    def test_reuse_uses_recorded_gate_evidence_without_rerunning_code_gates(self):
        with mock.patch.object(gates_mod, "run_gates", passing_run_gates), \
                mock.patch.object(sandbox, "run_isolated", fake_isolated):
            first = run_task(self.root / TASK_ONE, root=self.root,
                             source_search=OfflineSearch())
        self.assertEqual(first["status"], "done")
        self.assertEqual(first["source"], "built")
        library = Library(self.root)
        entry = library.find("dedupe_lines")
        self.assertEqual(entry["gate_status"], PASSED_GATES)
        self.assertTrue(entry["code_sha256"])
        self.assertEqual(library.gate_evidence("dedupe_lines"), PASSED_GATES)

        with mock.patch.object(gates_mod, "run_gates", passing_run_gates), \
                mock.patch.object(sandbox, "run_isolated", fake_isolated), \
                mock.patch.object(gates_mod, "code_gates",
                                  side_effect=AssertionError("code gates must not rerun")):
            second = run_task(self.root / TASK_TWO, root=self.root,
                              source_search=OfflineSearch())

        self.assertEqual(second["status"], "done")
        self.assertEqual(second["source"], "library")
        self.assertEqual(self.attempts()[-1]["gates"], PASSED_GATES)

    def test_stale_tool_file_falls_back_to_live_code_gates(self):
        library = Library(self.root)
        library.promote(gate_status=PASSED_GATES, **PROMOTE_FIELDS)
        tool_path = library.tool_path("dedupe_lines")
        tool_path.write_text(tool_path.read_text(encoding="utf-8") + "\n# edited\n",
                             encoding="utf-8")
        self.assertIsNone(library.gate_evidence("dedupe_lines"))

        with mock.patch.object(sandbox, "run_isolated", fake_isolated), \
                mock.patch.object(gates_mod, "code_gates",
                                  return_value={"ruff": gates_mod.PASSED,
                                                "bandit": gates_mod.FAILED}) as code_gates:
            result = run_task(self.root / TASK_TWO, root=self.root,
                              source_search=OfflineSearch())

        self.assertEqual(result["status"], "done")
        self.assertEqual(result["source"], "library")
        code_gates.assert_called_once_with(tool_path)
        self.assertEqual(self.attempts()[-1]["gates"],
                         {"ruff": gates_mod.PASSED, "bandit": gates_mod.FAILED,
                          "isolation": gates_mod.PASSED})

    def test_manifest_without_gate_status_falls_back_and_audit_flags_it(self):
        library = Library(self.root)
        library.promote(**PROMOTE_FIELDS)
        self.assertIsNone(library.gate_evidence("dedupe_lines"))

        report = gate_reuse_audit.audit_manifest(self.root / "library" / "manifest.json")

        self.assertFalse(report["ok"])
        self.assertEqual(report["needs_recheck"], 1)
        self.assertIn("missing_gate_status", report["entries"][0]["reasons"])

        with mock.patch.object(sandbox, "run_isolated", fake_isolated), \
                mock.patch.object(gates_mod, "code_gates",
                                  return_value={"ruff": gates_mod.PASSED,
                                                "bandit": gates_mod.PASSED}) as code_gates:
            result = run_task(self.root / TASK_TWO, root=self.root,
                              source_search=OfflineSearch())
        self.assertEqual(result["source"], "library")
        code_gates.assert_called_once_with(library.tool_path("dedupe_lines"))
        self.assertEqual(self.attempts()[-1]["gates"], PASSED_GATES)

    def test_audit_manifest_reports_reusable_stale_and_recovered_files(self):
        library = Library(self.root)
        library.promote(gate_status=PASSED_GATES, **PROMOTE_FIELDS)
        manifest = self.root / "library" / "manifest.json"

        report = gate_reuse_audit.audit_manifest(manifest)
        self.assertTrue(report["ok"])
        self.assertEqual(report["reusable"], 1)
        self.assertTrue(report["entries"][0]["reusable"])

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = gate_reuse_audit.main([str(manifest)])
        self.assertEqual(status, 0)
        self.assertTrue(json.loads(output.getvalue())["ok"])

        tool_path = library.tool_path("dedupe_lines")
        original = tool_path.read_text(encoding="utf-8")
        tool_path.write_text(original + "# stale\n", encoding="utf-8")
        report = gate_reuse_audit.audit_manifest(manifest)
        self.assertFalse(report["ok"])
        self.assertEqual(report["needs_recheck"], 1)
        self.assertIn("stale_fingerprint", report["entries"][0]["reasons"])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = gate_reuse_audit.main([str(manifest)])
        self.assertEqual(status, 1)
        self.assertFalse(json.loads(output.getvalue())["ok"])

        tool_path.write_text(original, encoding="utf-8")
        self.assertTrue(gate_reuse_audit.audit_manifest(manifest)["ok"])

    def test_audit_manifest_reports_missing_or_malformed_manifest(self):
        missing = gate_reuse_audit.audit_manifest(self.root / "library" / "missing.json")
        self.assertFalse(missing["ok"])
        self.assertIn("error", missing)

        broken = self.root / "library" / "broken.json"
        broken.write_text("{not json", encoding="utf-8")
        malformed = gate_reuse_audit.audit_manifest(broken)
        self.assertFalse(malformed["ok"])
        self.assertIn("error", malformed)


if __name__ == "__main__":
    unittest.main()
