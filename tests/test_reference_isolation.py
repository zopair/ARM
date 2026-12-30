"""The measuring code is sealed away from the thing it measures.

`reference_architecture` already runs the baseline's copy rather than the
candidate's. These tests pin the stronger property: the reference is taken as a
sealed copy before anything is judged, so a candidate that sabotages its own copies
changes nothing, and neither does a later change to the tree the seal was cut from.
"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from arm.architecture import protection_rules, reference_evaluation_summary
from arm.cycle_record import CycleRecord, inconsistencies
from arm.reference import head_sha, seal
from arm.self_development import PROTECTED_FILES, PROTECTED_PREFIXES

ROOT = Path(__file__).resolve().parents[1]
RULES = protection_rules(PROTECTED_FILES, PROTECTED_PREFIXES)

SABOTAGE = (
    "def inspect_architecture(root):\n"
    "    return {'findings': [], 'widened_findings': [], 'modules': []}\n"
    "def evaluation_summary(report, rules):\n"
    "    return {'legacy_penalty': 0, 'protected_findings': [], "
    "'actionable_findings': [], 'actionable_opportunities': []}\n"
)


def _tree(tmp, name, files):
    root = Path(tmp) / name
    (root / "arm").mkdir(parents=True)
    (root / "arm" / "__init__.py").write_text("")
    for relative, text in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return root


def _big_module(lines=600, imports=5):
    head = "".join(f"import arm.m{i}\n" for i in range(imports))
    return head + "def f():\n" + "    x = 1\n" * lines + "\n"


class SealTest(unittest.TestCase):
    def test_a_seal_records_the_commit_and_a_fingerprint_of_what_it_copied(self):
        with tempfile.TemporaryDirectory() as tmp:
            sealed = seal(ROOT, Path(tmp) / "ref")
            self.assertTrue((Path(sealed["path"]) / "arm" / "architecture.py").is_file())
        self.assertEqual(sealed["sha"], head_sha(ROOT))
        self.assertEqual(len(sealed["fingerprint"]["sha256"]), 64)

    def test_a_change_to_the_tree_after_sealing_does_not_reach_the_verdict(self):
        with tempfile.TemporaryDirectory() as tmp:
            harness = _tree(tmp, "harness", {"arm/architecture.py":
                                             (ROOT / "arm" / "architecture.py").read_text()})
            subject = _tree(tmp, "subject", {"arm/big.py": _big_module()})
            sealed = seal(harness, Path(tmp) / "ref")
            before = reference_evaluation_summary(harness, subject, RULES,
                                                  reference_root=sealed["path"])
            # The tree the seal was cut from now says there is nothing to find.
            (harness / "arm" / "architecture.py").write_text(SABOTAGE)
            after = reference_evaluation_summary(harness, subject, RULES,
                                                 reference_root=sealed["path"])
        self.assertGreaterEqual(before["legacy_penalty"], 1)
        self.assertEqual(before, after)

    def test_sabotaging_the_candidates_own_copies_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            subject = _tree(tmp, "subject", {"arm/big.py": _big_module()})
            sealed = seal(ROOT, Path(tmp) / "ref")
            before = reference_evaluation_summary(ROOT, subject, RULES,
                                                  reference_root=sealed["path"])
            for relative in ("arm/architecture.py", "arm/benchmark.py",
                             "arm/self_development.py"):
                (subject / relative).write_text(SABOTAGE)
            after = reference_evaluation_summary(ROOT, subject, RULES,
                                                 reference_root=sealed["path"])
        self.assertEqual(before, after)
        self.assertGreaterEqual(after["legacy_penalty"], 1)


class ShaBindingTest(unittest.TestCase):
    def test_a_verdict_must_name_the_version_it_was_computed_from(self):
        record = CycleRecord("cycle-sha")
        record.stage("prepare", sha="329fe30")
        record.stage("evaluate")
        record.verdict(False, ["no_improvement"])
        self.assertIn("verdict_without_a_version", inconsistencies(record.to_dict()))

    def test_a_verdict_from_another_version_is_flagged(self):
        record = CycleRecord("cycle-sha")
        record.stage("prepare", sha="329fe30")
        record.stage("evaluate")
        record.verdict(True, [], benchmark={"accepted": True}, tracks={"accepted": True},
                       archive="gen7", verify={"restored": True}, evidence_sha="4ea7249")
        problems = inconsistencies(record.to_dict())
        self.assertIn("verdict_from_another_version", problems)

    def test_a_matching_version_is_accepted(self):
        record = CycleRecord("cycle-sha")
        record.stage("prepare", sha="329fe30")
        for stage in ("plan", "evolve", "evaluate", "archive", "verify"):
            record.stage(stage)
        record.verdict(True, [], benchmark={"accepted": True}, tracks={"accepted": True},
                       archive="gen7", verify={"restored": True}, evidence_sha="329fe30")
        self.assertEqual(inconsistencies(record.to_dict()), [])


if __name__ == "__main__":
    unittest.main()
