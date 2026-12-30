"""The gemini provider: answer parsing, the call cap, retry and the prompts.

Every test here is fixture-based: a fake transport returns a canned API body, so
nothing needs a network or a key. The one real-model test skips without
GEMINI_API_KEY.
"""

import json
import os
import unittest
from pathlib import Path

from arm import sandbox

from arm.library import Library
from arm.providers import GeminiProvider, ProviderError
from arm.runner import run_task
from arm.providers.gemini import (
    build_prompt,
    build_reduced_prompt,
    build_repair_prompt,
    parse_tool_answer,
)
from tests.helpers import make_root

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "gemini"
KEY = "test-key-not-a-real-one-0123456789"

NEED = {
    "capability": "strip blank lines",
    "keywords": ["blank", "lines", "strip"],
    "params": {"keep": "first"},
}

ACCEPTANCE = {
    "input": {"path": "fixtures/x.txt", "format": "text/plain"},
    "output": {"path": "x.out.txt", "format": "text/plain"},
    "expected": "fixtures/x.expected.txt",
    "success": ["every blank line is gone", "the order of the rest is unchanged"],
    "input_sample": "alpha\n\nbeta\n",
}


def fixture(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeTransport:
    """Returns canned (status, body) pairs; a single pair repeats."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, headers, payload, timeout):
        self.calls.append({"url": url, "headers": dict(headers),
                           "payload": payload, "timeout": timeout})
        if len(self.responses) > 1:
            status, body = self.responses.pop(0)
        else:
            status, body = self.responses[0]
        return status, body

    def prompt(self, index=-1):
        payload = json.loads(self.calls[index]["payload"])
        return payload["contents"][0]["parts"][0]["text"]


def make_provider(responses, **kwargs):
    transport = FakeTransport(responses)
    sleeps = []
    kwargs.setdefault("api_key", KEY)
    kwargs.setdefault("max_calls", 3)
    provider = GeminiProvider(transport=transport, sleep=sleeps.append, **kwargs)
    provider.sleeps = sleeps
    return provider, transport


class ParseAnswerTests(unittest.TestCase):
    def test_a_good_answer_gives_the_name_and_the_source(self):
        tool = parse_tool_answer(fixture("answer_good.json"))
        self.assertEqual(tool["path"], "strip_blank_lines.py")
        self.assertEqual(tool["name"], "strip_blank_lines")
        self.assertIn("def run(text, params=None):", tool["contents"])

    def test_a_fenced_answer_is_unwrapped(self):
        tool = parse_tool_answer(fixture("answer_fenced.txt"))
        self.assertEqual(tool["name"], "strip_blank_lines")

    def test_python_that_does_not_parse_is_refused(self):
        with self.assertRaises(ProviderError) as caught:
            parse_tool_answer(fixture("answer_bad_python.json"))
        self.assertIn("not valid Python", str(caught.exception))

    def test_an_answer_without_run_is_refused(self):
        with self.assertRaises(ProviderError) as caught:
            parse_tool_answer(fixture("answer_no_run.json"))
        self.assertIn("no top-level run", str(caught.exception))

    def test_run_with_one_argument_is_refused(self):
        with self.assertRaises(ProviderError) as caught:
            parse_tool_answer(fixture("answer_one_arg.json"))
        self.assertIn("no top-level run", str(caught.exception))

    def test_a_path_that_escapes_the_directory_is_refused(self):
        with self.assertRaises(ProviderError) as caught:
            parse_tool_answer(fixture("answer_unsafe_path.json"))
        self.assertIn("not a plain file name", str(caught.exception))

    def test_a_path_that_is_not_a_plain_python_name_is_refused(self):
        with self.assertRaises(ProviderError) as caught:
            parse_tool_answer(fixture("answer_bad_name.json"))
        self.assertIn("lowercase letters", str(caught.exception))

    def test_empty_source_is_refused(self):
        with self.assertRaises(ProviderError):
            parse_tool_answer(fixture("answer_empty_contents.json"))

    def test_prose_instead_of_json_is_refused(self):
        with self.assertRaises(ProviderError) as caught:
            parse_tool_answer(fixture("answer_not_json.txt"))
        self.assertIn("JSON object", str(caught.exception))

    def test_an_empty_answer_is_refused(self):
        with self.assertRaises(ProviderError) as caught:
            parse_tool_answer("   ")
        self.assertIn("empty answer", str(caught.exception))


class BuildTests(unittest.TestCase):
    def test_a_good_api_answer_becomes_a_build_result(self):
        provider, transport = make_provider([(200, fixture("response_ok.json"))])
        build = provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertEqual(build.name, "strip_blank_lines")
        self.assertEqual(build.entry, "run")
        self.assertEqual(build.params, NEED["params"])
        self.assertEqual(build.keywords, NEED["keywords"])
        self.assertIn("gemini", build.source)
        self.assertIn("strip blank lines", build.purpose)
        self.assertEqual(provider.calls, 1)
        self.assertEqual(len(transport.calls), 1)

    def test_the_key_travels_in_a_header_and_never_in_the_url(self):
        provider, transport = make_provider([(200, fixture("response_ok.json"))])
        provider.build(NEED, acceptance=ACCEPTANCE)
        call = transport.calls[0]
        self.assertNotIn(KEY, call["url"])
        self.assertEqual(call["headers"]["x-goog-api-key"], KEY)
        self.assertNotIn(KEY, json.dumps(provider.call_log))
        self.assertNotIn(KEY, repr(provider))

    def test_a_blocked_prompt_fails_clearly(self):
        provider, _ = make_provider([(200, fixture("response_blocked.json"))])
        with self.assertRaises(ProviderError) as caught:
            provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertIn("refused the prompt", str(caught.exception))

    def test_an_answer_without_text_fails_clearly(self):
        provider, _ = make_provider([(200, fixture("response_no_text.json"))])
        with self.assertRaises(ProviderError) as caught:
            provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertIn("no text", str(caught.exception))
        self.assertIn("MAX_TOKENS", str(caught.exception))

    def test_a_missing_key_fails_before_any_call(self):
        provider, transport = make_provider([(200, fixture("response_ok.json"))], api_key="")
        with self.assertRaises(ProviderError) as caught:
            provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertIn("GEMINI_API_KEY", str(caught.exception))
        self.assertEqual(transport.calls, [])

    def test_the_request_timeout_is_used(self):
        provider, transport = make_provider([(200, fixture("response_ok.json"))], timeout=7)
        provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertEqual(transport.calls[0]["timeout"], 7)

    def test_plan_makes_no_call(self):
        provider, transport = make_provider([(200, fixture("response_ok.json"))])

        class Task:
            command = "strip the blank lines"
            acceptance_summary = staticmethod(lambda: {"input": {"path": "a"}})

        plan = provider.plan(Task())
        self.assertEqual(plan["provider"], "gemini")
        self.assertTrue(plan["steps"])
        self.assertEqual(transport.calls, [])
        self.assertEqual(provider.calls, 0)


class CallCapTests(unittest.TestCase):
    def test_the_cap_stops_a_quota_burning_task(self):
        provider, transport = make_provider([(429, fixture("response_429.json"))], max_calls=3)
        with self.assertRaises(ProviderError) as caught:
            provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertIn("call cap reached: 3 of 3", str(caught.exception))
        self.assertEqual(len(transport.calls), 3)
        self.assertEqual(provider.calls, 3)

    def test_the_cap_counts_retries_and_each_task_gets_its_own(self):
        provider, transport = make_provider([(429, fixture("response_429.json"))], max_calls=3)
        with self.assertRaises(ProviderError):
            provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertEqual(provider.calls, 3)
        provider.start_task("next")
        self.assertEqual(provider.calls, 0)
        self.assertEqual(provider.call_log, [])

    def test_a_reserved_call_is_held_back_for_the_reduced_route(self):
        provider, transport = make_provider([(200, fixture("response_ok.json"))], max_calls=2)
        provider.reserve_calls(1)
        provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertEqual(provider.calls, 1)
        with self.assertRaises(ProviderError) as caught:
            provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertIn("held for the reduced route", str(caught.exception))
        provider.release_reservation()
        provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertEqual(provider.calls, 2)

    def test_the_cap_message_names_the_quota(self):
        provider, _ = make_provider([(429, fixture("response_429.json"))], max_calls=2)
        with self.assertRaises(ProviderError) as caught:
            provider.build(NEED, acceptance=ACCEPTANCE)
        message = str(caught.exception)
        self.assertIn("RESOURCE_EXHAUSTED", message)
        self.assertIn("free-tier quota", message)


class RetryTests(unittest.TestCase):
    def test_a_503_is_retried_and_can_succeed(self):
        provider, transport = make_provider([(503, fixture("response_503.json")),
                                             (200, fixture("response_ok.json"))])
        build = provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertEqual(build.name, "strip_blank_lines")
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(provider.sleeps, [1.0])

    def test_the_backoff_doubles(self):
        provider, transport = make_provider([(503, fixture("response_503.json")),
                                             (503, fixture("response_503.json")),
                                             (200, fixture("response_ok.json"))],
                                            max_calls=3)
        provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertEqual(provider.sleeps, [1.0, 2.0])
        self.assertEqual(provider.call_log[-1]["status"], 200)

    def test_a_400_is_not_retried(self):
        provider, transport = make_provider([(400, fixture("response_400.json"))])
        with self.assertRaises(ProviderError) as caught:
            provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertIn("HTTP 400", str(caught.exception))
        self.assertIn("not valid", str(caught.exception))
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(provider.sleeps, [])

    def test_a_403_is_not_retried(self):
        provider, transport = make_provider([(403, fixture("response_403.json"))])
        with self.assertRaises(ProviderError):
            provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertEqual(len(transport.calls), 1)

    def test_an_error_message_never_carries_the_key(self):
        provider, _ = make_provider([(400, fixture("response_400.json"))])
        with self.assertRaises(ProviderError) as caught:
            provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertNotIn(KEY, str(caught.exception))


class PromptTests(unittest.TestCase):
    def test_the_build_prompt_carries_the_gap_and_the_acceptance(self):
        prompt = build_prompt(NEED, ACCEPTANCE)
        self.assertIn("strip blank lines", prompt)
        self.assertIn("blank, lines, strip", prompt)
        self.assertIn('"keep": "first"', prompt)
        self.assertIn("every blank line is gone", prompt)
        self.assertIn("alpha", prompt)
        self.assertIn("ruff", prompt)
        self.assertIn("bandit", prompt)
        self.assertIn('"path"', prompt)

    def test_the_build_sends_the_acceptance_to_the_api(self):
        provider, transport = make_provider([(200, fixture("response_ok.json"))])
        provider.build(NEED, acceptance=ACCEPTANCE)
        sent = transport.prompt()
        self.assertIn("the order of the rest is unchanged", sent)
        self.assertNotIn(KEY, sent)

    def test_the_repair_prompt_carries_the_exact_gate_output(self):
        prompt = build_repair_prompt(NEED, ACCEPTANCE, "def run(text, params=None):\n    pass\n",
                                     "== ruff ==\nF841 unused variable")
        self.assertIn("F841 unused variable", prompt)
        self.assertIn("def run(text, params=None):", prompt)

    def test_a_repair_without_gate_output_is_refused(self):
        provider, transport = make_provider([(200, fixture("response_ok.json"))])
        with self.assertRaises(ProviderError) as caught:
            provider.repair(NEED, acceptance=ACCEPTANCE, code="x = 1\n", failure="")
        self.assertIn("without the gate output", str(caught.exception))
        self.assertEqual(transport.calls, [])

    def test_the_reduced_prompt_asks_for_the_smallest_piece(self):
        prompt = build_reduced_prompt(NEED, ACCEPTANCE, "== bandit ==\nB603")
        self.assertIn("smallest", prompt)
        self.assertIn("B603", prompt)

    def test_escalation_uses_the_stronger_model(self):
        provider, transport = make_provider([(200, fixture("response_ok.json"))],
                                            model="gemini-2.5-flash")
        provider.strong_model = "gemini-2.5-pro"
        provider.escalate(NEED, acceptance=ACCEPTANCE, code="x = 1\n", failure="== ruff ==\nE501")
        self.assertIn("gemini-2.5-pro", transport.calls[0]["url"])
        self.assertEqual(provider.last_model, "gemini-2.5-pro")


def api_body(answer_text):
    return json.dumps({"candidates": [{"content": {"parts": [{"text": answer_text}]},
                                       "finishReason": "STOP"}]})


class RunnerTests(unittest.TestCase):
    """A bad answer is a failed build: it never reaches the sandbox or the library."""

    def test_a_non_parsing_answer_never_reaches_the_sandbox(self):
        root = make_root()
        bad = fixture("answer_bad_python.json")
        provider, transport = make_provider([(200, api_body(bad))], max_calls=2)
        calls = []
        original = sandbox.run_isolated

        def watched(**kwargs):
            calls.append(kwargs)
            return original(**kwargs)

        sandbox.run_isolated = watched
        try:
            result = run_task(root / "tasks" / "001-dedupe-supplier-emails.task.json",
                              root=root, provider=provider)
        finally:
            sandbox.run_isolated = original

        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(calls, [])
        self.assertEqual(Library(root).entries(), [])
        self.assertFalse((root / "runs" / "001-dedupe-supplier-emails" / "candidate").exists())
        report = (root / result["report"]).read_text(encoding="utf-8")
        self.assertIn("not valid Python", report)
        self.assertLessEqual(provider.calls, provider.max_calls)


@unittest.skipUnless(os.environ.get("GEMINI_API_KEY"), "GEMINI_API_KEY is not set")
class RealModelTests(unittest.TestCase):
    """One real call, only when the key is in the environment."""

    def test_a_real_build_returns_python_that_parses(self):
        import ast

        provider = GeminiProvider()
        provider.start_task("real-model-test")
        build = provider.build(NEED, acceptance=ACCEPTANCE)
        ast.parse(build.code)
        self.assertEqual(build.entry, "run")
        self.assertLessEqual(provider.calls, provider.max_calls)


if __name__ == "__main__":
    unittest.main()
