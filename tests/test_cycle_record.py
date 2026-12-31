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
