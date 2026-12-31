"""The cycle record: replayable, and unable to flatter its own verdict."""
import tempfile
import unittest
from pathlib import Path

from arm.cycle_record import (CycleRecord, CycleRecordError, inconsistencies,
                              load, replay)


def _complete_record():
    record = CycleRecord("cycle-test")
    record.stage("prepare", baseline="1a04261", sha="329fe30",
                 plan="development/plan.json")
    record.stage("plan", tasks=4, targets=["large_module:arm.x"])
    record.stage("evolve", changed=["arm/x.py"], slices=2)
    record.stage("evaluate", integrity=True, regression=True)
    record.stage("archive", archive_id="gen-test", files=3, fingerprint="ab" * 32)
    record.stage("verify", restored=True, fingerprint_matches=True)
    record.verdict(True, [], benchmark={"accepted": True},
                   tracks={"accepted": True},
                   archive="gen-test", verify={"restored": True},
                   evidence_sha="329fe30")
    return record


class ReplayTest(unittest.TestCase):
    def test_a_complete_cycle_replays_in_order(self):
        result = replay(_complete_record().to_dict())
        self.assertTrue(result["complete"])
        self.assertEqual(result["stages"], ["prepare", "plan", "evolve", "evaluate",
                                            "archive", "verify"])
        self.assertEqual(result["missing"], [])

    def test_a_cycle_that_never_verified_is_not_complete(self):
        record = _complete_record()
        record.data["stages"] = [entry for entry in record.data["stages"]
                                 if entry["stage"] != "verify"]
        result = replay(record.to_dict())
        self.assertFalse(result["complete"])
        self.assertEqual(result["missing"], ["verify"])

    def test_stages_out_of_order_are_reported(self):
        record = CycleRecord("cycle-order")
        record.stage("evolve")
        record.stage("prepare")
        record.verdict(False, ["no_change"])
        self.assertEqual(replay(record.to_dict())["out_of_order"], ["prepare"])

    def test_an_unknown_stage_is_refused(self):
        record = CycleRecord("cycle-x")
        with self.assertRaises(CycleRecordError):
            record.stage("vibes")

    def test_a_record_round_trips_through_a_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _complete_record().write(tmp)
            self.assertTrue(path.is_file())
            self.assertEqual(load(path)["cycle"], "cycle-test")


class ConsistencyTest(unittest.TestCase):
    def test_a_sound_record_has_no_problems(self):
        self.assertEqual(inconsistencies(_complete_record().to_dict()), [])

    def test_accepting_against_a_rejecting_benchmark_is_flagged(self):
        record = _complete_record()
        record.data["verdict"]["benchmark"] = {"accepted": False}
        self.assertIn("accepted_while_the_benchmark_rejected",
                      inconsistencies(record.to_dict()))

    def test_accepting_against_a_refusing_track_is_flagged(self):
        record = _complete_record()
        record.data["verdict"]["tracks"] = {"accepted": False}
        self.assertIn("accepted_while_a_track_refused", inconsistencies(record.to_dict()))

    def test_accepting_without_an_archive_or_a_restore_is_flagged(self):
        record = _complete_record()
        record.data["verdict"]["archive"] = None
        record.data["verdict"]["verify"] = None
        problems = inconsistencies(record.to_dict())
        self.assertIn("accepted_without_an_archive", problems)
        self.assertIn("accepted_without_a_restore_check", problems)

    def test_a_rejection_without_a_reason_is_flagged(self):
        record = CycleRecord("cycle-r")
        record.stage("evaluate")
        record.verdict(False, [])
        self.assertIn("rejected_without_a_reason", inconsistencies(record.to_dict()))

    def test_a_stage_recorded_twice_is_flagged(self):
        record = _complete_record()
        record.stage("evaluate", integrity=True, regression=True)
        self.assertIn("stage_recorded_twice: evaluate", inconsistencies(record.to_dict()))


if __name__ == "__main__":
    unittest.main()


class SkippedStageTest(unittest.TestCase):
    """A rejected candidate is a finished cycle with stages that did not run."""

    def _rejected(self):
        record = CycleRecord("cycle-rejected")
        record.stage("prepare", sha="abc")
        record.stage("plan", tasks=3)
        record.stage("evolve", changed=["arm/x.py"])
        record.stage("evaluate", integrity=True, benchmark=False)
        record.skip("archive", "candidate rejected: benchmark did not accept it")
        record.skip("verify", "nothing archived, so nothing to restore")
        record.verdict(False, ["no_measurable_improvement"], benchmark={"accepted": False},
                       tracks={"accepted": False}, evidence_sha="abc")
        return record

    def test_a_rejection_with_explained_skips_is_a_complete_record(self):
        result = replay(self._rejected().to_dict())
        self.assertTrue(result["complete"])
        self.assertEqual(result["missing"], [])
        self.assertEqual([item["stage"] for item in result["skipped"]], ["archive", "verify"])
        self.assertEqual(result["unexplained_skips"], [])

    def test_an_unexplained_skip_is_not_a_complete_record(self):
        record = self._rejected()
        record.data["stages"][-1]["reason"] = "   "
        result = replay(record.to_dict())
        self.assertFalse(result["complete"])
        self.assertIn("verify", result["unexplained_skips"])
        self.assertIn("stage_skipped_without_a_reason: verify",
                      inconsistencies(record.to_dict()))

    def test_a_record_that_simply_stops_is_not_complete(self):
        record = CycleRecord("cycle-stops")
        record.stage("prepare", sha="abc")
        record.stage("plan")
        record.verdict(False, ["stopped"], evidence_sha="abc")
        result = replay(record.to_dict())
        self.assertFalse(result["complete"])
        self.assertEqual(result["missing"], ["evolve", "evaluate", "archive", "verify"])

    def test_a_skipped_archive_cannot_sit_under_an_acceptance(self):
        record = self._rejected()
        record.data["verdict"]["accepted"] = True
        record.data["verdict"]["benchmark"] = {"accepted": True}
        problems = inconsistencies(record.to_dict())
        self.assertIn("accepted_without_an_archive", problems)
        self.assertIn("accepted_without_a_restore_check", problems)


class OneShotRecordTest(unittest.TestCase):
    """A one-shot cycle must write a record a reviewer can replay, not one that stops."""

    def _result(self):
        import json
        from pathlib import Path
        path = Path(__file__).resolve().parents[1] / "reports" / "versions" / \
            "ci-52960448054" / "acceptance-report.json"
        return json.loads(path.read_text())

    def test_a_real_one_shot_result_records_every_stage(self):
        from arm.cycle_record import from_result
        record = from_result("ci-test", self._result())
        result = replay(record.to_dict())
        self.assertTrue(result["complete"], result)
        self.assertEqual(result["stages"],
                         ["prepare", "plan", "evolve", "evaluate", "archive", "verify"])
        self.assertEqual(result["missing"], [])

    def test_the_record_carries_the_evidence_sha_of_the_version_it_judged(self):
        from arm.cycle_record import from_result
        record = from_result("ci-test", self._result())
        self.assertEqual(record.data["verdict"]["evidence_sha"],
                         "1a0a3e2c58d29c8ab650c1e8550b04dc7e81ffae")

    def test_an_acceptance_without_a_restore_is_flagged_until_one_happens(self):
        # Acceptance and restore verification are different events. A record written
        # at acceptance time must say the restore has not happened yet rather than
        # implying the version is already proven restorable.
        from arm.cycle_record import from_result
        record = from_result("ci-test", self._result())
        self.assertIn("accepted_without_a_restore_check", inconsistencies(record.to_dict()))

    def test_a_restore_in_the_result_clears_the_flag(self):
        from arm.cycle_record import from_result
        result = self._result()
        result["restore"] = {"restored": True, "fingerprint": {"sha256": "x"}}
        record = from_result("ci-test-restored", result)
        self.assertNotIn("accepted_without_a_restore_check", inconsistencies(record.to_dict()))
        self.assertTrue(replay(record.to_dict())["complete"])

    def test_a_rejected_one_shot_result_records_the_skips_with_reasons(self):
        from arm.cycle_record import from_result
        result = self._result()
        result["accepted"] = False
        result["decision_reasons"] = ["no_measurable_improvement"]
        result["archive"] = None
        record = from_result("ci-test-rejected", result)
        replayed = replay(record.to_dict())
        self.assertTrue(replayed["complete"])
        self.assertEqual([item["stage"] for item in replayed["skipped"]], ["archive", "verify"])
        self.assertTrue(all(item["reason"] for item in replayed["skipped"]))
