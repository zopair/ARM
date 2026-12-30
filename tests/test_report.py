"""The attempt record and the report built from it."""

import json
import shutil
import subprocess
import unittest

from arm import gates
from arm.logs import AttemptLog
from arm.providers.base import BuildResult, Provider
from arm.report import COLUMNS, build_rows, render_markdown, write_report
from arm.runner import TaskFailed, run_task
from tests.helpers import REPO, make_root

TASK_ONE = "tasks/001-dedupe-supplier-emails.task.json"
TRIAL_WITHOUT_SEED = "tasks/trials/003-collect-supplier-records-from-directory.task.json"

WRONG = '''
def run(text, params=None):
    return {"output": "not the expected output"}
'''


class BadProvider(Provider):
    name = "bad"
    makes_network_calls = False

    def plan(self, task):
        return {"steps": ["plan"], "acceptance": task.acceptance_summary()}

    def build(self, need, acceptance=None):
        return BuildResult(name="broken_tool", code=WRONG, entry="run",
                           purpose="a tool that produces the wrong output",
                           inputs=["text: str"], outputs=["dict with output: str"],
                           keywords=list(need.get("keywords") or []))


def records(root):
    return AttemptLog(root).read()


class AttemptRecordTests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()
        (self.root / "logs" / "attempts.jsonl").unlink(missing_ok=True)

    def test_a_successful_run_records_every_report_field(self):
        run_task(self.root / TASK_ONE, root=self.root)
        attempts = [r for r in records(self.root) if r["step"] == "attempt"]
        self.assertEqual(len(attempts), 1)
        record = attempts[0]
        for field in ("ts", "task", "attempt", "task_type", "capability", "acceptance",
                      "tool", "duration_ms", "model_calls", "gates", "status",
                      "blocker", "cause", "remedy"):
            self.assertIn(field, record)
        self.assertEqual(record["attempt"], 1)
        self.assertEqual(record["task_type"], "dedupe")
        self.assertEqual(record["acceptance"]["result"], "passed")
        self.assertGreaterEqual(len(record["acceptance"]["criteria"]), 3)
        self.assertEqual(record["tool"], {"name": "dedupe_lines", "source": "built"})
        self.assertGreaterEqual(record["duration_ms"], 0)
        self.assertEqual(record["model_calls"], 0)
        self.assertEqual(record["gates"]["isolation"], gates.PASSED)
        self.assertIn(record["gates"]["ruff"], {gates.PASSED, gates.FAILED, gates.NOT_INSTALLED})
        self.assertEqual(record["status"], "done")
        self.assertIsNone(record["blocker"])
        self.assertEqual(record["remedy"], "none")

    def test_a_second_run_counts_as_attempt_two(self):
        run_task(self.root / TASK_ONE, root=self.root)
        run_task(self.root / TASK_ONE, root=self.root)
        attempts = [r for r in records(self.root) if r["step"] == "attempt"]
        self.assertEqual([r["attempt"] for r in attempts], [1, 2])

    def test_a_library_route_pass_records_a_real_gate_result(self):
        # the first run builds and promotes the tool, the second reuses it from the
        # library; the reuse runs the isolation test, so the record must carry it
        run_task(self.root / TASK_ONE, root=self.root)
        run_task(self.root / TASK_ONE, root=self.root)
        record = [r for r in records(self.root) if r["step"] == "attempt"][-1]
        self.assertEqual(record["status"], "done")
        self.assertEqual(record["tool"]["source"], "library")
        self.assertEqual(record["gates"]["isolation"], gates.PASSED)
        for name in ("ruff", "bandit"):
            self.assertIn(record["gates"][name],
                          {gates.PASSED, gates.FAILED, gates.NOT_INSTALLED}, name)
            self.assertNotEqual(record["gates"][name], gates.NOT_RUN, name)

        row = next(r for r in build_rows(self.root) if r["Task"] == "001-dedupe-supplier-emails")
        self.assertEqual(row["Source"], "library")
        self.assertIn("isolation: passed", row["Gates"])
        self.assertNotIn("not run", row["Gates"])

    def test_a_missing_provider_seed_records_the_blocker_and_cause(self):
        # the task no longer dies: it climbs its routes, reports the gap and comes
        # back incomplete, and the attempt record still carries the blocker
        result = run_task(self.root / TRIAL_WITHOUT_SEED, root=self.root)
        self.assertEqual(result["status"], "incomplete")
        record = [r for r in records(self.root) if r["step"] == "attempt"][-1]
        self.assertEqual(record["status"], "incomplete")
        self.assertEqual(record["acceptance"]["result"], "failed")
        self.assertIn("no seed implementation", record["blocker"])
        self.assertEqual(record["cause"], "build")
        self.assertEqual(record["remedy"], "none")

    def test_a_wrong_tool_records_the_failed_isolation_gate(self):
        result = run_task(self.root / TASK_ONE, root=self.root, provider=BadProvider())
        self.assertEqual(result["status"], "incomplete")
        record = [r for r in records(self.root) if r["step"] == "attempt"][-1]
        self.assertEqual(record["status"], "incomplete")
        self.assertEqual(record["tool"]["name"], "broken_tool")
        self.assertEqual(record["gates"]["isolation"], gates.FAILED)
        self.assertIn("does not match", record["blocker"])
        self.assertEqual(record["cause"], "isolation test of built tool broken_tool")

    def test_a_refused_library_tool_is_recorded_as_the_remedy(self):
        library_tool = self.root / "library" / "tools" / "dedupe_lines.py"
        library_tool.parent.mkdir(parents=True, exist_ok=True)
        library_tool.write_text(WRONG, encoding="utf-8")
        manifest = self.root / "library" / "manifest.json"
        manifest.write_text(json.dumps({"version": 1, "tools": [{
            "name": "dedupe_lines",
            "purpose": "Remove duplicate lines from text.",
            "entry": "run",
            "inputs": ["text: str"], "outputs": ["dict with output: str"],
            "keywords": ["dedupe", "unique", "duplicates", "lines", "list"],
            "params": {}, "test_status": "passed", "source": "test",
            "licence": "in-repo", "added_at": "2026-12-30T00:00:00+00:00",
            "reuse_count": 0,
        }]}), encoding="utf-8")

        result = run_task(self.root / TASK_ONE, root=self.root)
        self.assertEqual(result["source"], "built")
        record = [r for r in records(self.root) if r["step"] == "attempt"][-1]
        self.assertEqual(record["status"], "done")
        self.assertIn("failed its isolation test", record["remedy"])


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()
        (self.root / "logs" / "attempts.jsonl").unlink(missing_ok=True)

    def test_an_empty_log_reports_every_task_as_not_run_yet(self):
        rows = build_rows(self.root)
        self.assertEqual(len(rows), 12)
        for row in rows:
            self.assertEqual(row["Acceptance result"], "not run yet")
            self.assertEqual(row["Attempts"], "not run yet")
            self.assertEqual(row["Tool"], "not run yet")
        text = render_markdown(rows)
        self.assertTrue(text.startswith("| " + " | ".join(COLUMNS) + " |"))
        self.assertEqual(len(text.strip().splitlines()), 14)

    def test_the_report_is_written_and_prints_one_table(self):
        run_task(self.root / TASK_ONE, root=self.root)
        text, path = write_report(self.root)
        self.assertTrue(path.is_file())
        self.assertEqual(path.read_text(encoding="utf-8"), text)
        rows = build_rows(self.root)
        row = next(r for r in rows if r["Task"] == "001-dedupe-supplier-emails")
        self.assertEqual(row["Acceptance result"], "passed")
        self.assertEqual(row["Tool"], "dedupe_lines")
        self.assertEqual(row["Source"], "built")
        self.assertEqual(row["Attempts"], 1)
        self.assertIn("isolation: passed", row["Gates"])
        other = next(r for r in rows if r["Task"] == "012-validate-attendance-sheet")
        self.assertEqual(other["Acceptance result"], "not run yet")

    def test_a_log_without_attempt_records_still_reports(self):
        run_task(self.root / TASK_ONE, root=self.root)
        log_path = self.root / "logs" / "attempts.jsonl"
        kept = [line for line in log_path.read_text(encoding="utf-8").splitlines()
                if json.loads(line)["step"] != "attempt"]
        log_path.write_text("\n".join(kept) + "\n", encoding="utf-8")
        rows = build_rows(self.root)
        row = next(r for r in rows if r["Task"] == "001-dedupe-supplier-emails")
        self.assertEqual(row["Acceptance result"], "passed")
        self.assertEqual(row["Tool"], "dedupe_lines")
        self.assertEqual(row["Duration (ms)"], "not recorded")

    def test_a_truncated_log_line_does_not_crash_the_report(self):
        log_path = self.root / "logs" / "attempts.jsonl"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text('{"task": "001-dedupe-supplier-emails", "step": "plan"}\n{"broken"\n',
                            encoding="utf-8")
        rows = build_rows(self.root)
        self.assertEqual(len(rows), 12)
        row = next(r for r in rows if r["Task"] == "001-dedupe-supplier-emails")
        self.assertEqual(row["Attempts"], 1)
        self.assertEqual(row["Acceptance result"], "not run yet")

    def test_every_task_file_has_a_type(self):
        for row in build_rows(self.root):
            self.assertNotEqual(row["Type"], "general", row["Task"])


class CommittedEvidenceTests(unittest.TestCase):
    """logs/attempts.jsonl and reports/attempts.md are tracked evidence: a fresh
    clone holds both, and the table must rebuild from the log byte for byte."""

    def test_the_committed_report_rebuilds_from_the_committed_log(self):
        log_path = REPO / "logs" / "attempts.jsonl"
        report_path = REPO / "reports" / "attempts.md"
        self.assertTrue(log_path.is_file(), "logs/attempts.jsonl is tracked evidence")
        self.assertTrue(report_path.is_file(), "reports/attempts.md is tracked evidence")
        self.assertEqual(report_path.read_text(encoding="utf-8"),
                         render_markdown(build_rows(REPO)),
                         "reports/attempts.md does not match logs/attempts.jsonl: "
                         "run `python -m arm report` and commit the result")

    def test_git_tracks_the_evidence_and_ignores_the_run_scratch(self):
        git = shutil.which("git")
        if not git or not (REPO / ".git").exists():
            self.skipTest("not a git checkout")

        def ignored(path):
            return subprocess.run([git, "-C", str(REPO), "check-ignore", "--quiet", path],
                                  check=False, capture_output=True).returncode == 0

        self.assertFalse(ignored("reports/attempts.md"), "the report artefact must be tracked")
        self.assertFalse(ignored("logs/attempts.jsonl"), "the attempt log must be tracked")
        self.assertTrue(ignored("runs/001-dedupe-supplier-emails/suppliers.unique.txt"),
                        "run output is per-run scratch and stays ignored")


class GateTests(unittest.TestCase):
    def test_no_file_means_no_gate_ran(self):
        self.assertEqual(gates.code_gates(None), {"ruff": "not run", "bandit": "not run"})

    def test_a_file_gets_a_recorded_outcome(self):
        root = make_root()
        path = root / "tool.py"
        path.write_text("def run(text, params=None):\n    return {'output': text}\n", encoding="utf-8")
        outcome = gates.code_gates(path)
        self.assertEqual(set(outcome), {"ruff", "bandit"})
        for state in outcome.values():
            self.assertIn(state, {gates.PASSED, gates.FAILED, gates.NOT_INSTALLED})


if __name__ == "__main__":
    unittest.main()
