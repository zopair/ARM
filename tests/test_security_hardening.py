"""The isolation, secret and evidence checks the self-proof cycle depends on.

Each test here answers one question the review raised: can the tool under test
read the expected answer, does the coding agent see the operator's whole
environment, is a secret-shaped string caught before a candidate is archived,
and does an empty ``assert True`` count as proof of a working tool.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from arm import sandbox, self_development
from arm.benchmark import run_benchmark


def _tool(directory, name, code):
    path = Path(directory) / name
    path.write_text(code, encoding="utf-8")
    return path


class SandboxConfinementTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="arm-confine-"))
        self.tools = self.root / "tools"
        self.tools.mkdir()
        self.outside = self.root / "task.expected.txt"
        self.outside.write_text("THE-EXPECTED-ANSWER\n", encoding="utf-8")

    def run_tool(self, code):
        path = _tool(self.tools, "candidate.py", code)
        return sandbox.run_isolated(tool_path=path, entry="run", params={},
                                    input_text="hello\n", expected_text="HELLO\n", timeout=20)

    def test_expected_output_cannot_be_read_from_disk(self):
        code = (
            "def run(text, params=None):\n"
            f"    return {{'output': open({str(self.outside)!r}).read()}}\n"
        )
        result = self.run_tool(code)
        self.assertFalse(result.passed)
        self.assertIn("outside its scratch directory", result.reason)
        self.assertNotIn("THE-EXPECTED-ANSWER", result.actual)

    def test_writing_outside_the_scratch_directory_is_refused(self):
        target = self.root / "written-by-tool.txt"
        code = (
            "def run(text, params=None):\n"
            f"    open({str(target)!r}, 'w').write('x')\n"
            "    return {'output': text}\n"
        )
        result = self.run_tool(code)
        self.assertFalse(result.passed)
        self.assertFalse(target.exists(), "the tool wrote outside its scratch directory")

    def test_starting_a_process_is_refused(self):
        code = (
            "import os\n"
            "def run(text, params=None):\n"
            "    os.system('true')\n"
            "    return {'output': text}\n"
        )
        result = self.run_tool(code)
        self.assertFalse(result.passed)
        self.assertIn("start a process", result.reason)

    def test_subprocess_import_is_refused(self):
        code = (
            "import subprocess\n"
            "def run(text, params=None):\n"
            "    subprocess.run(['true'])\n"
            "    return {'output': text}\n"
        )
        result = self.run_tool(code)
        self.assertFalse(result.passed)

    def test_a_plain_tool_still_passes(self):
        code = (
            "import json\n"
            "def run(text, params=None):\n"
            "    return {'output': text.upper()}\n"
        )
        result = self.run_tool(code)
        self.assertTrue(result.passed, result.reason)
        self.assertIn("fs-confine", result.isolation)


class OpenCodeEnvironmentTests(unittest.TestCase):
    def test_workspace_run_does_not_pass_the_operator_environment(self):
        from arm.providers import opencode

        seen = {}

        def fake_run(command, **kwargs):
            seen["env"] = kwargs.get("env")

            class Done:
                returncode = 0
                stdout = "{}"
                stderr = ""

            return Done()

        workspace = Path(tempfile.mkdtemp(prefix="arm-opencode-env-"))
        with mock.patch.dict(os.environ, {"ARM_TEST_SECRET": "leak-me"}, clear=False):
            with mock.patch.object(opencode.subprocess, "run", fake_run):
                opencode.run_opencode_workspace(binary="opencode", model="m", prompt="p",
                                                timeout=5, workspace=str(workspace))
        self.assertNotIn("ARM_TEST_SECRET", seen["env"])
        self.assertIn("PATH", seen["env"])
        self.assertIn("HOME", seen["env"])

    def test_an_explicit_passthrough_is_honoured(self):
        from arm.providers import opencode

        with mock.patch.dict(os.environ, {"ARM_TEST_NEEDED": "value",
                                          opencode.PASSTHROUGH_ENV: "ARM_TEST_NEEDED"},
                             clear=False):
            env = opencode.workspace_env()
        self.assertEqual(env.get("ARM_TEST_NEEDED"), "value")


class SecretScanTests(unittest.TestCase):
    def test_a_token_in_a_changed_file_is_found_without_echoing_it(self):
        baseline = Path(tempfile.mkdtemp(prefix="arm-scan-base-"))
        candidate = Path(tempfile.mkdtemp(prefix="arm-scan-cand-"))
        for root in (baseline, candidate):
            (root / "arm").mkdir()
            (root / "arm" / "same.py").write_text("x = 1\n", encoding="utf-8")
        token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
        (candidate / "arm" / "agent_tools").mkdir()
        (candidate / "arm" / "agent_tools" / "leaky.py").write_text(
            f'TOKEN = "{token}"\n', encoding="utf-8")

        findings = self_development.scan_candidate_for_secrets(baseline, candidate)

        self.assertTrue(findings, "the scan found nothing in a file holding a token")
        self.assertEqual(findings[0]["path"], "arm/agent_tools/leaky.py")
        self.assertEqual(findings[0]["kind"], "github_token")
        self.assertNotIn(token, json.dumps(findings))

    def test_an_unchanged_tree_has_no_findings(self):
        baseline = Path(tempfile.mkdtemp(prefix="arm-scan-base-"))
        candidate = Path(tempfile.mkdtemp(prefix="arm-scan-cand-"))
        for root in (baseline, candidate):
            (root / "arm").mkdir()
            (root / "arm" / "same.py").write_text("x = 1\n", encoding="utf-8")
        self.assertEqual(self_development.scan_candidate_for_secrets(baseline, candidate), [])


class EvidenceCheckTests(unittest.TestCase):
    def make_tree(self, root, test_source, plan):
        (root / "arm" / "agent_tools").mkdir(parents=True, exist_ok=True)
        (root / "arm" / "__init__.py").write_text("", encoding="utf-8")
        (root / "arm" / "agent_tools" / "__init__.py").write_text("", encoding="utf-8")
        (root / "arm" / "agent_tools" / "slugify.py").write_text(
            "def run(text, params=None):\n    return {'output': text.lower()}\n", encoding="utf-8")
        (root / "tests").mkdir(parents=True, exist_ok=True)
        (root / "tests" / "__init__.py").write_text("", encoding="utf-8")
        (root / "tests" / "test_existing.py").write_text("import unittest\n", encoding="utf-8")
        (root / "tests" / "test_slugify.py").write_text(test_source, encoding="utf-8")
        (root / "development").mkdir(parents=True, exist_ok=True)
        (root / "development" / "plan.json").write_text(json.dumps(plan), encoding="utf-8")

    def test_an_empty_assert_is_not_proof(self):
        baseline = Path(tempfile.mkdtemp(prefix="arm-ev-base-"))
        candidate = Path(tempfile.mkdtemp(prefix="arm-ev-cand-"))
        self.make_tree(baseline, "", {"tasks": []})
        (baseline / "tests" / "test_slugify.py").unlink()
        plan = {"tasks": [{"id": "CAP-001", "status": "completed",
                           "evidence": ["arm/agent_tools/slugify.py"]}]}
        self.make_tree(candidate, "def test_nothing():\n    assert True\n", plan)

        result = self_development._inspect_agent_execution(candidate, baseline, {"tasks": []})

        self.assertFalse(result["passed"])
        self.assertTrue(any("imports, exercises and passes" in item for item in result["failures"]))

    def test_a_test_that_exercises_the_tool_is_proof(self):
        baseline = Path(tempfile.mkdtemp(prefix="arm-ev-base-"))
        candidate = Path(tempfile.mkdtemp(prefix="arm-ev-cand-"))
        self.make_tree(baseline, "", {"tasks": []})
        (baseline / "tests" / "test_slugify.py").unlink()
        # The tool must be new: a tool that already existed in the baseline is not
        # this candidate's work, so the fixture removes it from the baseline too.
        (baseline / "arm" / "agent_tools" / "slugify.py").unlink()
        real = (
            "import unittest\n"
            "from arm.agent_tools import slugify\n\n"
            "class SlugifyTests(unittest.TestCase):\n"
            "    def test_lowercases(self):\n"
            "        self.assertEqual(slugify.run('ABC')['output'], 'abc')\n"
        )
        plan = {"tasks": [{"id": "CAP-001", "status": "completed",
                           "evidence": ["arm/agent_tools/slugify.py", "tests/test_slugify.py"]}]}
        self.make_tree(candidate, real, plan)

        result = self_development._inspect_agent_execution(candidate, baseline, {"tasks": []})

        self.assertTrue(result["passed"], result["failures"])
        self.assertTrue(result["tests"][0]["execution"]["tests_run"] >= 1)


class BenchmarkSignalTests(unittest.TestCase):
    def test_exact_matches_are_measured_not_copied_from_the_pass_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("arm", "tasks", "fixtures", "library"):
                (root / name).mkdir()
            (root / "arm" / "__init__.py").write_text("", encoding="utf-8")
            (root / "tasks" / "001.task.json").write_text("{}", encoding="utf-8")
            result = run_benchmark(root, repetitions=1, task_runner=lambda *_: [
                {"status": "done", "meta": {"exact_match": True}, "source": "built"},
                {"status": "done", "meta": {"exact_match": False}, "source": "library"},
            ])
        self.assertEqual(result["tasks_passed"], 2)
        self.assertEqual(result["exact_matches"], 1)
        self.assertEqual(result["exact_match_rate"], 0.5)
        self.assertIn("cannot_measure", result["scope"])


if __name__ == "__main__":
    unittest.main()
