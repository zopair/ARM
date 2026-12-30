import unittest

from arm.library import Library, LibraryError
from tests.helpers import make_root

CODE = "def run(text, params=None):\n    return {'output': text}\n"


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.root = make_root()
        self.library = Library(self.root)

    def promote(self, **overrides):
        fields = dict(name="dedupe_lines", code=CODE, entry_point="run",
                      purpose="Remove duplicate lines from text.",
                      inputs=["text: str"], outputs=["dict with output: str"],
                      keywords=["dedupe", "unique", "duplicates", "lines"],
                      source="built by ARM", licence="in-repo")
        fields.update(overrides)
        return self.library.promote(**fields)

    def test_promote_writes_tool_and_manifest_entry(self):
        self.promote()
        self.assertTrue((self.root / "library" / "tools" / "dedupe_lines.py").exists())
        entry = self.library.find("dedupe_lines")
        for field in ("name", "purpose", "inputs", "outputs", "keywords",
                      "test_status", "source", "licence"):
            self.assertIn(field, entry)
        self.assertEqual(entry["test_status"], "passed")

    def test_search_finds_tool_by_keywords(self):
        self.promote()
        hits = self.library.search({"capability": "dedupe lines of text",
                                    "keywords": ["dedupe", "unique", "urls"]})
        self.assertTrue(hits)
        self.assertEqual(hits[0].name, "dedupe_lines")

    def test_search_returns_nothing_for_unrelated_need(self):
        self.promote()
        hits = self.library.search({"capability": "extract tables from a scanned pdf",
                                    "keywords": ["ocr", "pdf", "table"]})
        self.assertEqual(hits, [])

    def test_promote_refuses_empty_code(self):
        with self.assertRaises(LibraryError):
            self.promote(code="   ")

    def test_promote_refuses_incomplete_entry(self):
        with self.assertRaises(LibraryError):
            self.promote(purpose="")

    def test_reuse_count_increments(self):
        self.promote()
        entry = self.library.record_reuse("dedupe_lines")
        self.assertEqual(entry["reuse_count"], 1)
        entry = self.library.record_reuse("dedupe_lines")
        self.assertEqual(entry["reuse_count"], 2)

    def test_unknown_tool_cannot_be_marked_reused(self):
        with self.assertRaises(LibraryError):
            self.library.record_reuse("not_a_tool")


if __name__ == "__main__":
    unittest.main()
