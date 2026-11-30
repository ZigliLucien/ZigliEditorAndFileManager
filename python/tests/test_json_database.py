import json
import tempfile
import unittest
from pathlib import Path

from zefm.server.file_manager import BrowserError, LocalFiles
from zefm.server.json_database import (
    create_database, database_page, read_database, save_database_row,
)
from zefm.server.routes import permitted


class JsonDatabaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.files = LocalFiles(self.root)

    def create(self, names="Adams\nBrown", blanks=1):
        return create_database(self.files, ".", "grades.json",
                               "Name, Exam 1, Exam 2, Final, Grade",
                               "Exam 1, Exam 2, Final", names, blanks)

    def test_create_edit_and_backup(self):
        relative = self.create()
        data, original, digest = read_database(self.files, relative)
        self.assertEqual(len(data["data"]), 3)
        self.assertEqual(data["data"][0]["Name"], "Adams")
        self.assertIsNone(data["data"][0]["Exam 1"])
        self.assertEqual(set(data["data"][2].values()), {None})
        values = {"0": "Adams", "1": "87", "2": "92.5", "3": "", "4": "A"}
        self.assertEqual(save_database_row(self.files, relative, digest, 1, values), 1)
        data, _, digest2 = read_database(self.files, relative)
        self.assertEqual(data["data"][0], {"Name": "Adams", "Exam 1": 87,
                                           "Exam 2": 92.5, "Final": None, "Grade": "A"})
        backups = list(self.root.glob("grades.json.backup-*.bak"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), original)
        with self.assertRaises(BrowserError):
            save_database_row(self.files, relative, digest, 1, values)
        self.assertEqual(save_database_row(self.files, relative, digest2, 0, {}), 4)
        data, _, digest3 = read_database(self.files, relative)
        self.assertEqual(set(data["data"][-1].values()), {None})
        self.assertNotEqual(digest2, digest3)

    def test_validation_and_no_overwrite(self):
        relative = self.create()
        data, original, digest = read_database(self.files, relative)
        with self.assertRaises(BrowserError):
            self.create()
        with self.assertRaises(BrowserError):
            save_database_row(self.files, relative, digest, 1,
                              {"0": "Adams", "1": "abc", "2": "", "3": "", "4": ""})
        with self.assertRaises(BrowserError):
            save_database_row(self.files, relative, digest, 0, {}, lambda path: True)
        self.assertEqual(read_database(self.files, relative)[1], original)
        self.assertFalse(list(self.root.glob("*.bak")))
        (self.root / "ordinary.json").write_text('[{"name":"A"}]', encoding="utf-8")
        with self.assertRaises(BrowserError):
            read_database(self.files, "ordinary.json")

    def test_editor_page_and_empty_schema(self):
        relative = self.create(names="", blanks=0)
        page = database_page(self.files, relative, "token")
        self.assertIn("Add blank row", page)
        self.assertIn("<th>Exam 1</th>", page)
        self.assertIn("DataFrame view", page)
        for route in ("/database", "/new-database"):
            self.assertTrue(permitted("GET", route))
            self.assertTrue(permitted("POST", route))
        try:
            import pandas
        except ImportError:
            return
        from zefm.server.pandas_table import dataframe_preview
        result = dataframe_preview(self.files, relative)
        self.assertIn("Columns (5 of 5 visible)", result)
        self.assertIn("Edit JSON database", result)
        self.assertIn("0 matching rows of 0", result)

    def test_add_field_to_existing_database(self):
        from zefm.server.json_database import add_database_field
        relative = self.create()
        data, original, digest = read_database(self.files, relative)
        add_database_field(self.files, relative, digest, "Christmas cards 2026", "string")
        changed, _, new_digest = read_database(self.files, relative)
        self.assertEqual(changed["schema"]["fields"][-1],
                         {"name": "Christmas cards 2026", "type": "string"})
        for old, new in zip(data["data"], changed["data"]):
            self.assertEqual(new, dict(old, **{"Christmas cards 2026": None}))
        self.assertNotEqual(digest, new_digest)
        self.assertEqual(len(list(self.root.glob("*.bak"))), 1)
        with self.assertRaises(BrowserError):
            add_database_field(self.files, relative, digest, "Another", "string")
        with self.assertRaises(BrowserError):
            add_database_field(self.files, relative, new_digest, "Name", "string")
