"""Regression tests for the split source-search implementation and facade."""

import json
import unittest
from pathlib import Path

from arm.architecture import inspect_architecture
from arm.sources import (
    RESULT_KEYS,
    GitHubSource,
    HuggingFaceSource,
    PyPISource,
    Response,
    SourceSearch,
    query_for,
    rate_limit,
)
from arm import source_adapters, source_core

REPO = Path(__file__).resolve().parents[1]

NEED = {
    "capability": "dedupe lines of text",
    "keywords": ["dedupe", "unique", "duplicates", "lines", "list"],
    "params": {"ignore_case": True, "keep": "first"},
}


class SplitSourceTests(unittest.TestCase):
    def test_facade_reexports_the_original_public_api(self):
        self.assertIs(GitHubSource, source_adapters.GitHubSource)
        self.assertIs(PyPISource, source_adapters.PyPISource)
        self.assertIs(HuggingFaceSource, source_adapters.HuggingFaceSource)
        self.assertIs(Response, source_core.Response)
        self.assertEqual(RESULT_KEYS, ("name", "url", "description", "licence", "source"))
        self.assertEqual(query_for(NEED), "dedupe")
        self.assertEqual(rate_limit(Response(429, {"retry-after": "60"}, b""))["retry_after_seconds"], 60)

    def test_adapters_still_search_through_the_shared_core_transport(self):
        class Transport:
            def __init__(self):
                self.urls = []

            def get(self, url, timeout=None, headers=None):
                self.urls.append(url)
                if "repositories" in url:
                    body = {
                        "total_count": 1,
                        "items": [{
                            "full_name": "dedupeio/dedupe",
                            "html_url": "https://github.com/dedupeio/dedupe",
                            "description": "dedupe records",
                            "license": {"spdx_id": "MIT"},
                        }],
                    }
                    return Response(200, {}, json.dumps(body).encode("utf-8"))
                return Response(404, {}, b"")

        transport = Transport()
        results, state = GitHubSource(transport=transport, token="").search(NEED)

        self.assertEqual(state["status"], "ok")
        self.assertEqual(state["code_search"], "skipped")
        self.assertEqual(results[0]["name"], "dedupeio/dedupe")
        self.assertEqual(results[0]["licence"], "MIT")
        self.assertEqual(len(transport.urls), 1)

    def test_source_search_keeps_offline_mode_without_contacting_transport(self):
        class NoCalls:
            def get(self, url, timeout=None, headers=None):
                raise AssertionError("offline search must not call the transport")

        search = SourceSearch(transport=NoCalls(), offline=True).search(NEED)
        self.assertFalse(search["enabled"])
        self.assertEqual(search["results"], [])
        self.assertEqual({item["status"] for item in search["sources"].values()}, {"skipped"})

    def test_split_removes_large_sources_finding_without_new_findings(self):
        report = inspect_architecture(REPO)
        identities = {
            f"{item.get('code')}:{item.get('module')}"
            for item in report.get("findings", [])
        }
        self.assertNotIn("large_module:arm.sources", identities)
        for module in ("arm.source_core", "arm.source_adapters", "arm.sources"):
            self.assertNotIn(f"large_module:{module}", identities)
            self.assertNotIn(f"high_fan_out:{module}", identities)


if __name__ == "__main__":
    unittest.main()
