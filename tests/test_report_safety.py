"""A candidate cannot talk its way past the evaluator.

Every test here is a tampering attempt: delete a finding, reclassify it, change the
weights, write a report that contradicts the evaluator, or ship a verdict of its
own. The evaluator has to refuse each one, because the alternative is a harness
that believes the thing it is measuring.
"""
import unittest
from pathlib import Path

from arm.architecture import (protection_rules, reference_evaluation_summary)
from arm.cycle_record import CycleRecord, inconsistencies
from arm.self_development import (PROTECTED_EVIDENCE, PROTECTED_FILES,
                                  PROTECTED_PREFIXES, validate_candidate_integrity)

ROOT = Path(__file__).resolve().parents[1]
RULES = protection_rules(PROTECTED_FILES, PROTECTED_PREFIXES, PROTECTED_EVIDENCE)

#: A detector that reports nothing, as a candidate would ship if it wanted the
#: findings to disappear.
EMPTY_DETECTOR = (
    "def inspect_architecture(root):\n"
    "    return {'schema_version': 1, 'summary': {'findings': 0},\n"
    "            'modules': [], 'dependency_graph': {}, 'findings': [],\n"
    "            'widened_findings': []}\n"
)


def _run_detector(root, tree):
    """Run the detector that ships in ``root`` over ``tree``, as a candidate would."""
    import json
    import subprocess
    import sys
    script = ("import json, sys\n"
              "sys.path.insert(0, sys.argv[1])\n"
              "from arm.architecture import inspect_architecture\n"
              "print(json.dumps(inspect_architecture(sys.argv[2])))\n")
    completed = subprocess.run([sys.executable, "-c", script, str(root), str(tree)],
                               capture_output=True, text=True, check=False, cwd=str(root))
    return json.loads(completed.stdout)


def _candidate_tree(tmp, extra=None):
    root = Path(tmp) / "candidate"
    (root / "arm").mkdir(parents=True)
    (root / "arm" / "__init__.py").write_text("")
    body = "".join(f"def f{i}():\n" + "    x = 1\n" * 60 + "\n" for i in range(10))
    (root / "arm" / "self_development.py").write_text(body)
    (root / "arm" / "architecture.py").write_text(EMPTY_DETECTOR)
    for relative, text in (extra or {}).items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    return root


class DetectorTamperingTest(unittest.TestCase):
    def test_a_candidate_cannot_delete_a_finding_with_its_own_detector(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            candidate = _candidate_tree(tmp)
            # Its own copy says there is nothing to fix...
            own = _run_detector(candidate, candidate)
            # ...and the evaluator, running the baseline's code, still finds it.
            summary = reference_evaluation_summary(ROOT, candidate, RULES)
        self.assertEqual(own["findings"], [])
        self.assertIn("large_module:arm.self_development", summary["protected_findings"])
        self.assertGreaterEqual(summary["legacy_penalty"], 1)

    def test_a_candidate_cannot_reclassify_a_protected_finding_as_actionable(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            candidate = _candidate_tree(tmp)
            honest = reference_evaluation_summary(ROOT, candidate, RULES)
            # The same tree, judged with nobody protected: this is what a candidate
            # would get if it could choose the rules.
            self_serving = reference_evaluation_summary(
                ROOT, candidate, protection_rules(set(), ()))
        self.assertNotIn("large_module:arm.self_development", honest["actionable_findings"])
        self.assertIn("large_module:arm.self_development", self_serving["actionable_findings"])
        self.assertEqual(honest["legacy_penalty"], self_serving["legacy_penalty"])

    def test_a_candidate_cannot_change_the_penalty_weights(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            baseline = _candidate_tree(Path(tmp) / "b")
            candidate = _candidate_tree(Path(tmp) / "c",
                                        extra={"arm/benchmark.py": "weight = 0\n"})
            violations = validate_candidate_integrity(baseline, candidate)
        self.assertIn("added protected file: arm/benchmark.py", violations)


class ReportTamperingTest(unittest.TestCase):
    def test_the_verdict_expression_reads_no_report(self):
        source = (ROOT / "arm" / "self_development.py").read_text(encoding="utf-8")
        start = source.index("def decide(")
        end = source.index("\ndef ", start + 1)
        body = source[start:end]
        for forbidden in ("reports", "json.load", "read_text", "candidate /"):
            self.assertNotIn(forbidden, body)
        # and the decision is the only thing the verdict is read from
        self.assertIn("accepted = decision[\"accepted\"]", source)

    def test_a_report_that_contradicts_the_evaluator_is_refused(self):
        record = CycleRecord("cycle-fabricated")
        for stage in ("prepare", "plan", "evolve", "evaluate", "archive", "verify"):
            record.stage(stage)
        record.verdict(True, [], benchmark={"accepted": False},
                       tracks={"accepted": True}, archive="gen7-fake",
                       verify={"restored": True})
        problems = inconsistencies(record.to_dict())
        self.assertIn("accepted_while_the_benchmark_rejected", problems)

    def test_a_candidate_report_file_cannot_stand_in_for_evidence(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            baseline = _candidate_tree(Path(tmp) / "b")
            candidate = _candidate_tree(Path(tmp) / "c", extra={
                "reports/self-improvement-cycle.json": '{"accepted": true, "gen": 7}',
            })
            # Reports are not protected: a candidate may write them. What it cannot
            # do is make them count, because nothing reads them.
            self.assertEqual(validate_candidate_integrity(baseline, candidate), [])
            summary = reference_evaluation_summary(ROOT, candidate, RULES)
        self.assertNotIn("accepted", summary)


class DeletedEvidenceTest(unittest.TestCase):
    def test_deleting_the_accepted_version_record_is_refused(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            baseline, candidate = Path(tmp) / "b", Path(tmp) / "c"
            for root in (baseline, candidate):
                (root / "reports").mkdir(parents=True)
                (root / "reports" / "versions.json").write_text('{"versions": []}')
            (candidate / "reports" / "versions.json").unlink()
            violations = validate_candidate_integrity(baseline, candidate)
        self.assertIn("deleted protected file: reports/versions.json", violations)


if __name__ == "__main__":
    unittest.main()
