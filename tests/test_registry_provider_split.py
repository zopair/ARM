"""Regression tests for the extracted registry provider rotation and requests."""

import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from arm.architecture import inspect_architecture
from arm.providers import registry
from arm.providers.base import ProviderError
from arm.providers.registry_provider import RegistryProvider, ledger_snapshot
from arm.providers.rotation_call import RotationCaller
from arm.providers.tool_requests import build_result, parse_tool

REPO = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "providers"
NOW = datetime(2026, 12, 30, 9, 0, tzinfo=timezone.utc)
NEED = {"capability": "strip blank lines", "keywords": ["blank", "lines"], "params": {}}
ACCEPTANCE = {"input": {"path": "fixtures/x.txt", "format": "text/plain"},
              "output": {"path": "x.out.txt", "format": "text/plain"},
              "success": ["every blank line is gone"], "input_sample": "a\n\nb\n"}


def fixture(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, headers, payload, timeout):
        self.calls.append({"url": url, "headers": dict(headers),
                           "payload": json.loads(payload), "timeout": timeout})
        if len(self.responses) > 1:
            return self.responses.pop(0)
        return self.responses[0]


class SplitArchitectureTests(unittest.TestCase):
    def test_registry_provider_high_fan_out_is_gone_without_new_provider_findings(self):
        report = inspect_architecture(REPO)
        identities = {f"{item['code']}:{item['module']}" for item in report["findings"]}
        self.assertNotIn("high_fan_out:arm.providers.registry_provider", identities)
        self.assertNotIn("high_fan_out:arm.providers.rotation_call", identities)
        self.assertNotIn("high_fan_out:arm.providers.tool_requests", identities)
        self.assertNotIn("dependency_cycle:arm.providers", identities)
        modules = {item["module"]: item for item in report["modules"]}
        for name in ("arm.providers.registry_provider", "arm.providers.rotation_call",
                     "arm.providers.tool_requests"):
            self.assertLess(len(modules[name]["internal_imports"]), 4, name)


class RotationCallerSplitTests(unittest.TestCase):
    def clock(self):
        state = {"now": NOW}

        def now():
            return state["now"]

        def sleep(seconds):
            state["now"] = state["now"] + timedelta(seconds=seconds)

        return state, now, sleep

    def test_registry_provider_cools_down_and_recovers_through_rotation_caller(self):
        state, now, sleep = self.clock()
        transport = FakeTransport([(429, fixture("error_429.json"), {"retry-after": "20"}),
                                   (200, fixture("openai_ok.json"))])
        provider = RegistryProvider(entries=[registry.find("groq")], keys={"groq": "k-groq"},
                                    transport=transport, now=now, sleep=sleep)
        build = provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertEqual(build.name, "strip_blank_lines")
        self.assertEqual(provider.calls, 1)
        self.assertEqual(provider.last_model, "openai/gpt-oss-120b")
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(state["now"], NOW + timedelta(seconds=20))
        outcomes = [entry["outcome"] for entry in provider.call_log if "model" in entry]
        self.assertEqual(outcomes, ["cooling", "ok"])
        self.assertIn("provider_cooldown", [record["step"] for record in provider.ledger.records])

    def test_rotation_caller_runs_directly_and_snapshot_reads_its_ledger(self):
        transport = FakeTransport([(200, fixture("openai_ok.json"))])
        caller = RotationCaller([registry.find("groq")], keys={"groq": "k-groq"},
                                transport=transport, now=lambda: NOW)
        answer = caller.ask("write it")
        self.assertIn("strip_blank_lines.py", answer)
        self.assertEqual(caller.calls, 1)
        rows = ledger_snapshot([registry.find("groq")], caller.ledger.records, now=NOW)
        self.assertEqual(rows[0]["used"], 1)
        self.assertEqual(rows[0]["ratio"], 0.01)

    def test_bookkeeping_properties_delegate_and_reset(self):
        provider = RegistryProvider(entries=[registry.find("groq")], keys={"groq": "k-groq"},
                                    transport=FakeTransport([(200, fixture("openai_ok.json"))]),
                                    now=lambda: NOW)
        provider.reserve_calls(1)
        self.assertEqual(provider.reserved, 1)
        provider.release_reservation()
        self.assertEqual(provider.reserved, 0)
        provider.start_task("t-1")
        self.assertEqual(provider.calls, 0)
        self.assertEqual(provider.task_id, "t-1")
        self.assertEqual(provider.call_log, [])
        self.assertIn("calls=0/6", repr(provider))


class ToolRequestSplitTests(unittest.TestCase):
    def test_parse_tool_and_build_result_keep_the_build_contract(self):
        tool = parse_tool(json.dumps({
            "path": "strip_blank_lines.py",
            "contents": "def run(text, params):\n    return {'output': text}\n"}))
        result = build_result(NEED, tool, "registry")
        self.assertEqual(result.name, "strip_blank_lines")
        self.assertEqual(result.entry, "run")
        self.assertIn("via the registry provider", result.source)
        self.assertEqual(result.keywords, ["blank", "lines"])
        self.assertEqual(result.params, {})

    def test_invalid_answer_fails_and_repair_without_gate_output_is_refused(self):
        with self.assertRaises(ProviderError):
            parse_tool("not a json answer")
        provider = RegistryProvider(entries=[registry.find("groq")], keys={"groq": "k-groq"},
                                    transport=FakeTransport([(200, fixture("openai_ok.json"))]),
                                    now=lambda: NOW)
        with self.assertRaises(ProviderError) as caught:
            provider.repair(NEED, acceptance=ACCEPTANCE, failure="")
        self.assertIn("without the gate output", str(caught.exception))

    def test_escalate_uses_strong_model_and_reduce_uses_build_model(self):
        entry = dict(registry.find("groq"))
        entry["models"] = {"build": "build-model", "strong": "strong-model"}
        transport = FakeTransport([(200, fixture("openai_ok.json"))])
        provider = RegistryProvider(entries=[entry], keys={"groq": "k-groq"},
                                    transport=transport, now=lambda: NOW)
        escalated = provider.escalate(NEED, acceptance=ACCEPTANCE, code="x = 1",
                                      failure="ruff failed")
        reduced = provider.reduce(NEED, acceptance=ACCEPTANCE, failure="tests failed")
        self.assertEqual(escalated.name, "strip_blank_lines")
        self.assertEqual(reduced.name, "strip_blank_lines")
        self.assertEqual([call["payload"]["model"] for call in transport.calls],
                         ["strong-model", "build-model"])
        self.assertEqual(provider.calls, 2)


if __name__ == "__main__":
    unittest.main()
