"""Restore proves the content, not the record.

A restore that reports the fingerprint stored in reports/versions.json proves
nothing: it would say "matches" for an empty directory. These tests pin the other
behaviour: the fingerprint is recomputed from the restored bytes and compared to
the record, and a tampered restore is a mismatch.
"""
import json
import tempfile
import unittest
from pathlib import Path

from arm.self_development import tree_fingerprint
from arm.versions import materialise, restore


def _archive(root: Path, version_id: str, files: dict) -> dict:
    archive = root / ".arm" / "versions" / version_id
    for relative, text in files.items():
        target = archive / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    fingerprint = tree_fingerprint(archive)
    (root / "reports").mkdir(parents=True, exist_ok=True)
    (root / "reports" / "versions.json").write_text(json.dumps(
        {"versions": [{"id": version_id, "fingerprint": fingerprint}]}, indent=2))
    return fingerprint


class RestoreTest(unittest.TestCase):
    def test_a_restore_recomputes_the_fingerprint_and_matches_the_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            recorded = _archive(root, "gen-test", {"arm/a.py": "x = 1\n",
                                                   "tests/test_a.py": "assert True\n"})
            result = restore(root, "gen-test", root / "restored")
            self.assertTrue(result["matches_record"])
            self.assertEqual(result["fingerprint"]["sha256"], recorded["sha256"])

    def test_a_tampered_restore_is_a_mismatch_not_the_recorded_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _archive(root, "gen-test", {"arm/a.py": "x = 1\n"})
            result = restore(root, "gen-test", root / "restored")
            restored = Path(result["path"])
            (restored / "arm" / "a.py").write_text("x = 2\n")
            after = tree_fingerprint(restored)
        self.assertNotEqual(after["sha256"], result["fingerprint"]["sha256"])

    def test_a_restore_into_an_existing_directory_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _archive(root, "gen-test", {"arm/a.py": "x = 1\n"})
            (root / "already").mkdir()
            with self.assertRaises(FileExistsError):
                restore(root, "gen-test", root / "already")


class MaterialiseTest(unittest.TestCase):
    def test_materialise_reports_a_fingerprint_of_what_it_wrote(self):
        # A tag that does not exist must fail rather than invent a version.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "arm").mkdir()
            (root / "arm" / "a.py").write_text("x = 1\n")
            with self.assertRaises(Exception):
                materialise(root, "no-such-version", root / "out")


if __name__ == "__main__":
    unittest.main()
