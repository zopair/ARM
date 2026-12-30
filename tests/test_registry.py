"""The provider registry: adapters, rotation, and the switch.

Every test is fixture-based. A fake transport returns a recorded body, so the
tests need no network and no key, and the rotation is driven by a fixed clock.
"""

import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from arm.providers import adapters, registry
from arm.providers.base import ProviderError as HarnessProviderError
from arm.providers.contract import (MAX_COOLDOWN_SECONDS, AuthFailed, BadResponse,
                                    ProviderConfiguration, ProviderError_, QuotaExhausted,
                                    RateLimited)
from arm.providers.registry_provider import RegistryProvider, ledger_snapshot
from arm.providers.rotation import Ledger, budget_id, choose, next_reset, window_key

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


def real_calls(provider):
    """The entries that were an actual request; a skip for a missing key is not one."""
    return [entry for entry in provider.call_log if "model" in entry]


def spec(provider_id="groq"):
    return registry.find(provider_id)


class OpenAIChatTests(unittest.TestCase):
    def test_the_request_shape_and_the_answer(self):
        transport = FakeTransport([(200, fixture("openai_ok.json"))])
        completion = adapters.openai_chat(spec(), prompt="write it", model="openai/gpt-oss-120b",
                                          key="k-123", transport=transport)
        call = transport.calls[0]
        self.assertEqual(call["url"], "https://api.groq.com/openai/v1/chat/completions")
        self.assertEqual(call["headers"]["Authorization"], "Bearer k-123")
        self.assertEqual(call["payload"]["model"], "openai/gpt-oss-120b")
        self.assertEqual(call["payload"]["messages"][0]["content"], "write it")
        self.assertIn("strip_blank_lines.py", completion.text)
        self.assertEqual((completion.tokens_in, completion.tokens_out), (120, 80))
        self.assertEqual(completion.provider, "groq")

    def test_a_bad_key_is_an_auth_error(self):
        transport = FakeTransport([(401, fixture("error_401.json"))])
        with self.assertRaises(AuthFailed):
            adapters.openai_chat(spec(), prompt="x", model="m", key="k", transport=transport)

    def test_a_rate_limit_is_a_quota_error(self):
        transport = FakeTransport([(429, fixture("error_429.json"))])
        with self.assertRaises(QuotaExhausted) as caught:
            adapters.openai_chat(spec(), prompt="x", model="m", key="k", transport=transport)
        self.assertIn("Rate limit", str(caught.exception))

    def test_a_server_error_is_typed_but_not_a_quota(self):
        transport = FakeTransport([(500, fixture("error_500.json"))])
        with self.assertRaises(ProviderError_) as caught:
            adapters.openai_chat(spec(), prompt="x", model="m", key="k", transport=transport)
        self.assertNotIsInstance(caught.exception, QuotaExhausted)

    def test_an_unreadable_answer_is_a_bad_response(self):
        transport = FakeTransport([(200, fixture("malformed.json"))])
        with self.assertRaises(BadResponse):
            adapters.openai_chat(spec(), prompt="x", model="m", key="k", transport=transport)

    def test_an_empty_answer_is_a_bad_response(self):
        transport = FakeTransport([(200, fixture("empty_answer.json"))])
        with self.assertRaises(BadResponse):
            adapters.openai_chat(spec(), prompt="x", model="m", key="k", transport=transport)


class GeminiAdapterTests(unittest.TestCase):
    def test_the_request_shape_and_the_answer(self):
        transport = FakeTransport([(200, fixture("gemini_ok.json"))])
        completion = adapters.gemini_generate(spec("gemini"), prompt="write it",
                                             model="gemini-3.5-flash-lite", key="g-1",
                                             transport=transport)
        call = transport.calls[0]
        self.assertEqual(call["url"],
                         "https://generativelanguage.googleapis.com/v1beta/models/"
                         "gemini-3.5-flash-lite:generateContent")
        self.assertEqual(call["headers"]["x-goog-api-key"], "g-1")
        self.assertEqual(call["payload"]["contents"][0]["parts"][0]["text"], "write it")
        self.assertEqual((completion.tokens_in, completion.tokens_out), (130, 90))


class RotationTests(unittest.TestCase):
    def entries(self):
        return [
            {"id": "a", "quality": 3, "capacity": {"limit": 100, "window": "day"}, "route": "own_api"},
            {"id": "b", "quality": 1, "capacity": {"limit": 100, "window": "day"}, "route": "own_api"},
            {"id": "c", "quality": 2, "capacity": None, "route": "own_api"},
        ]

    def test_the_lowest_used_over_capacity_wins(self):
        ledger = Ledger(records=[{"step": "provider_use", "provider": "a",
                                  "window": window_key("day", NOW)}])
        choice = choose(self.entries(), ledger, NOW)
        self.assertEqual(choice.provider["id"], "b")
        self.assertEqual(choice.ratio, 0.0)
        self.assertIn("lowest used/capacity", choice.reason)

    def test_equal_ratios_go_to_the_stronger_model(self):
        choice = choose(self.entries(), Ledger(), NOW)
        self.assertEqual(choice.provider["id"], "b")

    def test_a_provider_at_its_limit_leaves_the_rotation(self):
        records = [{"step": "provider_use", "provider": "b", "window": window_key("day", NOW)}] * 100
        choice = choose(self.entries(), Ledger(records=records), NOW)
        self.assertEqual(choice.provider["id"], "a")
        self.assertIn("b out for this day", choice.reason)

    def test_an_exhausted_provider_comes_back_after_its_reset(self):
        later = NOW + timedelta(days=1, minutes=1)
        records = [{"step": "provider_exhausted", "provider": "b",
                    "window": window_key("day", NOW),
                    "reset_at": next_reset("day", NOW).isoformat(timespec="seconds"),
                    "reason": "429"}]
        before = choose(self.entries(), Ledger(records=records), NOW)
        self.assertNotEqual(before.provider["id"], "b")
        after = choose(self.entries(), Ledger(records=records), later)
        self.assertEqual(after.provider["id"], "b")

    def test_an_uncounted_provider_is_the_last_resort(self):
        records = [{"step": "provider_use", "provider": "a", "window": window_key("day", NOW)}] * 100
        records += [{"step": "provider_use", "provider": "b", "window": window_key("day", NOW)}] * 100
        choice = choose(self.entries(), Ledger(records=records), NOW)
        self.assertEqual(choice.provider["id"], "c")
        self.assertIsNone(choice.ratio)
        self.assertIn("no provider with a counted capacity", choice.reason)

    def test_nothing_available_says_why(self):
        records = [{"step": "provider_use", "provider": "a", "window": window_key("day", NOW)}] * 100
        records += [{"step": "provider_use", "provider": "b", "window": window_key("day", NOW)}] * 100
        choice = choose([entry for entry in self.entries() if entry["id"] != "c"],
                        Ledger(records=records), NOW)
        self.assertIsNone(choice.provider)
        self.assertIn("no provider is available", choice.reason)

    def test_the_month_window_and_its_reset(self):
        self.assertEqual(window_key("month", NOW), "2026-12")
        self.assertEqual(next_reset("month", NOW).date().isoformat(), "2027-01-01")
        self.assertEqual(next_reset("day", NOW).date().isoformat(), "2026-12-31")

    def test_the_ledger_counts_only_its_own_window(self):
        records = [{"step": "provider_use", "provider": "a", "window": "2026-12-29"},
                   {"step": "provider_use", "provider": "a", "window": "2026-12-30"}]
        self.assertEqual(Ledger(records=records).used("a", "day", NOW), 1)


class RegistryProviderTests(unittest.TestCase):
    def provider(self, responses, **kwargs):
        transport = FakeTransport(responses)
        kwargs.setdefault("keys", {"groq": "k-groq", "cohere": "k-cohere", "gemini": "k-gemini"})
        kwargs.setdefault("now", lambda: NOW)
        provider = RegistryProvider(transport=transport, **kwargs)
        return provider, transport

    def test_a_build_goes_through_the_rotation(self):
        provider, transport = self.provider([(200, fixture("openai_ok.json"))])
        build = provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertEqual(build.name, "strip_blank_lines")
        self.assertEqual(build.entry, "run")
        self.assertIn("registry", build.source)
        self.assertEqual(provider.calls, 1)
        self.assertEqual(real_calls(provider)[0]["provider"], "cohere")
        self.assertIn("lowest used/capacity", real_calls(provider)[0]["reason"])

    def test_a_quota_answer_switches_provider_and_says_so(self):
        provider, transport = self.provider([(429, fixture("error_429.json")),
                                            (200, fixture("openai_ok.json"))])
        build = provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertEqual(build.name, "strip_blank_lines")
        self.assertEqual(len(transport.calls), 2)
        first, second = real_calls(provider)
        self.assertEqual(first["outcome"], "quota")
        self.assertEqual(second["outcome"], "ok")
        self.assertNotEqual(first["provider"], second["provider"])
        self.assertTrue(any("dropped: quota" in switch for switch in second["switches"]))

    def test_a_refused_key_takes_that_provider_out_for_the_rest_of_the_run(self):
        provider, transport = self.provider([(401, fixture("error_401.json")),
                                            (200, fixture("openai_ok.json"))])
        provider.build(NEED, acceptance=ACCEPTANCE)
        first_provider = real_calls(provider)[0]["provider"]
        provider.rebuild(NEED, acceptance=ACCEPTANCE, previous="x")
        providers_used = [entry["provider"] for entry in real_calls(provider)]
        self.assertEqual(providers_used.count(first_provider), 1)

    def test_the_rotation_persists_its_counters_in_the_log(self):
        provider, _ = self.provider([(200, fixture("openai_ok.json"))])

        class FakeLog:
            def __init__(self):
                self.records = []
                self.path = Path("/tmp/fake-attempts.jsonl")

            def read(self):
                return list(self.records)

            def append(self, task_id, step, **fields):
                self.records.append({"task": task_id, "step": step, **fields})

        log = FakeLog()
        provider.attach("001", log)
        provider.build(NEED, acceptance=ACCEPTANCE)
        uses = [record for record in log.records if record["step"] == "provider_use"]
        self.assertEqual(len(uses), 1)
        self.assertEqual(uses[0]["window"], "2026-12")

    def test_the_cap_and_the_reserved_call_hold_across_providers(self):
        provider, _ = self.provider([(200, fixture("openai_ok.json"))], max_calls=2)
        provider.reserve_calls(1)
        provider.build(NEED, acceptance=ACCEPTANCE)
        with self.assertRaises(Exception) as caught:
            provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertIn("held for the reduced route", str(caught.exception))
        provider.release_reservation()
        provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertEqual(provider.calls, 2)

    def test_a_provider_without_a_key_is_never_called(self):
        provider, transport = self.provider([(200, fixture("gemini_ok.json"))],
                                           keys={"gemini": "k-gemini"})
        build = provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertEqual(build.name, "strip_blank_lines")
        skipped = [entry["provider"] for entry in provider.call_log if entry["outcome"] == "no_key"]
        self.assertIn("cohere", skipped)
        self.assertIn("groq", skipped)
        self.assertFalse([call for call in transport.calls if "cohere" in call["url"]])
        self.assertEqual(len(transport.calls), 1)
        self.assertIn("generativelanguage", transport.calls[0]["url"])


class SnapshotTests(unittest.TestCase):
    def test_the_snapshot_shows_used_and_ratio(self):
        records = [{"step": "provider_use", "provider": "cohere", "window": "2026-12"}] * 10
        rows = ledger_snapshot(registry.entries(), records, now=NOW)
        cohere = [row for row in rows if row["provider"] == "cohere"][0]
        self.assertEqual(cohere["used"], 10)
        self.assertEqual(cohere["ratio"], 0.01)
        gemini = [row for row in rows if row["provider"] == "gemini"][0]
        self.assertNotIn("used", gemini)


class EndpointTemplateTests(unittest.TestCase):
    """Cloudflare's URL carries the account id; a missing one is a typed error, not a KeyError."""

    def test_the_cloudflare_endpoint_fills_the_account_id_from_the_environment(self):
        transport = FakeTransport([(200, fixture("openai_ok.json"))])
        completion = adapters.openai_chat(spec("cloudflare"), prompt="x",
                                          model="@cf/openai/gpt-oss-120b", key="k-cf",
                                          transport=transport,
                                          environ={"CLOUDFLARE_ACCOUNT_ID": "acct-42"})
        self.assertEqual(transport.calls[0]["url"],
                         "https://api.cloudflare.com/client/v4/accounts/acct-42/ai/v1/"
                         "chat/completions")
        self.assertEqual(completion.provider, "cloudflare")

    def test_the_cloudflare_endpoint_without_the_account_id_is_a_typed_provider_error(self):
        with self.assertRaises(ProviderConfiguration) as caught:
            adapters.openai_chat(spec("cloudflare"), prompt="x", model="m", key="k",
                                 transport=FakeTransport([(200, fixture("openai_ok.json"))]),
                                 environ={})
        self.assertIsInstance(caught.exception, ProviderError_)
        self.assertNotIsInstance(caught.exception, QuotaExhausted)
        self.assertIn("CLOUDFLARE_ACCOUNT_ID", str(caught.exception))

    def test_the_provider_config_fills_a_placeholder_before_the_environment(self):
        url = adapters._endpoint(spec("cloudflare"), "m",
                                 config={"CLOUDFLARE_ACCOUNT_ID": "acct-7"},
                                 environ={"CLOUDFLARE_ACCOUNT_ID": "acct-env"})
        self.assertIn("/accounts/acct-7/", url)

    def test_a_provider_missing_its_endpoint_value_is_dropped_and_the_run_goes_on(self):
        # the shipped Cloudflare entry is uncounted, so the rotation only reaches it
        # last; give it a counted capacity here so it is the one it tries first
        broken = dict(spec("cloudflare"))
        broken["capacity"] = {"limit": 10, "unit": "requests", "window": "day"}
        broken["quality"] = 1
        transport = FakeTransport([(200, fixture("openai_ok.json"))])
        provider = RegistryProvider(entries=[broken, spec("groq")],
                                    keys={"cloudflare": "k-cf", "groq": "k-groq"},
                                    transport=transport, now=lambda: NOW, environ={})
        build = provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertEqual(build.name, "strip_blank_lines")
        calls = real_calls(provider)
        self.assertEqual(calls[0]["provider"], "cloudflare")
        self.assertEqual(calls[0]["outcome"], "error")
        self.assertIn("CLOUDFLARE_ACCOUNT_ID", calls[0]["detail"])
        self.assertEqual(calls[-1]["provider"], "groq")
        self.assertEqual(calls[-1]["outcome"], "ok")
        self.assertEqual(len(transport.calls), 1)


class SharedBudgetTests(unittest.TestCase):
    """groq and groq-qwen are one key and one allowance: 100 a day, not 100 each."""

    def test_the_two_groq_entries_carry_one_budget_id(self):
        self.assertEqual(budget_id(spec("groq")), budget_id(spec("groq-qwen")))
        self.assertNotEqual(budget_id(spec("groq")), budget_id(spec("cohere")))

    def spent(self, uses: dict) -> Ledger:
        """A ledger written the way the provider writes it: each use on its entry's budget."""
        ledger = Ledger()
        for provider_id, count in uses.items():
            for _ in range(count):
                ledger.record_use(provider_id, "day", NOW, budget=budget_id(spec(provider_id)))
        return ledger

    def test_a_hundred_uses_across_both_entries_spend_the_one_allowance(self):
        ledger = self.spent({"groq": 50, "groq-qwen": 50})
        self.assertEqual(ledger.used("groq", "day", NOW), 100)
        choice = choose([spec("groq"), spec("groq-qwen")], ledger, NOW)
        self.assertIsNone(choice.provider)
        self.assertIn("groq out for this day", choice.reason)
        self.assertIn("groq-qwen out for this day", choice.reason)

    def test_a_task_cannot_spend_the_groq_allowance_twice(self):
        provider = RegistryProvider(entries=[spec("groq"), spec("groq-qwen")],
                                    keys={"groq": "k-groq"},
                                    transport=FakeTransport([(200, fixture("openai_ok.json"))]),
                                    now=lambda: NOW, ledger=self.spent({"groq": 60, "groq-qwen": 40}))
        with self.assertRaises(HarnessProviderError) as caught:
            provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertIn("no provider is available", str(caught.exception))

    def test_a_use_record_from_before_the_shared_budget_still_counts(self):
        records = [{"step": "provider_use", "provider": "groq",
                    "window": window_key("day", NOW)}] * 100
        self.assertEqual(Ledger(records=records).used("groq", "day", NOW), 100)


class RateLimitTests(unittest.TestCase):
    """A short retry is a cooldown; only a real exhaustion takes the window."""

    def test_a_short_retry_after_is_a_rate_limit_not_a_quota(self):
        transport = FakeTransport([(429, fixture("error_429.json"), {"retry-after": "20"})])
        with self.assertRaises(RateLimited) as caught:
            adapters.openai_chat(spec(), prompt="x", model="m", key="k", transport=transport)
        self.assertEqual(caught.exception.retry_after, 20)

    def test_a_429_that_names_the_daily_limit_is_a_quota_exhaustion(self):
        body = json.dumps({"error": {"message": "Rate limit reached on requests per day (RPD): "
                                                "Limit 100, Used 100, Requested 1"}})
        transport = FakeTransport([(429, body, {"retry-after": "20"})])
        with self.assertRaises(QuotaExhausted):
            adapters.openai_chat(spec(), prompt="x", model="m", key="k", transport=transport)

    def test_a_429_with_a_reset_header_and_no_retry_is_an_exhaustion(self):
        transport = FakeTransport([(429, fixture("error_429.json"),
                                    {"x-ratelimit-reset-requests": "1m0s"})])
        with self.assertRaises(QuotaExhausted) as caught:
            adapters.openai_chat(spec(), prompt="x", model="m", key="k", transport=transport)
        self.assertIsNotNone(caught.exception.reset_at)

    def test_a_retry_after_longer_than_the_cap_is_cut_to_the_cap(self):
        transport = FakeTransport([(429, fixture("error_429.json"), {"retry-after": "7200"})])
        with self.assertRaises(RateLimited) as caught:
            adapters.openai_chat(spec(), prompt="x", model="m", key="k", transport=transport)
        self.assertEqual(caught.exception.retry_after, MAX_COOLDOWN_SECONDS)


class CooldownTests(unittest.TestCase):
    """A burst 429 costs the provider a wait, not its whole window."""

    def clock(self):
        state = {"now": NOW}

        def now():
            return state["now"]

        def sleep(seconds):
            state["now"] = state["now"] + timedelta(seconds=seconds)

        return state, now, sleep

    def test_a_burst_429_cools_the_provider_and_lets_it_back_in_the_same_run(self):
        state, now, sleep = self.clock()
        transport = FakeTransport([(429, fixture("error_429.json"), {"retry-after": "20"}),
                                   (200, fixture("openai_ok.json"))])
        provider = RegistryProvider(entries=[spec("groq")], keys={"groq": "k-groq"},
                                    transport=transport, now=now, sleep=sleep)
        build = provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertEqual(build.name, "strip_blank_lines")
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(transport.calls[0]["url"], transport.calls[1]["url"])
        self.assertEqual(provider.calls, 1)
        self.assertEqual(state["now"], NOW + timedelta(seconds=20))
        steps = [record["step"] for record in provider.ledger.records]
        self.assertIn("provider_cooldown", steps)
        self.assertNotIn("provider_exhausted", steps)
        cooldown = [r for r in provider.ledger.records if r["step"] == "provider_cooldown"][0]
        self.assertEqual(cooldown["provider"], "groq")
        self.assertEqual(cooldown["seconds"], 20.0)
        self.assertEqual(cooldown["until"],
                         (NOW + timedelta(seconds=20)).isoformat(timespec="seconds"))

    def test_a_real_exhaustion_keeps_the_provider_out_for_its_window(self):
        state, now, sleep = self.clock()
        body = json.dumps({"error": {"message": "You exceeded your current quota for this "
                                                "project: requests per month"}})
        transport = FakeTransport([(429, body), (200, fixture("openai_ok.json"))])
        provider = RegistryProvider(entries=[spec("cohere"), spec("groq")],
                                    keys={"cohere": "k-cohere", "groq": "k-groq"},
                                    transport=transport, now=now, sleep=sleep)
        provider.build(NEED, acceptance=ACCEPTANCE)
        first, second = real_calls(provider)
        self.assertEqual((first["provider"], first["outcome"]), ("cohere", "quota"))
        self.assertEqual((second["provider"], second["outcome"]), ("groq", "ok"))
        exhausted = [r for r in provider.ledger.records if r["step"] == "provider_exhausted"]
        self.assertEqual(exhausted[0]["provider"], "cohere")
        self.assertEqual(exhausted[0]["reset_at"],
                         next_reset("month", NOW).isoformat(timespec="seconds"))
        self.assertFalse([r for r in provider.ledger.records if r["step"] == "provider_cooldown"])
        self.assertEqual(state["now"], NOW)

    def test_a_cooling_provider_is_skipped_while_another_can_answer(self):
        state, now, sleep = self.clock()
        transport = FakeTransport([(429, fixture("error_429.json"), {"retry-after": "60"}),
                                   (200, fixture("openai_ok.json"))])
        provider = RegistryProvider(entries=[spec("cohere"), spec("groq")],
                                    keys={"cohere": "k-cohere", "groq": "k-groq"},
                                    transport=transport, now=now, sleep=sleep)
        provider.build(NEED, acceptance=ACCEPTANCE)
        first, second = real_calls(provider)
        self.assertEqual(first["provider"], "cohere")
        self.assertEqual(first["outcome"], "cooling")
        self.assertEqual(second["provider"], "groq")
        self.assertEqual(second["outcome"], "ok")
        self.assertEqual(state["now"], NOW)
        self.assertEqual(provider.calls, 1)

    def test_a_second_429_from_the_same_budget_ends_its_turn(self):
        state, now, sleep = self.clock()
        transport = FakeTransport([(429, fixture("error_429.json"), {"retry-after": "20"})])
        provider = RegistryProvider(entries=[spec("groq")], keys={"groq": "k-groq"},
                                    transport=transport, now=now, sleep=sleep)
        with self.assertRaises(HarnessProviderError) as caught:
            provider.build(NEED, acceptance=ACCEPTANCE)
        self.assertIn("no provider is available", str(caught.exception))
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(state["now"], NOW + timedelta(seconds=20))


if __name__ == "__main__":
    unittest.main()
