"""Regression tests for the local module API compatibility helper."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from arm.agent_tools import module_api_check


class ModuleApiCheckTests(unittest.TestCase):
    def test_split_facade_preserves_public_definitions_through_reexports(self):
        baseline = (
            "LIMIT = 3\n"
            "class Response:\n"
            "    pass\n"
            "def terms(need):\n"
            "    return need\n"
            "def _private_helper():\n"
            "    return None\n"
        )
        candidate = (
            "from arm.source_core import LIMIT, Response\n"
            "def terms(need):\n"
            "    return need\n"
        )

        result = module_api_check.compare_sources(baseline, candidate)

        self.assertTrue(result["ok"])
        self.assertEqual(result["missing"], [])
        self.assertEqual(result["baseline_definitions"], ["LIMIT", "Response", "terms"])
        self.assertEqual(result["preserved"], ["LIMIT", "Response", "terms"])

    def test_missing_public_symbol_is_reported(self):
        baseline = "LIMIT = 3\nclass Response:\n    pass\ndef terms(need):\n    return need\n"
        candidate = "from arm.source_core import Response\nLIMIT = 3\n"

        result = module_api_check.compare_sources(baseline, candidate)

        self.assertFalse(result["ok"])
        self.assertEqual(result["missing"], ["terms"])
        self.assertEqual(result["preserved"], ["LIMIT", "Response"])

    def test_compare_files_and_cli_report_real_file_results(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            baseline = root / "baseline.py"
            candidate = root / "candidate.py"
            baseline.write_text("VALUE = 1\ndef run():\n    return VALUE\n", encoding="utf-8")
            candidate.write_text("from arm.facade import VALUE\ndef run():\n    return VALUE\n",
                                 encoding="utf-8")

            direct = module_api_check.compare_files(baseline, candidate)
            self.assertTrue(direct["ok"])
            self.assertEqual(direct["missing"], [])

            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = module_api_check.main([str(baseline), str(candidate)])
            self.assertEqual(status, 0)
            self.assertTrue(json.loads(output.getvalue())["ok"])

            candidate.write_text("VALUE = 1\n", encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = module_api_check.main([str(baseline), str(candidate)])
            self.assertEqual(status, 1)
            self.assertEqual(json.loads(output.getvalue())["missing"], ["run"])


if __name__ == "__main__":
    unittest.main()
