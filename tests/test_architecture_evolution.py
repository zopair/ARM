"""Architecture inspection and candidate-promotion regression tests."""

import tempfile
import unittest
from pathlib import Path

from arm.architecture import inspect_architecture
from arm.evolution import compare_candidate, create_candidate, promote_candidate


class ArchitectureTests(unittest.TestCase):
    def test_extracts_python_modules_and_import_dependencies(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "arm").mkdir()
            (root / "arm" / "__init__.py").write_text("")
            (root / "arm" / "runner.py").write_text(
                "from arm.library import Library\nfrom arm.task import Task\n"
                "from arm.gates import run_gates\nfrom arm.logs import AttemptLog\n"
            )
            (root / "arm" / "library.py").write_text("import json\n")
            report = inspect_architecture(root)
            modules = {item["module"]: item for item in report["modules"]}
            self.assertIn("arm.runner", modules)
            self.assertIn("arm.library", modules["arm.runner"]["imports"])
            self.assertEqual(report["summary"]["python_modules"], 3)
            self.assertTrue(any(item["code"] == "high_fan_out" for item in report["findings"]))

    def test_reports_import_cycle_as_architecture_finding(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "arm").mkdir()
            (root / "arm" / "a.py").write_text("from arm.b import value\n")
            (root / "arm" / "b.py").write_text("from arm.a import value\n")
            report = inspect_architecture(root)
            self.assertTrue(any(item["code"] == "dependency_cycle" for item in report["findings"]))

    def test_a_cycle_formed_by_from_dot_import_is_reported(self):
        # `from . import b` names a submodule, not the package. Reading it as the
        # package alone loses the edge, and a cycle that runs through that edge
        # would then be invisible in the report the gates judge.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "arm").mkdir()
            (root / "arm" / "__init__.py").write_text("")
            (root / "arm" / "a.py").write_text("from . import b\n")
            (root / "arm" / "b.py").write_text("from . import a\n")
            report = inspect_architecture(root)
            modules = {item["module"]: item for item in report["modules"]}
            self.assertIn("arm.b", modules["arm.a"]["imports"])
            self.assertIn("arm.a", modules["arm.b"]["imports"])
            self.assertTrue(any(item["code"] == "dependency_cycle" for item in report["findings"]))

    def test_from_dot_import_of_a_plain_name_adds_no_bogus_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "arm").mkdir()
            (root / "arm" / "__init__.py").write_text("VALUE = 1\n")
            (root / "arm" / "a.py").write_text("from . import VALUE\n")
            report = inspect_architecture(root)
            modules = {item["module"]: item for item in report["modules"]}
            self.assertNotIn("arm.VALUE", modules["arm.a"]["imports"])


class EvolutionTests(unittest.TestCase):
    def test_candidate_is_a_separate_copy_without_git_or_runtime_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "source"
            root.mkdir()
            (root / "app.py").write_text("baseline")
            (root / ".git").mkdir()
            (root / "logs").mkdir()
            (root / "logs" / "attempts.jsonl").write_text("{}\n")
            candidate = create_candidate(root, Path(tmp) / "candidate")
            self.assertEqual((candidate / "app.py").read_text(), "baseline")
            self.assertFalse((candidate / ".git").exists())
            self.assertFalse((candidate / "logs" / "attempts.jsonl").exists())

    def test_existing_candidate_data_is_never_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "source"
            target = Path(tmp) / "candidate"
            root.mkdir()
            target.mkdir()
            marker = target / "keep.txt"
            marker.write_text("preserve")
            with self.assertRaises(FileExistsError):
                create_candidate(root, target)
            self.assertEqual(marker.read_text(), "preserve")

    def test_regression_is_rejected_and_non_regression_can_be_promoted(self):
        baseline = {"passed": True, "returncode": 0, "duration_ms": 20}
        slower = {"passed": True, "returncode": 0, "duration_ms": 25}
        failed = {"passed": False, "returncode": 1, "duration_ms": 10}
        self.assertFalse(compare_candidate(baseline, failed)["accepted"])
        self.assertFalse(compare_candidate(baseline, slower)["accepted"])
        self.assertTrue(compare_candidate(baseline, baseline)["accepted"])

    def test_promotion_rejects_unsafe_version_identifiers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            candidate = Path(tmp) / "candidate"
            root.mkdir()
            candidate.mkdir()
            with self.assertRaises(ValueError):
                promote_candidate(root, candidate, "..")

    def test_promotion_keeps_versioned_recovery_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            candidate = Path(tmp) / "candidate"
            root.mkdir()
            candidate.mkdir()
            (candidate / "module.py").write_text("candidate")
            result = promote_candidate(root, candidate, "candidate-001")
            self.assertTrue((Path(result["version_path"]) / "module.py").exists())
            self.assertEqual((root / ".arm" / "current-version.txt").read_text().strip(), "candidate-001")


if __name__ == "__main__":
    unittest.main()
