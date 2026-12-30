"""Regression tests for lazy provider exports and the architecture check tool."""

import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from arm.agent_tools import architecture_check
from arm.architecture import inspect_architecture

REPO = Path(__file__).resolve().parents[1]


def tree(root: Path, files: dict) -> Path:
    (root / "arm").mkdir(parents=True, exist_ok=True)
    for name, source in files.items():
        (root / "arm" / name).write_text(source, encoding="utf-8")
    return root


class ArchitectureCheckToolTests(unittest.TestCase):
    def test_diff_reports_named_finding_removal_and_penalty_drop(self):
        baseline = {
            "findings": [
                {"code": "dependency_cycle", "module": "arm.providers", "severity": "high"},
                {"code": "large_module", "module": "arm.runner", "severity": "medium"},
            ]
        }
        candidate = {
            "findings": [
                {"code": "large_module", "module": "arm.runner", "severity": "medium"},
            ]
        }

        result = architecture_check.diff_reports(baseline, candidate)

        self.assertEqual(result["resolved"], ["dependency_cycle:arm.providers"])
        self.assertEqual(result["introduced"], [])
        self.assertEqual(result["baseline_penalty"], 4)
        self.assertEqual(result["candidate_penalty"], 1)
        self.assertTrue(result["no_worse"])
        self.assertTrue(result["resolved_cycle"])

    def test_diff_reports_rejects_a_new_finding_even_when_penalty_drops(self):
        baseline = {
            "findings": [
                {"code": "dependency_cycle", "module": "arm.providers", "severity": "high"},
            ]
        }
        candidate = {
            "findings": [
                {"code": "high_fan_out", "module": "arm.new_module", "severity": "medium"},
            ]
        }

        result = architecture_check.diff_reports(baseline, candidate)

        self.assertEqual(result["resolved"], ["dependency_cycle:arm.providers"])
        self.assertEqual(result["introduced"], ["high_fan_out:arm.new_module"])
        self.assertEqual(result["candidate_penalty"], 1)
        self.assertFalse(result["no_worse"])

    def test_finding_ids_ignore_malformed_entries_and_deduplicate(self):
        report = {
            "findings": [
                {"code": "large_module", "module": "arm.runner", "severity": "medium"},
                {"code": "large_module", "module": "arm.runner", "severity": "medium"},
                {"code": "large_module"},
                {"module": "arm.runner"},
            ]
        }
        self.assertEqual(architecture_check.finding_ids(report), ["large_module:arm.runner"])

    def test_check_tree_compares_real_temporary_trees(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory) / "baseline"
            cand = Path(directory) / "candidate"
            tree(base, {
                "__init__.py": "",
                "a.py": "from arm.b import value\n",
                "b.py": "from arm.a import value\n",
            })
            tree(cand, {
                "__init__.py": "",
                "a.py": "value = 1\n",
                "b.py": "value = 2\n",
            })

            result = architecture_check.check_tree(cand, base)

            self.assertEqual(result["findings"], [])
            self.assertEqual(result["penalty"], 0)
            self.assertIn("dependency_cycle:arm.a", result["baseline_findings"])
            self.assertIn("dependency_cycle:arm.a", result["comparison"]["resolved"])
            self.assertEqual(result["comparison"]["introduced"], [])
            self.assertTrue(result["comparison"]["no_worse"])

    def test_main_reports_json_and_status_for_regressions(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory) / "baseline"
            cand = Path(directory) / "candidate"
            tree(base, {"__init__.py": "", "a.py": "value = 1\n"})
            tree(cand, {
                "__init__.py": "",
                "a.py": "\n".join(
                    f"from arm.mod{index} import value" for index in range(4)
                ) + "\n",
                "mod0.py": "value = 0\n",
                "mod1.py": "value = 1\n",
                "mod2.py": "value = 2\n",
                "mod3.py": "value = 3\n",
            })

            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = architecture_check.main([str(cand), "--baseline", str(base)])

            self.assertEqual(status, 1)
            self.assertIn("high_fan_out:arm.a", output.getvalue())

    def test_main_returns_zero_when_nothing_gets_worse(self):
        with tempfile.TemporaryDirectory() as directory:
            root = tree(Path(directory), {"__init__.py": "", "a.py": "value = 1\n"})
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = architecture_check.main([str(root)])

            self.assertEqual(status, 0)
            self.assertIn('"findings": []', output.getvalue())


class ProviderPackageTests(unittest.TestCase):
    def test_public_exports_resolve_on_first_access(self):
        import arm.providers as providers

        self.assertEqual(providers.DryRunProvider().name, "dry-run")
        for name in providers.__all__:
            self.assertTrue(hasattr(providers, name), name)

    def test_unknown_attribute_raises_attribute_error(self):
        import arm.providers as providers

        with self.assertRaises(AttributeError):
            getattr(providers, "NotAProvider")

    def test_importing_the_package_does_not_eagerly_load_implementations(self):
        script = (
            "import sys\n"
            "import arm.providers as providers\n"
            "eager = [name for name in (\n"
            "    'arm.providers.dry_run', 'arm.providers.gemini',\n"
            "    'arm.providers.opencode', 'arm.providers.registry_provider'\n"
            ") if name in sys.modules]\n"
            "assert eager == [], eager\n"
            "from arm.providers import DryRunProvider, ProviderError\n"
            "assert DryRunProvider.name == 'dry-run'\n"
            "assert issubclass(ProviderError, RuntimeError)\n"
            "assert 'arm.providers.dry_run' in sys.modules\n"
        )
        completed = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(REPO),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)

    def test_provider_package_has_no_cycle_or_fan_out_finding(self):
        report = inspect_architecture(REPO)
        identities = {
            f"{item['code']}:{item['module']}" for item in report.get("findings", [])
        }
        self.assertNotIn("dependency_cycle:arm.providers", identities)
        self.assertNotIn("high_fan_out:arm.providers", identities)


if __name__ == "__main__":
    unittest.main()
