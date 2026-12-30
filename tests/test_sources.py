"""The free source search: normalisation, caps, and honest failure.

Every test here replays a recorded HTTP response from tests/fixtures/sources, so
the suite never opens a socket. The recorded transport raises on any URL it was
not given, which is what proves a test stayed offline. The one exception is the
live smoke test at the bottom, which is skipped unless ARM_LIVE_TESTS=1 and the
network is actually reachable.
"""

import json
import os
import socket
import unittest
from pathlib import Path

from arm.runner import run_task
from arm.sources import (
    RESULT_KEYS,
    GitHubSource,
    HuggingFaceSource,
    PyPISource,
    Response,
    SourceSearch,
    SourceUnreachable,
    query_for,
    rate_limit,
    terms,
)
from tests.helpers import make_root

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sources"

NEED = {
    "capability": "dedupe lines of text",
    "keywords": ["dedupe", "unique", "duplicates", "lines", "list"],
    "params": {"ignore_case": True, "keep": "first"},
}


def recorded(name) -> Response:
    envelope = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return Response(envelope["status"], envelope["headers"],
                    json.dumps(envelope["body"]).encode("utf-8"))


def response(status, body=None, headers=None) -> Response:
    return Response(status, headers or {}, json.dumps(body or {}).encode("utf-8"))


class RecordedTransport:
    """Serves recorded responses by URL prefix. Anything else is a test failure."""

    def __init__(self, routes):
        self.routes = list(routes)
        self.calls = []

    def get(self, url, timeout=None, headers=None):
        self.calls.append(url)
        for prefix, answer in self.routes:
            if url.startswith(prefix):
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise AssertionError(f"unexpected URL in an offline test: {url}")

    def urls(self, prefix):
        return [url for url in self.calls if url.startswith(prefix)]


def all_sources():
    return [
        ("https://api.github.com/search/code", recorded("github_code_search.json")),
        ("https://api.github.com/search/repositories", recorded("github_repositories.json")),
        ("https://pypi.org/pypi/dedupe", recorded("pypi_dedupe.json")),
        ("https://pypi.org/pypi/", recorded("pypi_missing.json")),
        ("https://huggingface.co/api/models", recorded("huggingface_models.json")),
        ("https://huggingface.co/api/datasets", recorded("huggingface_datasets.json")),
    ]


class NormalisationTests(unittest.TestCase):
    def test_every_result_has_the_same_five_fields(self):
        transport = RecordedTransport(all_sources())
        search = SourceSearch(transport=transport).search(NEED)
        self.assertTrue(search["results"])
        for item in search["results"]:
            self.assertEqual(set(item), set(RESULT_KEYS), item)
            self.assertIn(item["source"], ("github", "pypi", "huggingface"))
            self.assertTrue(item["url"].startswith("https://"))

    def test_github_repository_results_carry_the_spdx_licence(self):
        transport = RecordedTransport(all_sources())
        results, state = GitHubSource(transport=transport).search(NEED)
        self.assertEqual(state["status"], "ok")
        self.assertEqual(state["code_search"], "skipped")
        self.assertIn("token", state["code_search_reason"])
        self.assertTrue(any(item["licence"] == "MIT" for item in results), results)
        self.assertTrue(all(item["source"] == "github" for item in results))

    def test_github_code_search_is_not_attempted_without_a_token(self):
        transport = RecordedTransport(all_sources())
        GitHubSource(transport=transport).search(NEED)
        self.assertEqual(transport.urls("https://api.github.com/search/code"), [])

    def test_github_code_search_runs_with_a_token(self):
        transport = RecordedTransport([
            ("https://api.github.com/search/code",
             response(200, {"items": [{
                 "repository": {"full_name": "dedupeio/dedupe"},
                 "path": "dedupe/core.py",
                 "html_url": "https://github.com/dedupeio/dedupe/blob/main/dedupe/core.py",
                 "name": "core.py",
             }]})),
            ("https://api.github.com/search/repositories", recorded("github_repositories.json")),
        ])
        results, state = GitHubSource(transport=transport, token="test-token").search(NEED)
        self.assertEqual(state["code_search"], "ok")
        self.assertIn("dedupeio/dedupe:dedupe/core.py", [item["name"] for item in results])

    def test_pypi_prefers_the_classifier_over_the_full_licence_text(self):
        transport = RecordedTransport(all_sources())
        results, state = PyPISource(transport=transport).search(NEED)
        self.assertEqual(state["status"], "ok")
        dedupe = [item for item in results if item["name"] == "dedupe"][0]
        self.assertEqual(dedupe["licence"], "MIT License")
        self.assertEqual(dedupe["url"], "https://pypi.org/project/dedupe/")
        self.assertNotIn("\n", dedupe["description"])

    def test_pypi_prefers_a_declared_licence_expression(self):
        transport = RecordedTransport([("https://pypi.org/pypi/dedupe", response(200, {"info": {
            "name": "dedupe", "version": "9.9", "summary": "  a   summary ",
            "license": "the whole licence text, long enough that it is not a name",
            "license_expression": "MIT OR Apache-2.0",
            "classifiers": ["License :: OSI Approved :: MIT License"],
            "project_url": "https://pypi.org/project/dedupe/",
        }})),
            ("https://pypi.org/pypi/", recorded("pypi_missing.json")),
        ])
        results, _ = PyPISource(transport=transport).search(NEED)
        self.assertEqual(results[0]["licence"], "MIT OR Apache-2.0")
        self.assertEqual(results[0]["description"], "a summary")

    def test_pypi_reports_a_missing_package_without_failing(self):
        transport = RecordedTransport([("https://pypi.org/pypi/", recorded("pypi_missing.json"))])
        results, state = PyPISource(transport=transport).search(NEED)
        self.assertEqual(results, [])
        self.assertEqual(state["status"], "empty")
        self.assertEqual(set(state["lookups"].values()), {"not_found"})

    def test_huggingface_reads_the_licence_out_of_the_tags(self):
        transport = RecordedTransport(all_sources())
        results, state = HuggingFaceSource(transport=transport).search(NEED)
        self.assertEqual(state["status"], "ok")
        model = [item for item in results if item["name"] == "EleutherAI/pythia-70m-deduped"][0]
        self.assertEqual(model["licence"], "apache-2.0")
        self.assertEqual(model["url"], "https://huggingface.co/EleutherAI/pythia-70m-deduped")
        dataset = [item for item in results if item["source"] == "huggingface"
                   and "/datasets/" in item["url"]][0]
        self.assertTrue(dataset["url"].startswith("https://huggingface.co/datasets/"))

    def test_limit_caps_the_results_and_reaches_the_request(self):
        transport = RecordedTransport(all_sources())
        results, _ = GitHubSource(transport=transport, limit=2).search(NEED)
        self.assertEqual(len(results), 2)
        self.assertIn("per_page=2", transport.urls("https://api.github.com/search/repositories")[0])

    def test_the_query_is_one_specific_word_not_a_phrase(self):
        self.assertEqual(query_for(NEED), "dedupe")
        self.assertEqual(terms(NEED)[:3], ["dedupe", "unique", "duplicates"])


class FailureTests(unittest.TestCase):
    def test_a_spent_quota_is_reported_as_rate_limited(self):
        transport = RecordedTransport([
            ("https://api.github.com/search/repositories", recorded("github_rate_limited.json")),
        ])
        results, state = GitHubSource(transport=transport, token="test-token").search(NEED)
        self.assertEqual(results, [])
        self.assertEqual(state["status"], "rate_limited")
        self.assertIn("quota", state["reason"])
        self.assertIsInstance(state["retry_after_seconds"], int)
        self.assertIsNotNone(state["reset_at"])
        self.assertEqual(state["code_search"], "skipped")
        self.assertIn("did not get through", state["code_search_reason"])

    def test_rate_limit_reading_tells_a_quota_stop_from_a_plain_refusal(self):
        quota = rate_limit(Response(403, {"x-ratelimit-remaining": "0",
                                          "x-ratelimit-reset": "1798600504"}, b""))
        self.assertIsNotNone(quota)
        self.assertIsNone(rate_limit(Response(403, {"x-ratelimit-remaining": "5"}, b"")))
        self.assertEqual(rate_limit(Response(429, {"retry-after": "60"}, b""))["retry_after_seconds"], 60)

    def test_an_unreachable_source_is_named_and_the_others_still_answer(self):
        routes = all_sources()
        routes[1] = ("https://api.github.com/search/repositories", SourceUnreachable("timed out"))
        transport = RecordedTransport(routes)
        search = SourceSearch(transport=transport).search(NEED)
        self.assertEqual(search["sources"]["github"]["status"], "unreachable")
        self.assertIn("timed out", search["sources"]["github"]["reason"])
        self.assertNotIn("github", search["searched"])
        self.assertEqual(search["searched"], ["pypi", "huggingface"])
        self.assertTrue(search["results"])
        self.assertIn("github unreachable", search["reason"])

    def test_an_http_error_is_reported_with_its_code(self):
        routes = [("https://pypi.org/pypi/", Response(500, {}, b""))]
        results, state = PyPISource(transport=RecordedTransport(routes)).search(NEED)
        self.assertEqual(results, [])
        self.assertEqual(state["status"], "http_error")
        self.assertIn("500", state["reason"])

    def test_when_nothing_answers_the_search_says_so(self):
        routes = [
            ("https://api.github.com/search/", SourceUnreachable("dns failure")),
            ("https://pypi.org/pypi/", SourceUnreachable("connection refused")),
            ("https://huggingface.co/api/", SourceUnreachable("timed out")),
        ]
        search = SourceSearch(transport=RecordedTransport(routes)).search(NEED)
        self.assertEqual(search["results"], [])
        self.assertEqual(search["searched"], [])
        self.assertTrue(search["reason"].startswith("no source answered"), search["reason"])
        self.assertEqual({state["status"] for state in search["sources"].values()}, {"unreachable"})

    def test_offline_mode_contacts_nothing_and_says_so(self):
        transport = RecordedTransport([])
        search = SourceSearch(transport=transport, offline=True).search(NEED)
        self.assertFalse(search["enabled"])
        self.assertEqual(search["results"], [])
        self.assertEqual(transport.calls, [])
        self.assertEqual({state["status"] for state in search["sources"].values()}, {"skipped"})
        self.assertIn("offline", search["reason"])

    def test_a_source_that_is_not_configured_is_absent_rather_than_guessed(self):
        search = SourceSearch(transport=RecordedTransport(all_sources()),
                              sources=[PyPISource(transport=RecordedTransport(all_sources()))]).search(NEED)
        self.assertEqual(list(search["sources"]), ["pypi"])


class HarnessTests(unittest.TestCase):
    def test_the_runner_logs_what_each_source_said_and_carries_on(self):
        root = make_root()
        transport = RecordedTransport(all_sources())
        result = run_task(root / "tasks" / "001-dedupe-supplier-emails.task.json",
                          root=root, source_search=SourceSearch(transport=transport))
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["source"], "built")

        rows = [json.loads(line) for line in
                (root / "logs" / "attempts.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        record = [row for row in rows if row["step"] == "source_search"][0]
        self.assertTrue(record["wired"])
        self.assertTrue(record["enabled"])
        self.assertEqual(record["query"], "dedupe")
        self.assertEqual(record["sources"],
                         {"github": "ok", "pypi": "ok", "huggingface": "ok"})
        self.assertGreater(record["results"], 0)


@unittest.skipUnless(os.environ.get("ARM_LIVE_TESTS") == "1",
                     "set ARM_LIVE_TESTS=1 to run the live smoke test")
class LiveSmokeTests(unittest.TestCase):
    def test_the_real_sources_answer(self):
        try:
            socket.create_connection(("api.github.com", 443), timeout=3).close()
        except OSError as exc:
            self.skipTest(f"no network: {exc}")

        search = SourceSearch(limit=2, timeout=10, offline=False).search(NEED)
        self.assertTrue(search["enabled"])
        self.assertIn("github", search["sources"])
        github = search["sources"]["github"]
        self.assertIn(github["status"], ("ok", "empty", "rate_limited"), github["reason"])
        self.assertTrue(search["searched"], search["reason"])
        for item in search["results"]:
            self.assertEqual(set(item), set(RESULT_KEYS), item)


if __name__ == "__main__":
    unittest.main()
