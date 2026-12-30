"""Tests for structured, privacy-conscious experience retrieval."""

import unittest

from arm.learning import prior_experience
from arm.providers.toolcode import task_brief


class LearningTests(unittest.TestCase):
    def test_returns_recent_distinct_failures_for_the_same_capability(self):
        records = [
            {"step": "gates", "capability": "parse csv", "tool": "old_parser",
             "failed": ["ruff"]},
            {"step": "gates", "capability": "parse csv", "tool": "bad_parser",
             "failed": ["test", "bandit"]},
            {"step": "gates", "capability": "parse csv", "tool": "bad_parser",
             "failed": ["test", "bandit"]},
            {"step": "gates", "capability": "parse json", "tool": "json_tool",
             "failed": ["test"]},
            {"step": "gates", "capability": "parse csv", "tool": "good_parser",
             "failed": []},
        ]

        result = prior_experience(records, "PARSE CSV")

        self.assertEqual(result, [
            {"tool": "bad_parser", "failed_gates": ["bandit", "test"]},
            {"tool": "old_parser", "failed_gates": ["ruff"]},
        ])

    def test_limit_and_empty_inputs_are_respected(self):
        records = [
            {"step": "gates", "capability": "convert", "tool": f"tool_{n}",
             "failed": ["test"]}
            for n in range(4)
        ]

        self.assertEqual(len(prior_experience(records, "convert", limit=2)), 2)
        self.assertEqual(prior_experience(records, "convert", limit=0), [])
        self.assertEqual(prior_experience(records, "", limit=2), [])

    def test_raw_failure_output_is_not_returned_as_memory(self):
        records = [{
            "step": "gates",
            "capability": "convert",
            "tool": "converter",
            "failed": ["test"],
            "output": "private input and secret-like text",
        }]

        result = prior_experience(records, "convert")

        self.assertEqual(result, [{"tool": "converter", "failed_gates": ["test"]}])
        self.assertNotIn("output", result[0])

    def test_prior_experience_is_included_in_the_provider_brief(self):
        brief = task_brief(
            {"capability": "parse csv"},
            {"prior_experience": [
                {"tool": "bad_parser", "failed_gates": ["ruff", "test"]}
            ]},
        )

        self.assertIn("Relevant prior ARM experience", brief)
        self.assertIn("bad_parser previously failed: ruff, test", brief)


if __name__ == "__main__":
    unittest.main()
