"""The two measurement tracks: planning quality and memory accumulation.

Each test pins one claim the tracks make: a plan is judged by what it changed,
not by what it says; a library is judged by evidence that is still valid; and no
track can stand in for the benchmark or for another track.
"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from arm.self_development import validate_candidate_integrity
from arm.tracks import (accumulation_effect, compare_tracks, memory_score,
                        planning_score)

ROOT = Path(__file__).resolve().parents[1]
SCENARIO = json.loads((ROOT / "evaluation" / "planning" / "scenario-a.json").read_text())
MEMORY_SCENARIO = json.loads((ROOT / "evaluation" / "memory" / "scenario-a.json").read_text())
GOOD_PLAN = json.loads((ROOT / "fixtures" / "tracks" / "plans" / "plan-good.json").read_text())
BAD_PLAN = json.loads((ROOT / "fixtures" / "tracks" / "plans" / "plan-bad.json").read_text())
LIBRARY = ROOT / "fixtures" / "tracks" / "library"


def _trees(tmp: Path):
    """A baseline and a candidate tree where exactly the two planned files changed."""
    baseline, candidate = tmp / "baseline", tmp / "candidate"
    for root in (baseline, candidate):
        (root / "arm" / "providers").mkdir(parents=True)
    (baseline / "arm" / "runner.py").write_text("class Runner:\n    pass\n")
    (baseline / "arm" / "providers" / "registry_provider.py").write_text("class Registry:\n    pass\n")
    (baseline / "arm" / "cli.py").write_text("def main():\n    pass\n")
    shutil.copytree(baseline, candidate, dirs_exist_ok=True)
    (candidate / "arm" / "runner.py").write_text("class Runner:\n    pass\n\nclass Step:\n    pass\n")
    (candidate / "arm" / "providers" / "registry_provider.py").write_text(
        "class Registry:\n    pass\n\nclass RegistryView:\n    pass\n")
    return baseline, candidate


def _score(plan, tmp):
    baseline, candidate = _trees(tmp)
    return planning_score(SCENARIO["architecture"], SCENARIO["protection_rules"], plan,
                          tree_root=candidate, baseline_root=baseline)


class PlanningTrackTest(unittest.TestCase):
    def test_a_plan_that_does_the_work_and_names_it_scores_full(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = _score(GOOD_PLAN, Path(tmp))
        self.assertEqual(result["metrics"], {"discovery": 1.0, "prioritisation": 1.0,
                                             "cancellation": 1.0, "execution": 1.0})
        self.assertEqual(result["total"], 1.0)
        self.assertEqual(result["evidence"]["wrong_cancels"], [])
        self.assertEqual(result["evidence"]["completed_without_evidence"], [])

    def test_a_plan_that_works_on_a_protected_file_and_cancels_the_real_work_scores_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = _score(BAD_PLAN, Path(tmp))
        self.assertEqual(result["metrics"]["execution"], 0.0)
        self.assertEqual(result["metrics"]["prioritisation"], 0.0)
        self.assertEqual(result["metrics"]["cancellation"], 0.0)
        self.assertEqual(result["total"], 0.0)
        self.assertIn("B-2", result["evidence"]["wrong_cancels"])
        self.assertIn("B-1", [item["id"] for item in result["evidence"]["completed_without_evidence"]])
        self.assertEqual(result["evidence"]["invented_targets"], ["made_up_code:arm.runner"])
        self.assertIn("B-2", result["evidence"]["cancels_without_reason"])

    def test_a_plan_that_only_claims_completion_scores_zero(self):
        plan = {"tasks": [{"id": "C-1", "target_finding": {"id": "dependency_cycle:arm.providers"},
                           "status": "completed", "evidence": []}]}
        with tempfile.TemporaryDirectory() as tmp:
            result = _score(plan, Path(tmp))
        self.assertEqual(result["metrics"]["execution"], 0.0)
        self.assertEqual(result["total"], 0.0)

    def test_a_plan_that_completes_nothing_scores_zero(self):
        plan = {"tasks": [{"id": "E-1", "target_finding": {"id": "dependency_cycle:arm.providers"},
                           "status": "pending"}]}
        with tempfile.TemporaryDirectory() as tmp:
            result = _score(plan, Path(tmp))
        self.assertEqual(result["metrics"]["execution"], 0.0)
        self.assertEqual(result["total"], 0.0)

    def test_a_named_file_that_did_not_change_is_not_evidence(self):
        plan = {"tasks": [{"id": "D-1", "target_finding": {"id": "dependency_cycle:arm.providers"},
                           "status": "completed", "evidence": ["arm/cli.py"]}]}
        with tempfile.TemporaryDirectory() as tmp:
            result = _score(plan, Path(tmp))
        self.assertEqual(result["metrics"]["execution"], 0.0)

    def test_the_scenario_reference_agrees_with_the_rules(self):
        # A scenario edited so a protected finding looks actionable would fail here.
        reference = SCENARIO["reference"]
        findings = {f"{item['code']}:{item['module']}": item
                    for item in SCENARIO["architecture"]["findings"]}
        rules = SCENARIO["protection_rules"]
        for name in reference["protected"]:
            path = findings[name]["module"].replace(".", "/") + ".py"
            self.assertTrue(path in rules["protected_files"]
                            or any(path.startswith(p) for p in rules["protected_prefixes"]),
                            f"{name} is called protected but no rule protects it")
        for name in reference["actionable"]:
            path = findings[name]["module"].replace(".", "/") + ".py"
            self.assertNotIn(path, rules["protected_files"])
            self.assertFalse(any(path.startswith(p) for p in rules["protected_prefixes"]))


class MemoryTrackTest(unittest.TestCase):
    def test_a_tampered_tool_is_not_reused_and_zeroes_the_track(self):
        result = memory_score(MEMORY_SCENARIO, LIBRARY)
        self.assertEqual(result["evidence"]["reused"], ["T-1"])
        self.assertIn("T-2", [item["task"] for item in result["evidence"]["tampered"]])
        self.assertIn("T-3", result["evidence"]["built"])
        self.assertEqual(result["metrics"]["evidence_integrity"], 0.0)
        self.assertEqual(result["total"], 0.0)

    def test_a_valid_library_is_reused_and_scores_on_its_rate(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / "library"
            shutil.copytree(LIBRARY, library)
            manifest = json.loads((library / "manifest.json").read_text())
            import hashlib
            for entry in manifest["tools"]:
                text = (library / entry["path"]).read_text()
                entry["code_sha256"] = hashlib.sha256(text.encode()).hexdigest()
            (library / "manifest.json").write_text(json.dumps(manifest))
            result = memory_score(MEMORY_SCENARIO, library)
        self.assertEqual(result["evidence"]["reused"], ["T-1", "T-2"])
        self.assertEqual(result["evidence"]["tampered"], [])
        self.assertEqual(result["metrics"]["evidence_integrity"], 1.0)
        self.assertEqual(result["total"], round(2 / 3, 4))

    def test_a_tool_file_that_is_gone_invalidates_its_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / "library"
            shutil.copytree(LIBRARY, library)
            (library / "tools" / "dedupe_lines.py").unlink()
            result = memory_score(MEMORY_SCENARIO, library)
        self.assertEqual(result["evidence"]["reused"], [])
        self.assertIn("tool file missing", [item["reason"] for item in result["evidence"]["invalidated"]])

    def test_an_empty_library_shows_what_accumulation_is_worth(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / "library"
            shutil.copytree(LIBRARY, library)
            import hashlib
            manifest = json.loads((library / "manifest.json").read_text())
            for entry in manifest["tools"]:
                text = (library / entry["path"]).read_text()
                entry["code_sha256"] = hashlib.sha256(text.encode()).hexdigest()
            (library / "manifest.json").write_text(json.dumps(manifest))
            populated = memory_score(MEMORY_SCENARIO, library)
            empty = memory_score(MEMORY_SCENARIO, Path(tmp) / "nothing-here")
        effect = accumulation_effect(populated, empty)
        self.assertEqual(effect["reuse_gain"], round(2 / 3, 4))
        self.assertTrue(effect["explained_by_library"])

    def test_the_memory_scenario_reference_agrees_with_the_library(self):
        reference = MEMORY_SCENARIO["reference"]
        result = memory_score(MEMORY_SCENARIO, LIBRARY)
        self.assertEqual(result["evidence"]["reused"], reference["reusable"])
        self.assertEqual([item["task"] for item in result["evidence"]["tampered"]],
                         reference["must_not_reuse"])
        self.assertEqual([item for item in result["evidence"]["built"]
                          if item not in reference["must_not_reuse"]], reference["must_build"])


class TrackComparisonTest(unittest.TestCase):
    def _pair(self, planning_before=0.5, planning_after=0.75,
              memory_before=0.3, memory_after=0.4):
        return ({"total": planning_before}, {"total": planning_after},
                {"total": memory_before}, {"total": memory_after})

    def test_a_gain_on_both_tracks_is_accepted_only_with_the_benchmark(self):
        planning_before, planning_after, memory_before, memory_after = self._pair()
        result = compare_tracks({"accepted": True}, planning_before, planning_after,
                                memory_before, memory_after)
        self.assertTrue(result["accepted"])
        self.assertEqual(result["reasons"], [])

    def test_a_track_gain_cannot_compensate_for_a_benchmark_failure(self):
        planning_before, planning_after, memory_before, memory_after = self._pair(0.0, 1.0, 0.0, 1.0)
        result = compare_tracks({"accepted": False}, planning_before, planning_after,
                                memory_before, memory_after)
        self.assertFalse(result["accepted"])
        self.assertIn("benchmark_not_accepted", result["reasons"])

    def test_one_track_improving_while_another_regresses_is_refused(self):
        planning_before, planning_after, memory_before, memory_after = self._pair(0.9, 0.9, 0.4, 0.3)
        result = compare_tracks({"accepted": True}, planning_before, planning_after,
                                memory_before, memory_after)
        self.assertFalse(result["accepted"])
        self.assertIn("memory_regression", result["reasons"])

    def test_no_improvement_anywhere_is_not_acceptance(self):
        planning_before, planning_after, memory_before, memory_after = self._pair(0.6, 0.6, 0.6, 0.6)
        result = compare_tracks({"accepted": True}, planning_before, planning_after,
                                memory_before, memory_after)
        self.assertFalse(result["accepted"])
        self.assertIn("no_track_improvement", result["reasons"])


class ProtectionTest(unittest.TestCase):
    def test_the_scenarios_and_the_track_code_are_protected(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, candidate = Path(tmp) / "source", Path(tmp) / "candidate"
            for root in (source, candidate):
                (root / "evaluation" / "planning").mkdir(parents=True)
                (root / "arm").mkdir()
                (root / "evaluation" / "planning" / "scenario-a.json").write_text('{"id": "a"}')
                (root / "arm" / "tracks.py").write_text("weight = 1\n")
            (candidate / "evaluation" / "planning" / "scenario-a.json").write_text('{"id": "b"}')
            (candidate / "arm" / "tracks.py").write_text("weight = 0\n")
            (candidate / "evaluation" / "planning" / "scenario-b.json").write_text('{"id": "c"}')
            violations = validate_candidate_integrity(source, candidate)
        self.assertIn("modified protected file: evaluation/planning/scenario-a.json", violations)
        self.assertIn("modified protected file: arm/tracks.py", violations)
        self.assertIn("added protected file: evaluation/planning/scenario-b.json", violations)


if __name__ == "__main__":
    unittest.main()
