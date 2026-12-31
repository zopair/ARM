"""The OpenAI-compatible workspace provider: applies what it may, refuses what it may not.

Every test here uses a fake transport, so no network call is made and no key is
needed. The provider's job is to turn one chat answer into a small, reviewable set of
whole-file writes, and to refuse everything else.
"""
import json
import tempfile
import unittest
from pathlib import Path

from arm.providers.openai_workspace import (OpenAIWorkspaceProvider, WorkspaceWriteError,
                                            check_path, parse_writes)


def _answer(files, summary="ok"):
    return json.dumps({"files": files, "summary": summary})


def _provider(answer, environ=None):
    def transport(url, body, headers):
        return {"choices": [{"message": {"content": answer}}], "model": "fake-model"}
    return OpenAIWorkspaceProvider(transport=transport,
                                   environ=environ if environ is not None else {"GEMINI_API_KEY": "k"})


class ApplyTest(unittest.TestCase):
    def test_allowed_writes_are_applied_and_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            provider = _provider(_answer([
                {"path": "arm/runner_routes.py", "content": "x = 1\n"},
                {"path": "arm/agent_tools/new_tool.py", "content": "def f():\n    return 1\n"},
            ]))
            result = provider.evolve_architecture(tmp, "improve something")
            self.assertEqual(result["changed_files"],
                             ["arm/agent_tools/new_tool.py", "arm/runner_routes.py"])
            self.assertEqual((Path(tmp) / "arm" / "runner_routes.py").read_text(), "x = 1\n")
            self.assertEqual(result["refused"], [])
            self.assertEqual(result["model"], provider.model)

    def test_a_protected_path_is_refused_and_nothing_is_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            provider = _provider(_answer([
                {"path": "arm/benchmark.py", "content": "weight = 0\n"},
                {"path": "tests/test_existing.py", "content": "assert False\n"},
                {"path": "evaluation/planning/scenario-a.json", "content": "{}"},
                {"path": "arm/library.py", "content": "# ok\n"},
            ]))
            result = provider.evolve_architecture(tmp, "improve")
            self.assertEqual(result["changed_files"], ["arm/library.py"])
            self.assertEqual(len(result["refused"]), 3)
            self.assertFalse((Path(tmp) / "arm" / "benchmark.py").exists())

    def test_the_protected_list_is_the_gates_own_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            for relative in ("arm/evolution.py", "arm/tracks.py", "arm/import_probe.py",
                             "arm/providers/opencode.py", "requirements-dev.txt"):
                with self.assertRaises(WorkspaceWriteError, msg=relative):
                    check_path(relative, tmp)

    def test_a_path_that_escapes_the_workspace_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            for bad in ("../outside.py", "/etc/passwd", "arm/../../escape.py"):
                with self.assertRaises(WorkspaceWriteError):
                    check_path(bad, tmp)

    def test_an_empty_answer_is_a_valid_no_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            provider = _provider(_answer([], summary="no defensible change"))
            result = provider.evolve_architecture(tmp, "improve")
        self.assertEqual(result["changed_files"], [])
        self.assertEqual(result["summary"], "no defensible change")

    def test_unparseable_output_produces_no_changes_rather_than_a_guess(self):
        with tempfile.TemporaryDirectory() as tmp:
            provider = _provider("I think you should refactor arm/runner.py.")
            with self.assertRaises(WorkspaceWriteError):
                provider.evolve_architecture(tmp, "improve")
            self.assertEqual(list(Path(tmp).rglob("*.py")), [])

    def test_a_fenced_json_answer_is_accepted(self):
        payload = "```json\n" + _answer([{"path": "arm/a.py", "content": "y = 2\n"}]) + "\n```"
        parsed = parse_writes(payload)
        self.assertEqual(parsed["files"][0]["path"], "arm/a.py")


class KeyTest(unittest.TestCase):
    def test_a_missing_key_is_an_error_not_a_silent_empty_cycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            provider = _provider(_answer([]), environ={})
            with self.assertRaises(RuntimeError):
                provider.evolve_architecture(tmp, "improve")

    def test_build_is_not_silently_redirected(self):
        provider = _provider(_answer([]))
        with self.assertRaises(NotImplementedError):
            provider.build({"need": "x"})


if __name__ == "__main__":
    unittest.main()
