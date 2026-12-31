"""The run summary must never let a rejection look like a success."""
import unittest

from evaluation.cycle_summary import render

REJECTED = {"accepted": False, "decision_reasons": ["no_measurable_improvement"],
            "proposal": {"changed_files": ["arm/x.py"]},
            "reference": {"sha": "abc123"}}
ACCEPTED = {"accepted": True, "decision_reasons": [], "proposal": {"changed_files": ["arm/x.py"]},
            "reference": {"sha": "def456"}}


class SummaryTest(unittest.TestCase):
    def test_a_rejection_is_labelled_a_rejection(self):
        text = render(REJECTED)
        self.assertIn("REJECTED", text)
        self.assertIn("no_measurable_improvement", text)
        self.assertIn("not a successful cycle", text)

    def test_an_acceptance_is_labelled_an_acceptance(self):
        text = render(ACCEPTED)
        self.assertIn("ACCEPTED", text)
        self.assertNotIn("not a successful cycle", text)

    def test_no_report_is_not_evaluated_rather_than_green(self):
        text = render(None)
        self.assertIn("NOT EVALUATED", text)
        self.assertNotIn("ACCEPTED", text)

    def test_the_structural_line_points_at_the_test_jobs(self):
        self.assertIn("see the test jobs", render(REJECTED))

    def test_the_evidence_sha_is_shown_when_there_is_one(self):
        self.assertIn("abc123", render(REJECTED))

    def test_a_candidate_that_changed_nothing_is_not_called_a_candidate(self):
        text = render({"accepted": False, "decision_reasons": ["no_change"],
                       "proposal": {"changed_files": []}})
        self.assertIn("produced no change", text)


if __name__ == "__main__":
    unittest.main()
