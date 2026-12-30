"""Architecture inspection and candidate-promotion regression tests."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from arm.architecture import inspect_architecture, reference_architecture
from arm.evolution import (clean_env, compare_candidate, create_candidate, promote_candidate,
                           run_regression)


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

    def test_importing_a_submodule_of_its_own_package_depends_on_the_package(self):
        # `import arm.pkg.other` runs arm/pkg/__init__.py first, exactly like
        # `from arm.pkg import other`. If only the second form records the edge,
        # a candidate can make a cycle disappear by changing the import form.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "arm").mkdir()
            (root / "arm" / "__init__.py").write_text("")
            (root / "arm" / "pkg").mkdir()
            (root / "arm" / "pkg" / "__init__.py").write_text("from arm.pkg.mod import VALUE\n")
            (root / "arm" / "pkg" / "mod.py").write_text("import arm.pkg.other as other\n")
            (root / "arm" / "pkg" / "other.py").write_text("VALUE = 1\n")
            report = inspect_architecture(root)
            modules = {item["module"]: item for item in report["modules"]}
            self.assertIn("arm.pkg", modules["arm.pkg.mod"]["imports"])
            self.assertTrue(any(item["code"] == "dependency_cycle" for item in report["findings"]))

    def test_an_indirect_submodule_import_still_depends_on_the_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "arm").mkdir()
            (root / "arm" / "__init__.py").write_text("")
            (root / "arm" / "pkg").mkdir()
            (root / "arm" / "pkg" / "__init__.py").write_text("from arm.pkg.mod import VALUE\n")
            (root / "arm" / "pkg" / "mod.py").write_text("from arm.pkg.deep.helper import VALUE\n")
            (root / "arm" / "pkg" / "deep").mkdir()
            (root / "arm" / "pkg" / "deep" / "__init__.py").write_text("")
            (root / "arm" / "pkg" / "deep" / "helper.py").write_text("VALUE = 1\n")
            report = inspect_architecture(root)
            modules = {item["module"]: item for item in report["modules"]}
            self.assertIn("arm.pkg", modules["arm.pkg.mod"]["imports"])
            self.assertTrue(any(item["code"] == "dependency_cycle" for item in report["findings"]))

    def test_a_subpackage_module_depends_on_its_own_subpackage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "arm").mkdir()
            (root / "arm" / "__init__.py").write_text("")
            (root / "arm" / "pkg").mkdir()
            (root / "arm" / "pkg" / "__init__.py").write_text("")
            (root / "arm" / "pkg" / "sub").mkdir()
            (root / "arm" / "pkg" / "sub" / "__init__.py").write_text("")
            (root / "arm" / "pkg" / "sub" / "a.py").write_text("import arm.pkg.sub.b as b\n")
            (root / "arm" / "pkg" / "sub" / "b.py").write_text("B = 1\n")
            report = inspect_architecture(root)
            modules = {item["module"]: item for item in report["modules"]}
            self.assertIn("arm.pkg.sub", modules["arm.pkg.sub.a"]["imports"])
            self.assertNotIn("arm.pkg", modules["arm.pkg.sub.a"]["imports"])

    def test_one_cyclic_component_is_one_finding(self):
        # A package whose init imports two modules that both import a sibling
        # holds several simple cycles; they are one defect with one fix.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "arm").mkdir()
            (root / "arm" / "__init__.py").write_text("")
            (root / "arm" / "pkg").mkdir()
            (root / "arm" / "pkg" / "__init__.py").write_text(
                "from arm.pkg.a import A\nfrom arm.pkg.b import B\n")
            (root / "arm" / "pkg" / "a.py").write_text("from arm.pkg.base import Base\n")
            (root / "arm" / "pkg" / "b.py").write_text("from arm.pkg.base import Base\n")
            (root / "arm" / "pkg" / "base.py").write_text("Base = object\n")
            report = inspect_architecture(root)
            cycles = [item for item in report["findings"] if item["code"] == "dependency_cycle"]
            self.assertEqual(len(cycles), 1)
            self.assertEqual(cycles[0]["module"], "arm.pkg")

    def test_from_dot_import_of_a_plain_name_adds_no_bogus_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "arm").mkdir()
            (root / "arm" / "__init__.py").write_text("VALUE = 1\n")
            (root / "arm" / "a.py").write_text("from . import VALUE\n")
            report = inspect_architecture(root)
            modules = {item["module"]: item for item in report["modules"]}
            self.assertNotIn("arm.VALUE", modules["arm.a"]["imports"])


class ReferenceDetectorTests(unittest.TestCase):
    def test_the_reference_detector_reads_a_tree_it_does_not_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            baseline, tree = Path(tmp) / "baseline", Path(tmp) / "tree"
            for root in (baseline, tree):
                (root / "arm").mkdir(parents=True)
                (root / "arm" / "__init__.py").write_text("")
            shutil.copy2(Path(__file__).resolve().parents[1] / "arm" / "architecture.py",
                         baseline / "arm" / "architecture.py")
            (baseline / "arm" / "detector_marker.py").write_text("MARKER = 1\n")
            (tree / "arm" / "big.py").write_text("\n".join(["x = 1"] * 600) + "\n")
            report = reference_architecture(baseline, tree)
            modules = {item["module"] for item in report["modules"]}
            self.assertIn("arm.big", modules)
            self.assertNotIn("arm.detector_marker", modules)
            self.assertTrue(any(item["code"] == "large_module" for item in report["findings"]))


class IsolationTests(unittest.TestCase):
    def test_a_suite_runs_with_its_own_tree_on_the_path_and_nothing_inherited(self):
        # A subprocess that inherits PYTHONPATH can import the other tree's
        # modules while its working directory says otherwise.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "tree"
            (root / "tests").mkdir(parents=True)
            (root / "tests" / "test_env.py").write_text(
                "import os, unittest\n"
                "from pathlib import Path\n"
                "class T(unittest.TestCase):\n"
                "    def test_path(self):\n"
                "        self.assertEqual(Path(os.environ['PYTHONPATH']).resolve(),\n"
                "                         Path(__file__).resolve().parents[1])\n")
            os.environ["PYTHONPATH"] = "/somewhere/else"
            try:
                result = run_regression(root)
            finally:
                os.environ.pop("PYTHONPATH", None)
            self.assertTrue(result["passed"], result["output"][-600:])

    def test_the_clean_environment_drops_an_inherited_python_path(self):
        os.environ["PYTHONPATH"] = "/somewhere/else"
        try:
            env = clean_env("/tmp/tree")
        finally:
            os.environ.pop("PYTHONPATH", None)
        self.assertEqual(env["PYTHONPATH"], "/tmp/tree")
        self.assertNotIn("PYTHONHOME", env)


class EvolutionTests(unittest.TestCase):
    def test_a_candidate_keeps_the_tracked_evidence_but_not_the_scratch_logs(self):
        # A baseline test reads logs/attempts.jsonl; dropping the whole logs
        # directory made it fail in every candidate for the wrong reason.
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            (source / "logs").mkdir(parents=True)
            (source / "arm").mkdir()
            (source / "logs" / "attempts.jsonl").write_text('{"step": "run"}\n')
            (source / "logs" / "001-run.jsonl").write_text('{"scratch": true}\n')
            candidate = create_candidate(source, Path(tmp) / "candidate")
            self.assertTrue((candidate / "logs" / "attempts.jsonl").is_file())
            self.assertFalse((candidate / "logs" / "001-run.jsonl").exists())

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
            # The tracked attempt log travels with the tree: a baseline test reads
            # it, so dropping it made every candidate fail one baseline test for a
            # reason that had nothing to do with the candidate. Runtime state that
            # is not tracked still does not travel.
            self.assertTrue((candidate / "logs" / "attempts.jsonl").is_file())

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
