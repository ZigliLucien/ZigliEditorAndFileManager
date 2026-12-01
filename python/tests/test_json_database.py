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

    def test_import_pipe_addresses(self):
        from zefm.server.json_database import import_database, new_database_page
        original = ("Jack Smith | 139 Axle Road, Jonesville, IN | 0644-566-7806 | business\n"
                    "Mary Brown | 24 Oak Street | | family\n")
        source = self.root / "addresses.txt"
        source.write_text(original, encoding="utf-8")
        relative = import_database(self.files, ".", "addresses.json", source.name, "",
                                   "pipe", "no", "Name, Address, Telephone, Category", "")
        data, _, _ = read_database(self.files, relative)
        self.assertEqual(data["data"][0]["Address"], "139 Axle Road, Jonesville, IN")
        self.assertEqual(data["data"][0]["Telephone"], "0644-566-7806")
        self.assertIsNone(data["data"][1]["Telephone"])
        self.assertEqual(source.read_text(encoding="utf-8"), original)
        self.assertIn("Import existing records", new_database_page(".", "token"))
        with self.assertRaises(BrowserError):
            import_database(self.files, ".", "addresses.json", source.name, "",
                            "pipe", "no", "Name, Address, Telephone, Category", "")

    def test_import_csv_and_json(self):
        from zefm.server.json_database import import_database
        relative = import_database(self.files, ".", "scores", "",
                                   'Name,Address,Score\nA,"One Main St\nJonesville, IN",95\n',
                                   "csv", "yes", "", "Score")
        data, _, _ = read_database(self.files, relative)
        self.assertEqual(data["data"][0]["Score"], 95)
        self.assertEqual(data["data"][0]["Address"], "One Main St\nJonesville, IN")
        self.assertIn("One Main St\nJonesville, IN</textarea>",
                      database_page(self.files, relative, "token"))
        relative = import_database(self.files, ".", "contacts", "",
                                   '[{"Name":"A","ZIP":"00123"},{"Name":"B","Notes":"Friend"}]',
                                   "json", "no", "", "")
        data, _, _ = read_database(self.files, relative)
        self.assertEqual(data["data"][0]["ZIP"], "00123")
        self.assertIsNone(data["data"][1]["ZIP"])
        self.assertIsNone(data["data"][0]["Notes"])

    def test_import_rejects_invalid_records_without_creating_file(self):
        from zefm.server.json_database import import_database
        for records, fmt, fields, numeric in [
            ("A|B|C", "pipe", "Name,Address", ""),
            ("A|oops", "pipe", "Name,Score", "Score"),
            ('[{"Name":"A","Address":{"city":"X"}}]', "json", "", ""),
            ('[{"Name":"A","Name":"B"}]', "json", "", ""),
        ]:
            with self.assertRaises(BrowserError):
                import_database(self.files, ".", "invalid.json", "", records,
                                fmt, "no", fields, numeric)
            self.assertFalse((self.root / "invalid.json").exists())

    def test_review_and_delete_database_records(self):
        from zefm.server.json_database import delete_preview, delete_database_rows
        relative = self.create(names="Adams\nBrown\nDavis\nSmith\nWilson", blanks=0)
        data, original, digest = read_database(self.files, relative)
        review = delete_preview(self.files, relative, digest, "2,4-5", "token")
        self.assertIn("3 of 5", review)
        self.assertIn("Brown", review)
        self.assertIn("Smith", review)
        self.assertIn("Wilson", review)
        self.assertNotIn("Adams", review)
        self.assertIn("Confirm permanent deletion", review)
        self.assertEqual(read_database(self.files, relative)[1], original)
        self.assertFalse(list(self.root.glob("*.bak")))
        count, backup = delete_database_rows(self.files, relative, digest, "2,4-5")
        self.assertEqual(count, 3)
        self.assertEqual((self.root / backup).read_text(encoding="utf-8"), original)
        changed, _, new_digest = read_database(self.files, relative)
        self.assertEqual(changed["schema"], data["schema"])
        self.assertEqual(changed["data"], [data["data"][0], data["data"][2]])
        with self.assertRaises(BrowserError):
            delete_database_rows(self.files, relative, digest, "1")
        count, _ = delete_database_rows(self.files, relative, new_digest, "1-2")
        self.assertEqual(count, 2)
        empty, _, _ = read_database(self.files, relative)
        self.assertEqual(empty["schema"], data["schema"])
        self.assertEqual(empty["data"], [])

    def test_delete_rejects_invalid_selection_and_open_file(self):
        from zefm.server.json_database import delete_database_rows
        relative = self.create()
        _, original, digest = read_database(self.files, relative)
        for expression in ("", "0", "4", "3-1", "-1", "1.2", "abc"):
            with self.assertRaises(BrowserError):
                delete_database_rows(self.files, relative, digest, expression)
        with self.assertRaises(BrowserError):
            delete_database_rows(self.files, relative, digest, "1", lambda path: True)
        self.assertEqual(read_database(self.files, relative)[1], original)
        self.assertFalse(list(self.root.glob("*.bak")))
        self.assertIn("Review deletion", database_page(self.files, relative, "token"))
