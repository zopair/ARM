"""The opencode provider: prompts, the single file rule, the cap, the guard rails.

Every test is fixture-based: a fake runner stands in for the opencode binary, so
nothing needs the binary, a network or a key. The live test runs only when the
binary is present and ARM_OPENCODE_LIVE is set.
"""

import os
import shutil
import unittest

from arm.providers import OpenCodeProvider, ProviderError
from arm.providers.opencode import CONFIG, build_prompt, build_reduced_prompt, build_repair_prompt

GOOD = '''def run(text, params=None):
    lines = [line for line in text.splitlines() if line.strip()]
    return {"output": "\\n".join(lines)}
'''

BROKEN = "def run(text, params=None)\n    return {'output': text}\n"
NO_RUN = "def helper(text):\n    return text\n"

NEED = {"capability": "strip blank lines", "keywords": ["blank", "lines"],
        "params": {"keep": "first"}}
ACCEPTANCE = {"input": {"path": "fixtures/x.txt", "format": "text/plain"},
              "output": {"path": "x.out.txt", "format": "text/plain"},
              "expected": "fixtures/x.expected.txt",
              "success": ["every blank line is gone"],
              "input_sample": "alpha\n\nbeta\n"}


class FakeRunner:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def __call__(self, *, binary, model, prompt, timeout):
        self.calls.append({"binary": binary, "model": model, "prompt": prompt, "timeout": timeout})
        if len(self.results) > 1:
            return self.results.pop(0)
        return self.results[0]


def ok(files=None, returncode=0, stderr=""):
    return {"returncode": returncode, "stdout": "", "stderr": stderr,
            "files": {"tool.py": GOOD} if files is None else files, "seconds": 1.0}


def make_provider(results, **kwargs):
    runner = FakeRunner(results)
    kwargs.setdefault("binary", "/usr/local/bin/opencode")
    kwargs.setdefault("max_calls", 4)
    provider = OpenCodeProvider(runner=runner, **kwargs)
    return provider, runner


class PromptTests(unittest.TestCase):
    def test_the_build_prompt_asks_for_one_file_and_carries_the_criteria(self):
        prompt = build_prompt(NEED, ACCEPTANCE)
        self.assertIn("tool.py", prompt)
        self.assertIn("exactly one file", prompt)
        self.assertIn("strip blank lines", prompt)
        self.assertIn("every blank line is gone", prompt)
        self.assertIn("ruff", prompt)
        self.assertIn("bandit", prompt)
        self.assertIn("alpha", prompt)

    def test_the_repair_prompt_carries_the_gate_output(self):
        prompt = build_repair_prompt(NEED, ACCEPTANCE, "x = 1\n", "== ruff ==\nF841 unused")
        self.assertIn("F841 unused", prompt)
        self.assertIn("x = 1", prompt)

    def test_the_reduced_prompt_asks_for_the_smallest_piece(self):
        prompt = build_reduced_prompt(NEED, ACCEPTANCE, "== bandit ==\nB603")
        self.assertIn("smallest", prompt)
        self.assertIn("B603", prompt)

    def test_the_config_denies_what_the_tool_must_not_do(self):
        permission = CONFIG["permission"]
        self.assertEqual(permission["bash"], "deny")
        self.assertEqual(permission["webfetch"], "deny")
        self.assertEqual(permission["external_directory"], "deny")
        self.assertEqual(permission["edit"], "allow")


class BuildTests(unittest.TestCase):
    def test_one_file_becomes_a_build_result(self):
        provider, runner = make_provider([ok()])
        build = provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertEqual(build.name, "strip_blank_lines")
        self.assertEqual(build.entry, "run")
        self.assertIn("def run(text, params=None):", build.code)
        self.assertIn("opencode", build.source)
        self.assertIn("strip blank lines", build.purpose)
        self.assertEqual(build.params, NEED["params"])
        self.assertEqual(provider.calls, 1)
        self.assertEqual(runner.calls[0]["model"], provider.model)
        self.assertEqual(runner.calls[0]["timeout"], provider.timeout)

    def test_more_than_one_file_is_refused(self):
        provider, _ = make_provider([ok(files={"tool.py": GOOD, "helper.py": GOOD})])
        with self.assertRaises(ProviderError) as caught:
            provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertIn("more than one file", str(caught.exception))

    def test_no_file_is_refused(self):
        provider, _ = make_provider([ok(files={})])
        with self.assertRaises(ProviderError) as caught:
            provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertIn("wrote no Python file", str(caught.exception))

    def test_a_non_zero_exit_is_refused_with_its_output(self):
        provider, _ = make_provider([ok(returncode=2, stderr="model not found")])
        with self.assertRaises(ProviderError) as caught:
            provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertIn("exited with 2", str(caught.exception))
        self.assertIn("model not found", str(caught.exception))

    def test_python_that_does_not_parse_is_refused(self):
        provider, _ = make_provider([ok(files={"tool.py": BROKEN})])
        with self.assertRaises(ProviderError) as caught:
            provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertIn("not valid Python", str(caught.exception))

    def test_a_file_without_run_is_refused(self):
        provider, _ = make_provider([ok(files={"tool.py": NO_RUN})])
        with self.assertRaises(ProviderError) as caught:
            provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertIn("no top-level run", str(caught.exception))

    def test_a_missing_binary_fails_before_any_run(self):
        provider, runner = make_provider([ok()], binary="")
        with self.assertRaises(ProviderError) as caught:
            provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertIn("not installed", str(caught.exception))
        self.assertEqual(runner.calls, [])


class CapAndModelTests(unittest.TestCase):
    def test_the_cap_stops_a_runaway_task(self):
        provider, runner = make_provider([ok()], max_calls=2)
        provider.build(NEED, acceptance=ACCEPTANCE)
        provider.repair(NEED, acceptance=ACCEPTANCE, code=GOOD, failure="== ruff ==\nE501")
        with self.assertRaises(ProviderError) as caught:
            provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertIn("call cap reached: 2 of 2", str(caught.exception))
        self.assertEqual(len(runner.calls), 2)

    def test_a_reserved_run_is_held_back_for_the_reduced_route(self):
        provider, runner = make_provider([ok()], max_calls=2)
        provider.reserve_calls(1)
        provider.build(NEED, acceptance=ACCEPTANCE)
        with self.assertRaises(ProviderError) as caught:
            provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertIn("held for the reduced route", str(caught.exception))
        self.assertEqual(len(runner.calls), 1)
        provider.release_reservation()
        provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertEqual(len(runner.calls), 2)

    def test_the_cap_resets_for_each_task(self):
        provider, _ = make_provider([ok()], max_calls=1)
        provider.build(NEED, acceptance=ACCEPTANCE)
        provider.start_task("next")
        self.assertEqual(provider.calls, 0)
        provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertEqual(provider.calls, 1)

    def test_escalation_uses_the_stronger_model(self):
        provider, runner = make_provider([ok()], model="opencode/deepseek-v4.1-flash-free")
        provider.strong_model = "opencode/big-pickle"
        provider.escalate(NEED, acceptance=ACCEPTANCE, code=GOOD, failure="== ruff ==\nE501")
        self.assertEqual(runner.calls[0]["model"], "opencode/big-pickle")
        self.assertEqual(provider.last_model, "opencode/big-pickle")

    def test_a_repair_without_gate_output_is_refused(self):
        provider, runner = make_provider([ok()])
        with self.assertRaises(ProviderError):
            provider.repair(NEED, acceptance=ACCEPTANCE, code=GOOD, failure="")
        self.assertEqual(runner.calls, [])

    def test_the_call_log_holds_no_prompt_and_no_key(self):
        provider, _ = make_provider([ok()])
        provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertEqual(provider.call_log[0]["files"], ["tool.py"])
        self.assertNotIn("prompt", provider.call_log[0])


@unittest.skipUnless(shutil.which("opencode") and os.environ.get("ARM_OPENCODE_LIVE"),
                     "set ARM_OPENCODE_LIVE=1 with opencode installed for the live run")
class LiveTests(unittest.TestCase):
    def test_a_live_run_writes_one_tool(self):
        provider = OpenCodeProvider()
        provider.start_task("live")
        build = provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertEqual(build.entry, "run")
        self.assertLessEqual(provider.calls, provider.max_calls)


if __name__ == "__main__":
    unittest.main()
