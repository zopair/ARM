"""The acceptance rule: mandatory benchmark, mandatory tracks, no compensation.

A candidate is accepted only when the benchmark accepts it, the tracks accept it,
nothing regressed, the execution proof passed, and the tree is intact. A missing
measurement is a refusal, never a pass.
"""
import unittest

from arm.self_development import decide

OK = {"passed": True}
GOOD_REGRESSION = {"comparison": {"accepted": True, "reasons": []}}
GOOD_BENCHMARK = {"accepted": True, "reasons": []}
GOOD_TRACKS = {"accepted": True, "reasons": [], "improved": True}


def _decide(**overrides):
    arguments = dict(integrity_violations=[], secret_findings=[], agent_execution=OK,
                     regression=GOOD_REGRESSION, benchmark_comparison=GOOD_BENCHMARK,
                     operational_ok=True, tracks=GOOD_TRACKS)
    arguments.update(overrides)
    return decide(**arguments)


class AcceptanceTest(unittest.TestCase):
    def test_everything_passing_is_accepted(self):
        decision = _decide()
        self.assertTrue(decision["accepted"])
        self.assertEqual(decision["reasons"], [])

    def test_a_track_gain_cannot_pay_for_a_benchmark_failure(self):
        decision = _decide(benchmark_comparison={"accepted": False,
                                                 "reasons": ["candidate_benchmark_incomplete"]})
        self.assertFalse(decision["accepted"])
        self.assertIn("candidate_benchmark_incomplete", decision["reasons"])

    def test_a_benchmark_pass_cannot_pay_for_a_track_refusal(self):
        decision = _decide(tracks={"accepted": False, "reasons": ["no_track_improvement"]})
        self.assertFalse(decision["accepted"])
        self.assertIn("no_track_improvement", decision["reasons"])

    def test_a_track_regression_is_a_refusal_even_with_a_gain_elsewhere(self):
        decision = _decide(tracks={"accepted": False,
                                   "reasons": ["memory_regression"], "improved": True})
        self.assertFalse(decision["accepted"])
        self.assertIn("memory_regression", decision["reasons"])

    def test_an_unmeasured_track_is_a_refusal(self):
        decision = _decide(tracks=None)
        self.assertFalse(decision["accepted"])
        self.assertIn("tracks_not_measured", decision["reasons"])

    def test_every_other_gate_still_refuses_on_its_own(self):
        for override, reason in (
            ({"integrity_violations": ["modified protected file: arm/benchmark.py"]},
             "integrity_violations"),
            ({"secret_findings": [{"path": "x"}]}, "secret_findings"),
            ({"agent_execution": {"passed": False}}, "agent_execution_unproven"),
            ({"regression": {"comparison": {"accepted": False, "reasons": ["tests_failed"]}}},
             "tests_failed"),
            ({"operational_ok": False}, "operational_import_probe_failed"),
        ):
            decision = _decide(**override)
            self.assertFalse(decision["accepted"], override)
            self.assertIn(reason, decision["reasons"])


class MeasureCycleTest(unittest.TestCase):
    def test_it_measures_both_tracks_on_the_two_trees_it_is_given(self):
        import shutil
        import tempfile
        from pathlib import Path

        from arm.tracks import measure_cycle

        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            baseline = Path(tmp) / "baseline"
            candidate = Path(tmp) / "candidate"
            shutil.copytree(root / "evaluation", baseline / "evaluation")
            shutil.copytree(root / "evaluation", candidate / "evaluation")
            shutil.copytree(root / "fixtures" / "tracks" / "library-clean",
                            candidate / "library")
            (candidate / "development").mkdir()
            (candidate / "development" / "plan.json").write_text(
                '{"tasks": [{"id": "T", "target_finding": {"id": "large_module:arm.a"},'
                ' "status": "completed", "evidence": ["arm/a.py"]}]}')
            (candidate / "arm").mkdir()
            (candidate / "arm" / "a.py").write_text("x = 1\n")
            measured = measure_cycle(root, baseline, candidate,
                                     plan_path=candidate / "development" / "plan.json")
        self.assertIn("before", measured["planning"])
        self.assertIn("after", measured["planning"])
        # the candidate's own library is the one measured for it
        self.assertGreater(measured["memory"]["after"]["metrics"]["reuse_rate"],
                           measured["memory"]["before"]["metrics"]["reuse_rate"])


if __name__ == "__main__":
    unittest.main()
