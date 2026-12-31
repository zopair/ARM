"""Deterministic quality benchmark and autonomous source-evolution tests."""

import shutil
import tempfile
import unittest
from pathlib import Path

from arm.benchmark import compare_benchmarks, run_benchmark, run_benchmark_pair
from arm.self_development import build_evolution_prompt, validate_candidate_integrity
from arm.providers import OpenCodeProvider, ProviderError


class BenchmarkTests(unittest.TestCase):
    def test_seed_benchmark_measures_exact_success_and_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("arm", "tasks", "fixtures", "library"):
                (root / name).mkdir()
            (root / "arm" / "__init__.py").write_text("")
            (root / "tasks" / "001.task.json").write_text("{}")
            result = run_benchmark(root, task_runner=lambda *_: [
                {"status": "done", "meta": {"exact_match": True}, "source": "built"},
                {"status": "done", "meta": {"exact_match": True}, "source": "library"},
            ])
        self.assertEqual(result["tasks_passed"], 2)
        self.assertEqual(result["exact_matches"], 2)
        self.assertEqual(result["reuse_rate"], 0.5)

    def test_quality_comparison_rejects_loss_and_requires_real_gain(self):
        baseline = {"tasks_total": 2, "tasks_passed": 2, "exact_matches": 2, "reuse_rate": 0.5,
                    "architecture_penalty": 4, "median_duration_ms": 100}
        same = dict(baseline)
        worse = dict(baseline, exact_matches=1)
        better = dict(baseline, architecture_penalty=2)
        self.assertFalse(compare_benchmarks(baseline, same)["accepted"])
        self.assertFalse(compare_benchmarks(baseline, worse)["accepted"])
        self.assertTrue(compare_benchmarks(baseline, better)["accepted"])

    def test_a_timing_gain_inside_the_baseline_spread_is_not_an_improvement(self):
        baseline = {"tasks_total": 2, "tasks_passed": 2, "exact_matches": 2, "reuse_rate": 0.5,
                    "architecture_penalty": 4, "median_duration_ms": 377.24,
                    "trial_durations_ms": [296.68, 377.24, 480.29]}
        candidate = dict(baseline, median_duration_ms=300.03,
                         trial_durations_ms=[300.03, 299.37, 304.02])
        result = compare_benchmarks(baseline, candidate)
        self.assertFalse(result["improved"])
        self.assertIn("no_measurable_improvement", result["reasons"])

    def test_a_timing_gain_beyond_the_baseline_spread_counts(self):
        baseline = {"tasks_total": 2, "tasks_passed": 2, "exact_matches": 2, "reuse_rate": 0.5,
                    "architecture_penalty": 4, "median_duration_ms": 400,
                    "trial_durations_ms": [380, 400, 420]}
        candidate = dict(baseline, median_duration_ms=200,
                         trial_durations_ms=[195, 200, 205])
        result = compare_benchmarks(baseline, candidate)
        self.assertTrue(result["improved"])
        self.assertTrue(result["accepted"])

    def test_named_architecture_finding_removal_is_measurable_improvement(self):
        baseline = {
            "tasks_total": 2, "tasks_passed": 2, "exact_matches": 2,
            "reuse_rate": 0.5, "architecture_penalty": 6,
            "median_duration_ms": 300,
            "architecture_findings_detail": [
                {"id": "large_module:arm.runner", "code": "large_module",
                 "module": "arm.runner", "severity": "medium"},
                {"id": "high_fan_out:arm.cli", "code": "high_fan_out",
                 "module": "arm.cli", "severity": "medium"},
            ],
        }
        candidate = dict(
            baseline,
            architecture_penalty=3,
            architecture_findings_detail=[
                {"id": "high_fan_out:arm.cli", "code": "high_fan_out",
                 "module": "arm.cli", "severity": "medium"},
            ],
        )
        result = compare_benchmarks(baseline, candidate)
        self.assertTrue(result["accepted"])
        self.assertTrue(result["structural_improvement"])
        self.assertEqual(result["resolved_architecture_findings"], ["large_module:arm.runner"])
        self.assertEqual(result["introduced_architecture_findings"], [])

    def test_replacing_one_finding_with_another_is_not_structural_improvement(self):
        baseline = {
            "tasks_total": 2, "tasks_passed": 2, "exact_matches": 2,
            "reuse_rate": 0.5, "architecture_penalty": 3,
            "median_duration_ms": 300,
            "architecture_findings_detail": [
                {"id": "large_module:arm.runner", "code": "large_module",
                 "module": "arm.runner", "severity": "medium"},
            ],
        }
        candidate = dict(
            baseline,
            architecture_findings_detail=[
                {"id": "high_fan_out:arm.cli", "code": "high_fan_out",
                 "module": "arm.cli", "severity": "medium"},
            ],
        )
        result = compare_benchmarks(baseline, candidate)
        self.assertFalse(result["structural_improvement"])
        self.assertFalse(result["accepted"])
        self.assertEqual(result["resolved_architecture_findings"], ["large_module:arm.runner"])
        self.assertEqual(result["introduced_architecture_findings"], ["high_fan_out:arm.cli"])

    def test_a_new_finding_is_rejected_even_when_the_penalty_falls(self):
        # A heavy finding resolved and a lighter one introduced leaves the tree
        # worse while the weighted penalty drops. A timing gain must not carry it.
        baseline = {
            "tasks_total": 2, "tasks_passed": 2, "exact_matches": 2,
            "reuse_rate": 0.5, "architecture_penalty": 6,
            "median_duration_ms": 400, "trial_durations_ms": [380, 400, 420],
            "architecture_findings_detail": [
                {"id": "large_module:arm.runner", "code": "large_module",
                 "module": "arm.runner", "severity": "medium"},
                {"id": "dependency_cycle:arm.providers", "code": "dependency_cycle",
                 "module": "arm.providers", "severity": "high"},
            ],
        }
        candidate = dict(
            baseline,
            architecture_penalty=3,
            median_duration_ms=200,
            trial_durations_ms=[195, 200, 205],
            architecture_findings_detail=[
                {"id": "large_module:arm.runner", "code": "large_module",
                 "module": "arm.runner", "severity": "medium"},
                {"id": "high_fan_out:arm.newthing", "code": "high_fan_out",
                 "module": "arm.newthing", "severity": "medium"},
            ],
        )
        result = compare_benchmarks(baseline, candidate)
        self.assertFalse(result["accepted"])
        self.assertIn("introduced_architecture_findings", result["reasons"])
        self.assertEqual(result["introduced_architecture_findings"],
                         ["high_fan_out:arm.newthing"])

    def test_the_version_record_refuses_to_rewrite_and_catches_a_changed_archive(self):
        from arm import versions as version_log
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".arm" / "versions" / "v1").mkdir(parents=True)
            (root / ".arm" / "versions" / "v1" / "arm.py").write_text("x = 1\n")
            entry = version_log.record(root, {"id": "v1", "commit": "abc"})
            self.assertEqual(entry["fingerprint"]["files"], 1)
            self.assertTrue(version_log.verify(root)["passed"])
            with self.assertRaises(ValueError):
                version_log.record(root, {"id": "v1", "commit": "different"})
            (root / ".arm" / "versions" / "v1" / "arm.py").write_text("x = 2\n")
            result = version_log.verify(root)
            self.assertFalse(result["passed"])
            self.assertEqual(result["results"][0]["reason"],
                             "archive does not match its record")

    def test_a_version_pins_to_a_tag_and_materialises_from_git_alone(self):
        import subprocess
        from arm import versions as version_log
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            (root / ".arm" / "versions" / "v1").mkdir(parents=True)
            (root / ".arm" / "versions" / "v1" / "arm.py").write_text("x = 1\n")
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            version_log.record(root, {"id": "v1"})
            pinned = version_log.pin(root, "v1")
            self.assertFalse(pinned["already_pinned"])
            # the pin is idempotent and never rewritten
            self.assertTrue(version_log.pin(root, "v1")["already_pinned"])
            target = Path(tmp) / "from-git"
            result = version_log.materialise(root, "v1", target)
            self.assertEqual((target / "arm.py").read_text(), "x = 1\n")
            self.assertEqual(result["fingerprint"]["files"], 1)
            self.assertTrue(version_log.verify(root)["passed"])

    def test_a_version_restores_into_a_new_directory_and_matches_its_record(self):
        from arm import versions as version_log
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            (root / ".arm" / "versions" / "v1").mkdir(parents=True)
            (root / ".arm" / "versions" / "v1" / "arm.py").write_text("x = 1\n")
            version_log.record(root, {"id": "v1"})
            target = Path(tmp) / "restored"
            result = version_log.restore(root, "v1", target)
            self.assertTrue(result["matches_record"])
            self.assertEqual((target / "arm.py").read_text(), "x = 1\n")
            with self.assertRaises(FileExistsError):
                version_log.restore(root, "v1", target)

    def test_the_pair_measures_both_trees_interleaved_and_flips_the_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            baseline, candidate = Path(tmp) / "baseline", Path(tmp) / "candidate"
            for root in (baseline, candidate):
                (root / "arm").mkdir(parents=True)
                (root / "tasks").mkdir()
                (root / "arm" / "__init__.py").write_text("")
            # the reference detector runs from the baseline copy
            shutil.copy2(Path(__file__).resolve().parents[1] / "arm" / "architecture.py",
                         baseline / "arm" / "architecture.py")
            calls = []
            def runner(sandbox, tasks):
                calls.append(sandbox.parent.name)
                return [{"status": "done", "meta": {"exact_match": True}, "source": "built"}]
            result = run_benchmark_pair(baseline, candidate, rounds=2, task_runner=runner)
            self.assertEqual(result["order"], ["baseline", "candidate", "candidate", "baseline"])
            self.assertTrue(result["same_window"])
            self.assertEqual(len(result["samples"]["baseline"]), 2)
            self.assertEqual(len(result["samples"]["candidate"]), 2)

    def test_incomplete_baseline_is_never_accepted(self):
        baseline = {"tasks_total": 2, "tasks_passed": 1, "exact_matches": 1,
                    "reuse_rate": 0.5, "architecture_penalty": 4, "median_duration_ms": 100}
        candidate = dict(baseline, tasks_passed=2, exact_matches=2, architecture_penalty=2)
        result = compare_benchmarks(baseline, candidate)
        self.assertFalse(result["accepted"])
        self.assertIn("baseline_benchmark_incomplete", result["reasons"])

    def test_candidate_cannot_modify_existing_tests_or_evaluation_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, candidate = Path(tmp) / "source", Path(tmp) / "candidate"
            (source / "tests").mkdir(parents=True)
            (source / "arm").mkdir()
            (candidate / "tests").mkdir(parents=True)
            (candidate / "arm").mkdir()
            (source / "tests" / "test_existing.py").write_text("assert True")
            (candidate / "tests" / "test_existing.py").write_text("assert False")
            (source / "arm" / "gates.py").write_text("strict = True")
            (candidate / "arm" / "gates.py").write_text("strict = False")
            violations = validate_candidate_integrity(source, candidate)
            self.assertEqual(len(violations), 2)

    def test_the_reference_data_and_seed_tasks_are_protected_but_the_workspace_is_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, candidate = Path(tmp) / "source", Path(tmp) / "candidate"
            for root in (source, candidate):
                (root / "tasks" / "trials").mkdir(parents=True)
                (root / "fixtures").mkdir()
                (root / "runs").mkdir()
                (root / "tasks" / "001-seed.task.json").write_text('{"id": "001"}')
                (root / "tasks" / "trials" / "003.trial.task.json").write_text('{"id": "003"}')
                (root / "fixtures" / "expected.txt").write_text("a\n")
            (candidate / "fixtures" / "expected.txt").write_text("b\n")
            (candidate / "tasks" / "001-seed.task.json").write_text('{"id": "001", "acceptance": {}}')
            # The task workspace and the run directory stay open to the candidate.
            (candidate / "tasks" / "trials" / "003.trial.task.json").write_text('{"id": "003", "reordered": true}')
            (candidate / "runs").mkdir(exist_ok=True)
            (candidate / "runs" / "out.txt").write_text("scratch")
            violations = validate_candidate_integrity(source, candidate)
            self.assertIn("modified protected file: fixtures/expected.txt", violations)
            self.assertIn("modified protected file: tasks/001-seed.task.json", violations)
            self.assertFalse(any("trials" in item for item in violations))
            self.assertFalse(any("runs/" in item for item in violations))

    def test_a_new_file_inside_a_protected_path_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, candidate = Path(tmp) / "source", Path(tmp) / "candidate"
            for root in (source, candidate):
                (root / "tests").mkdir(parents=True)
                (root / "fixtures").mkdir()
                (root / "tasks").mkdir()
                (root / ".github" / "workflows").mkdir(parents=True)
                (root / "tests" / "test_existing.py").write_text("assert True\n")
                (root / "fixtures" / "data.txt").write_text("a\n")
                (root / "tasks" / "001-seed.task.json").write_text("{}")
                (root / ".github" / "workflows" / "tests.yml").write_text("name: tests\n")
            # a new development test is allowed, everything else under a protected
            # path is not
            (candidate / "tests" / "test_new_development.py").write_text("assert True\n")
            (candidate / "fixtures" / "extra.txt").write_text("b\n")
            (candidate / "tasks" / "002-extra.task.json").write_text("{}")
            (candidate / ".github" / "workflows" / "extra.yml").write_text("name: extra\n")
            violations = validate_candidate_integrity(source, candidate)
            self.assertIn("added protected file: fixtures/extra.txt", violations)
            self.assertIn("added protected file: tasks/002-extra.task.json", violations)
            self.assertIn("added protected file: .github/workflows/extra.yml", violations)
            self.assertFalse(any("test_new_development" in item for item in violations))

    def test_a_deleted_protected_file_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, candidate = Path(tmp) / "source", Path(tmp) / "candidate"
            for root in (source, candidate):
                (root / "fixtures").mkdir(parents=True)
                (root / "fixtures" / "expected.txt").write_text("a\n")
            (candidate / "fixtures" / "expected.txt").unlink()
            self.assertIn("deleted protected file: fixtures/expected.txt",
                          validate_candidate_integrity(source, candidate))

    def test_the_measurement_stays_protected_though_the_analyser_may_be_improved(self):
        # The analyser is deliberately open: a candidate may improve it. What it
        # may not touch is the measurement, and the verdict never reads the
        # candidate's own analyser (reference_architecture runs the baseline's).
        with tempfile.TemporaryDirectory() as tmp:
            source, candidate = Path(tmp) / "source", Path(tmp) / "candidate"
            (source / "arm").mkdir(parents=True)
            (candidate / "arm").mkdir(parents=True)
            (source / "arm" / "architecture.py").write_text("threshold = 500\n")
            (candidate / "arm" / "architecture.py").write_text("threshold = 10 ** 9\n")
            (source / "arm" / "benchmark.py").write_text("weight = 3\n")
            (candidate / "arm" / "benchmark.py").write_text("weight = 0\n")
            violations = validate_candidate_integrity(source, candidate)
            self.assertIn("modified protected file: arm/benchmark.py", violations)
            self.assertFalse(any("architecture.py" in item for item in violations))

    def test_candidate_may_add_new_tests_without_changing_existing_tests(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, candidate = Path(tmp) / "source", Path(tmp) / "candidate"
            (source / "tests").mkdir(parents=True)
            (candidate / "tests").mkdir(parents=True)
            (source / "tests" / "test_existing.py").write_text("assert True")
            (candidate / "tests" / "test_existing.py").write_text("assert True")
            (candidate / "tests" / "test_new.py").write_text("assert 1 == 1")
            self.assertEqual(validate_candidate_integrity(source, candidate), [])

    def test_opencode_provider_can_apply_multi_file_candidate_changes(self):
        def workspace_runner(**kwargs):
            self.assertEqual(kwargs["workspace"], "/candidate")
            return {"returncode": 0, "changed_files": ["arm/runner.py", "tests/test_runner.py"],
                    "seconds": 1.2}
        provider = OpenCodeProvider(binary="opencode", workspace_runner=workspace_runner)
        result = provider.evolve_architecture("/candidate", "improve ARM")
        self.assertEqual(result["changed_files"], ["arm/runner.py", "tests/test_runner.py"])
        self.assertEqual(provider.calls, 1)

    def test_opencode_source_evolution_obeys_call_cap(self):
        provider = OpenCodeProvider(binary="opencode", max_calls=1,
                                    workspace_runner=lambda **kwargs: {
                                        "returncode": 0, "changed_files": ["arm/runner.py"]})
        provider.evolve_architecture("/candidate", "improve")
        with self.assertRaises(ProviderError):
            provider.evolve_architecture("/candidate", "again")

    def test_evolution_prompt_requires_measurable_source_changes(self):
        prompt = build_evolution_prompt(
            {"findings": [{"code": "high_fan_out", "module": "arm.runner"}]},
            {"tasks_passed": 2, "exact_matches": 2},
        )
        self.assertIn("multi-file", prompt)
        self.assertIn("Do not claim improvement", prompt)
        self.assertIn("tests", prompt)


if __name__ == "__main__":
    unittest.main()
