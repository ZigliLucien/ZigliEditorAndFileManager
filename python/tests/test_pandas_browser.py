import tempfile
import unittest
from pathlib import Path

from zefm.server.file_manager import LocalFiles, BrowserError
from zefm.server.pandas_table import dataframe_preview

try:
    import pandas
except ImportError:
    pandas = None


@unittest.skipIf(pandas is None, "optional pandas dependency")
class PandasBrowserTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.files = LocalFiles(self.root)
        self.source = self.root / "data.csv"
        self.source.write_text("Code,Name,Value\n001,Alpha,100\n002,Beta,2\n003,Alpha,10\n", encoding="utf-8")

    def test_numeric_sort_preserves_text(self):
        result = dataframe_preview(self.files, "data.csv", sort="Value", sort_type="number")
        self.assertLess(result.index("<td>002</td>"), result.index("<td>003</td>"))
        self.assertLess(result.index("<td>003</td>"), result.index("<td>001</td>"))
        self.assertIn(">2</a></th>", result)

    def test_column_filter(self):
        result = dataframe_preview(self.files, "data.csv", contains="Alpha", column="Name")
        self.assertIn("2 matching rows of 3", result)
        self.assertNotIn("<td>002</td>", result)

    def test_pagination(self):
        self.source.write_text("N\n" + "\n".join(str(i) for i in range(1, 81)), encoding="utf-8")
        result = dataframe_preview(self.files, "data.csv", page=2, page_size=25)
        self.assertIn("Page 2 of 4", result)
        self.assertIn("<td>26</td>", result)
        self.assertNotIn("<td>25</td>", result)

    def test_validation(self):
        for options in ({"page": 0}, {"page_size": 999}, {"column": "missing"}, {"sort_type": "bad"}):
            with self.assertRaises(BrowserError):
                dataframe_preview(self.files, "data.csv", **options)

    def test_json_records_and_nested_values(self):
        import json
        source = self.root / "papers.json"
        records = [{"id": "001", "year": 2020, "authors": [{"name": "Ada"}]},
                   {"id": "002", "year": 2023, "authors": [], "notes": None}]
        source.write_text(json.dumps(records), encoding="utf-8")
        result = dataframe_preview(self.files, source.name, contains="Ada", column="authors")
        self.assertIn("1 matching rows of 2", result)
        data = json.loads(dataframe_preview(self.files, source.name, export="json"))
        self.assertEqual(data[0]["id"], "001")
        self.assertEqual(data[0]["year"], 2020)
        self.assertEqual(data[0]["authors"], [{"name": "Ada"}])
        self.assertIsNone(data[1]["notes"])

    def test_jsonl_and_table_orientation(self):
        import json
        source = self.root / "data.jsonl"
        source.write_text('{"id":"001","amount":10}\n{"id":"002","amount":2}\n', encoding="utf-8")
        data = json.loads(dataframe_preview(self.files, source.name, sort="amount",
                                           sort_type="number", export="json"))
        self.assertEqual([row["id"] for row in data], ["002", "001"])
        table = self.root / "table.json"
        table.write_text(json.dumps({"schema": {"fields": []}, "data": data}), encoding="utf-8")
        self.assertEqual(json.loads(dataframe_preview(self.files, table.name, export="json")), data)

    def test_invalid_jsonl(self):
        source = self.root / "bad.jsonl"
        source.write_text('{"id":1}\ninvalid\n', encoding="utf-8")
        with self.assertRaises(BrowserError):
            dataframe_preview(self.files, source.name)

    def test_clickable_urls_in_nested_json(self):
        import json
        source = self.root / "links.jsonl"
        record = {"url": "https://example.org/p?a=1&b=2",
                  "pdf": {"url": "https://example.org/p.pdf"},
                  "notes": "<script>alert(1)</script> javascript:alert(1)"}
        source.write_text(json.dumps(record) + "\n", encoding="utf-8")
        result = dataframe_preview(self.files, source.name)
        self.assertIn('href="https://example.org/p?a=1&amp;b=2"', result)
        self.assertIn('href="https://example.org/p.pdf"', result)
        self.assertIn('target="_blank" rel="noopener noreferrer"', result)
        self.assertNotIn("<script>", result)
        self.assertNotIn('href="javascript:', result)
        self.assertEqual(json.loads(dataframe_preview(self.files, source.name, export="json")), [record])

    def test_cache_reuses_source_and_invalidates(self):
        from unittest.mock import patch
        from zefm.server import pandas_table as table
        with patch.object(table, "_read_frame", wraps=table._read_frame) as read:
            dataframe_preview(self.files, "data.csv", page=1)
            dataframe_preview(self.files, "data.csv", sort="Value", sort_type="number")
            dataframe_preview(self.files, "data.csv", contains="Alpha")
            self.assertEqual(read.call_count, 1)
            self.source.write_text("Code,Name,Value\n009,New,12345\n", encoding="utf-8")
            result = dataframe_preview(self.files, "data.csv")
            self.assertEqual(read.call_count, 2)
            self.assertIn("<td>009</td>", result)
            self.assertNotIn("<td>001</td>", result)

    def test_cache_full_export_is_not_truncated(self):
        import json
        self.source.write_text("N\n" + "\n".join(str(i) for i in range(1100)), encoding="utf-8")
        dataframe_preview(self.files, "data.csv")
        records = json.loads(dataframe_preview(self.files, "data.csv", export="json"))
        self.assertEqual(len(records), 1100)
        self.assertEqual(records[-1]["N"], "1099")

    def test_bib_preview_and_export_share_parse(self):
        from unittest.mock import patch
        from zefm.server import pandas_table as table
        try:
            from bibtexparser.bparser import BibTexParser
        except ImportError:
            self.skipTest("optional bibtexparser 1.x dependency")
        source = self.root / "refs.bib"
        source.write_text("@article{a, title={A}, year={2025}}\n"
                          "@article{b, title={B}, year={2024}}\n", encoding="utf-8")
        with patch.object(table, "_read_bib_records", wraps=table._read_bib_records) as read:
            dataframe_preview(self.files, source.name)
            dataframe_preview(self.files, source.name, sort="year")
            dataframe_preview(self.files, source.name, export="bib")
            self.assertEqual(read.call_count, 1)

    def test_decimal_totals_all_matching_rows(self):
        import json
        source = self.root / "budget.json"
        records = [{"category": "Food", "amount": "0.10", "budget": "1.00"},
                   {"category": "Food", "amount": "0.20", "budget": "2.00"},
                   {"category": "Other", "amount": "99.00", "budget": "99.00"},
                   {"category": "Food", "amount": None, "budget": "0.00"}]
        source.write_text(json.dumps(records), encoding="utf-8")
        original = source.read_bytes()
        options = dict(contains="Food", column="category", total1="amount", total2="budget")
        result = dataframe_preview(self.files, source.name, **options)
        self.assertIn("<strong>0.30</strong>", result)
        self.assertIn("<strong>3.00</strong>", result)
        exported = json.loads(dataframe_preview(self.files, source.name, export="json", **options))
        self.assertEqual(len(exported), 4)
        self.assertEqual(exported[-1]["__summary__"], "Total")
        self.assertEqual(exported[-1]["amount"], "0.30")
        self.assertEqual(source.read_bytes(), original)

    def test_totals_beyond_preview_limit(self):
        self.source.write_text("Amount\n" + "0.01\n" * 1100, encoding="utf-8")
        result = dataframe_preview(self.files, "data.csv", total1="Amount", page=2)
        self.assertIn("<strong>11.00</strong>", result)
        self.assertIn("1100 matching rows of 1100", result)

    def test_total_invalid_numeric_value(self):
        with self.assertRaises(BrowserError):
            dataframe_preview(self.files, "data.csv", total1="Name")

    def test_index_oriented_json(self):
        import json
        source = self.root / "monthly.json"
        records = {"JAN": {"visa": 500.0, "chase": 3084.63},
                   "FEB": {"visa": 500.0, "chase": 2690.24}}
        source.write_text(json.dumps(records), encoding="utf-8")
        result = dataframe_preview(self.files, source.name, total1="chase")
        self.assertIn("<td>JAN</td>", result)
        self.assertIn("<td>FEB</td>", result)
        self.assertIn("<strong>5774.87</strong>", result)
        exported = json.loads(dataframe_preview(self.files, source.name, export="json"))
        self.assertEqual(exported, [{"index": key, **value} for key, value in records.items()])
        self.assertEqual(json.loads(source.read_text(encoding="utf-8")), records)

    def test_index_oriented_json_field_collision(self):
        import json
        source = self.root / "indexed.json"
        source.write_text('{"A":{"index":12},"B":{"index":13}}', encoding="utf-8")
        exported = json.loads(dataframe_preview(self.files, source.name, export="json"))
        self.assertEqual(exported, [{"_index": "A", "index": 12},
                                    {"_index": "B", "index": 13}])

    def test_transpose_indexed_json(self):
        import json
        source = self.root / "months.json"
        source.write_text('{"JAN":{"visa":500,"chase":100},"FEB":{"visa":600,"chase":200}}',
                          encoding="utf-8")
        original = source.read_bytes()
        records = json.loads(dataframe_preview(self.files, source.name, transpose=True, export="json"))
        self.assertEqual(records, [{"field": "visa", "JAN": 500, "FEB": 600},
                                   {"field": "chase", "JAN": 100, "FEB": 200}])
        result = dataframe_preview(self.files, source.name, transpose=True, total1="JAN")
        self.assertIn("<strong>600</strong>", result)
        self.assertIn("Normal view", result)
        normal = dataframe_preview(self.files, source.name)
        self.assertIn("<td>JAN</td>", normal)
        self.assertEqual(source.read_bytes(), original)

    def test_transpose_csv_and_width_limit(self):
        import json
        records = json.loads(dataframe_preview(self.files, "data.csv", transpose=True, export="json"))
        self.assertEqual(records[0], {"field": "Code", "1": "001", "2": "002", "3": "003"})
        self.source.write_text("N\n" + "1\n" * 100, encoding="utf-8")
        with self.assertRaises(BrowserError):
            dataframe_preview(self.files, "data.csv", transpose=True)

    def test_large_json_and_complete_pagination(self):
        import json
        source = self.root / "large.json"
        rows = [{"id": i, "notes": "a" * 900} for i in range(2500)]
        source.write_text(json.dumps(rows), encoding="utf-8")
        self.assertGreater(source.stat().st_size, 2 * 1024 * 1024)
        result = dataframe_preview(self.files, source.name, page=100, page_size=25,
                                   hidden='["notes"]')
        self.assertIn("Page 100 of 100", result)
        self.assertIn("2500 matching rows of 2500", result)
        self.assertIn("<td>2499</td>", result)

    def test_visible_columns_export_and_hidden_filter(self):
        import json
        result = dataframe_preview(self.files, "data.csv", hidden='["Name"]',
                                   contains="Alpha", column="Name", total1="Value")
        self.assertIn("Columns (2 of 3 visible)", result)
        self.assertNotIn("<td>Alpha</td>", result)
        self.assertIn("<strong>110</strong>", result)
        records = json.loads(dataframe_preview(self.files, "data.csv",
                             hidden='["Name"]', contains="Alpha", column="Name", export="json"))
        self.assertEqual(records, [{"Code": "001", "Value": "100"},
                                   {"Code": "003", "Value": "10"}])
        for hidden in ('["unknown"]', '["Code","Name","Value"]', '{}'):
            with self.assertRaises(BrowserError):
                dataframe_preview(self.files, "data.csv", hidden=hidden)

    def test_oversized_json_cell_kept_in_export(self):
        import json
        source = self.root / "long.json"
        value = "a" * 13000 + " searchable tail"
        source.write_text(json.dumps([{"notes": value}]), encoding="utf-8")
        result = dataframe_preview(self.files, source.name, contains="searchable tail")
        self.assertIn("preview shortened", result)
        self.assertIn("1 matching rows of 1", result)
        exported = json.loads(dataframe_preview(self.files, source.name, export="json"))
        self.assertEqual(exported, [{"notes": value}])

    def test_undefined_bib_string_keeps_records(self):
        import json
        try:
            from bibtexparser.bparser import BibTexParser
        except ImportError:
            self.skipTest("optional bibtexparser 1.x dependency")
        source = self.root / "undefined.bib"
        source.write_text('@string{journalname = "Journal"}\n'
                          '@article{a, author=john # { Smith}, title={First}, journal=journalname}\n'
                          '@article{b, author={Jane}, title={Second}, month=jan}\n',
                          encoding="utf-8")
        original = source.read_bytes()
        result = dataframe_preview(self.files, source.name)
        self.assertIn("Unresolved BibTeX strings:", result)
        self.assertIn("john Smith", result)
        records = json.loads(dataframe_preview(self.files, source.name, export="json"))
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["author"], "john Smith")
        self.assertEqual(records[0]["journal"], "Journal")
        self.assertEqual(records[1]["month"], "January")
        self.assertEqual(source.read_bytes(), original)

    def test_direct_row_navigation(self):
        self.source.write_text("N\n" + "\n".join(str(i) for i in range(1, 101)), encoding="utf-8")
        result = dataframe_preview(self.files, "data.csv", row_number=80, page_size=25)
        self.assertIn("Page 4 of 4", result)
        self.assertIn('id="selected-row"', result)
        self.assertIn("Located row 80 on page 4", result)
        self.assertIn('name="row"', result)
        self.assertIn('name="page"', result)

    def test_direct_row_navigation_after_sort_and_filter(self):
        self.source.write_text("N\n" + "\n".join(str(i) for i in range(1, 101)), encoding="utf-8")
        result = dataframe_preview(self.files, "data.csv", row_number=80,
                                   sort="N", sort_type="number", descending=True, page_size=25)
        self.assertIn("Located row 80 on page 1", result)
        result = dataframe_preview(self.files, "data.csv", row_number=80,
                                   contains="99", column="N", page_size=25)
        self.assertIn("Row 80 is not in the current filtered view.", result)
        self.assertNotIn('id="selected-row"', result)

    def test_nested_record_paths_and_cache_isolation(self):
        import json
        from unittest.mock import patch
        from zefm.server import pandas_table as table
        source = self.root / "feed.json"
        data = {"feed": {"entry": [{"title": "Alpha", "amount": 2},
                                  {"title": "Beta", "amount": 3}],
                         "other": [{"title": "Gamma", "amount": 9}]}}
        source.write_text(json.dumps(data), encoding="utf-8")
        original = source.read_bytes()
        with patch.object(table, "_read_frame", wraps=table._read_frame) as read:
            result = dataframe_preview(self.files, source.name, record_path=".feed.entry", total1="amount")
            self.assertIn("2 matching rows of 2", result)
            self.assertIn("<strong>5</strong>", result)
            self.assertIn('name="record_path"', result)
            self.assertIn('value=".feed.entry"', result)
            records = json.loads(dataframe_preview(self.files, source.name,
                                 record_path=".feed.entry", export="json"))
            self.assertEqual(records, data["feed"]["entry"])
            self.assertEqual(read.call_count, 1)
            other = json.loads(dataframe_preview(self.files, source.name,
                               record_path=".feed.other", export="json"))
            self.assertEqual(other, data["feed"]["other"])
            self.assertEqual(read.call_count, 2)
        self.assertEqual(source.read_bytes(), original)

    def test_record_path_validation(self):
        import json
        source = self.root / "nested.json"
        source.write_text(json.dumps({"groups": [{"paper list": [{"name": "A"}]}]}),
                          encoding="utf-8")
        records = json.loads(dataframe_preview(self.files, source.name,
                     record_path='.groups[0]["paper list"]', export="json"))
        self.assertEqual(records, [{"name": "A"}])
        for path in (".missing", ".groups[1]", ".groups | .[]", ".groups[0].missing"):
            with self.assertRaises(BrowserError):
                dataframe_preview(self.files, source.name, record_path=path)
        with self.assertRaises(BrowserError):
            dataframe_preview(self.files, "data.csv", record_path=".entry")

    def test_column_statistics(self):
        import json
        self.source.write_text("Name,Amount\nA,1.20\nB,2.40\nA,3.60\nA,\n", encoding="utf-8")
        for stat, expected in (("sum", "7.20"), ("mean", "2.4"), ("count", "3"),
                               ("min", "1.20"), ("max", "3.60"), ("median", "2.40"),
                               ("std", "1.2")):
            with self.subTest(stat=stat):
                records = json.loads(dataframe_preview(self.files, self.source.name,
                                     total1="Amount", stat=stat, export="json"))
                self.assertEqual(records[-1]["Amount"], expected)
        records = json.loads(dataframe_preview(self.files, self.source.name,
                             total1="Name", stat="count", export="json"))
        self.assertEqual(records[-1]["Name"], "4")
        result = dataframe_preview(self.files, self.source.name,
                                   total1="Amount", stat="mean", contains="A", column="Name")
        self.assertIn("<th>Mean</th>", result)
        self.assertIn("<strong>2.4</strong>", result)
        with self.assertRaises(BrowserError):
            dataframe_preview(self.files, self.source.name, stat="invalid")
        with self.assertRaises(BrowserError):
            dataframe_preview(self.files, self.source.name, total1="Name", stat="mean")

    def test_grouped_receipt_statistics(self):
        import json
        source = self.root / "receipts.json"
        rows = [{"date": "2025-12-01", "merchant": "A", "amount": "1.20"},
                {"date": "2026-01-05", "merchant": "B", "amount": "2.40"},
                {"date": "2026-01-09", "merchant": "A", "amount": "3.60"},
                {"date": "2026-02-01", "merchant": "A", "amount": "1.20"}]
        source.write_text(json.dumps({"receipts": rows}), encoding="utf-8")
        original = source.read_bytes()
        opts = dict(record_path=".receipts", total1="amount")
        result = dataframe_preview(self.files, source.name, group="date", period="month", **opts)
        self.assertIn("3 groups across 4 matching records", result)
        self.assertIn("Export grouped summary (all groups)", result)
        self.assertIn("<strong>8.40</strong>", result)
        grouped = json.loads(dataframe_preview(self.files, source.name, group="date",
                            period="month", export="json", **opts))
        self.assertEqual(grouped, [{"date": "2025-12", "Records": 1, "amount": "1.20"},
                                   {"date": "2026-01", "Records": 2, "amount": "6.00"},
                                   {"date": "2026-02", "Records": 1, "amount": "1.20"}])
        grouped = json.loads(dataframe_preview(self.files, source.name, group="date",
                            period="year", export="json", contains="A", column="merchant", **opts))
        self.assertEqual(grouped, [{"date": "2025", "Records": 1, "amount": "1.20"},
                                   {"date": "2026", "Records": 2, "amount": "4.80"}])
        grouped = json.loads(dataframe_preview(self.files, source.name, group="merchant",
                            stat="mean", export="json", **opts))
        self.assertEqual(grouped[0], {"merchant": "A", "Records": 3, "amount": "2"})
        self.assertEqual(source.read_bytes(), original)
        with self.assertRaises(BrowserError):
            dataframe_preview(self.files, source.name, group="merchant", period="month", **opts)

    def test_publication_year_grouping_and_inline_error(self):
        import json
        source = self.root / "publications.json"
        rows = [{"Published": "2024-01-02T08:30:00Z"},
                {"Published": {"#text": "2024-02-03"}},
                {"Published": 2025},
                {"Published": "2025-07"},
                {"Published": None}]
        source.write_text(json.dumps({"entry": rows}), encoding="utf-8")
        opts = dict(record_path=".entry", group="Published", period="year", stat="count")
        result = json.loads(dataframe_preview(self.files, source.name, export="json", **opts))
        self.assertEqual(result, [{"Published": "2024", "Records": 2},
                                  {"Published": "2025", "Records": 2},
                                  {"Published": None, "Records": 1}])
        rows.append({"Published": "not a date"})
        source.write_text(json.dumps({"entry": rows}), encoding="utf-8")
        result = dataframe_preview(self.files, source.name, show_calculation_errors=True, **opts)
        self.assertIn("Cannot group Published by year", result)
        self.assertIn("source row 6", result)
        self.assertIn("6 matching rows of 6", result)
        self.assertIn('value=".entry"', result)
        self.assertIn('value="Published" selected', result)
        self.assertIn("Correct the calculation settings before exporting", result)
        with self.assertRaises(BrowserError):
            dataframe_preview(self.files, source.name, export="json", **opts)

    def test_group_drill_down_preserves_exact_records_and_index(self):
        import json
        import re
        from html import unescape
        from urllib.parse import urlsplit, parse_qs
        source = self.root / "publications.json"
        records = [{"Published": "2024-01-01", "Title": "First"},
                   {"Published": {"#text": "2025-02-02"}, "Title": "2024 in title"},
                   {"Published": "2024-03-01", "Title": "Third"},
                   {"Published": None, "Title": "Unknown"}]
        source.write_text(json.dumps({"entry": records}), encoding="utf-8")
        opts = dict(record_path=".entry", group="Published", period="year", stat="count")
        result = dataframe_preview(self.files, source.name, **opts)
        href = re.search(r'<a href="([^"]+)">2024</a>', result).group(1)
        params = parse_qs(urlsplit(unescape(href)).query)
        drill = params["drill"][0]
        self.assertEqual(params["record_path"], [".entry"])
        result = dataframe_preview(self.files, source.name, drill=drill, **opts)
        self.assertIn("Selected group: Published = 2024", result)
        self.assertIn("2 matching rows of 4", result)
        self.assertIn("3 groups across 4 matching records", result)
        self.assertIn("2024 (selected)", result)
        self.assertNotIn("<td>2024 in title</td>", result)
        self.assertIn("Export selected group records", result)
        data = json.loads(dataframe_preview(self.files, source.name, drill=drill, export="json", **opts))
        self.assertEqual(data, [records[0], records[2]])
        result = dataframe_preview(self.files, source.name, drill=drill,
                                   contains="Third", column="Title", **opts)
        self.assertIn("1 matching rows of 4", result)
        result = dataframe_preview(self.files, source.name, drill=drill,
                                   contains="Unknown", column="Title", **opts)
        self.assertIn("0 matching rows of 4", result)
        self.assertIn("Selected group no longer matches", result)

    def test_group_drill_distinguishes_values_and_blanks(self):
        import json
        from zefm.server.pandas_table import _group_token
        source = self.root / "types.json"
        records = [{"code": 1}, {"code": "1"}, {"code": None}, {"code": " "}]
        source.write_text(json.dumps(records), encoding="utf-8")
        for key, expected in ((("int", 1), records[:1]),
                              (("str", "1"), records[1:2]),
                              (None, records[2:])):
            drill = _group_token("code", "value", key)
            data = json.loads(dataframe_preview(self.files, source.name, group="code",
                                               drill=drill, export="json"))
            self.assertEqual(data, expected)

    def test_individual_record_view_and_export(self):
        import json
        import re
        from html import unescape
        from urllib.parse import urlsplit, parse_qs
        source = self.root / "publications.json"
        records = [{"title": "First", "Published": "2024-01-01", "abstract": "Long text " * 2000,
                    "links": [{"url": "https://example.org/paper"}]},
                   {"title": "Second", "Published": "2025-01-01", "abstract": "Other"},
                   {"title": "Third", "Published": "2024-05-01", "abstract": "<script>alert(1)</script>"}]
        source.write_text(json.dumps({"entry": records}), encoding="utf-8")
        from zefm.server.pandas_table import _group_token
        opts = dict(record_path=".entry", group="Published", period="year",
                    drill=_group_token("Published", "year", "2024"),
                    hidden='["abstract"]')
        result = dataframe_preview(self.files, source.name, **opts)
        href = re.search(r'<a href="([^"]+)">1</a></th>', result).group(1)
        params = parse_qs(urlsplit(unescape(href)).query)
        self.assertEqual(params["detail"], ["1"])
        result = dataframe_preview(self.files, source.name, detail=1, **opts)
        self.assertIn("Record 1 of 2 matching records", result)
        self.assertIn("Long text " * 2000, result)
        self.assertIn('href="https://example.org/paper"', result)
        self.assertIn("Next record", result)
        self.assertNotIn("Previous record", result)
        href = re.search(r'<a href="([^"]+)">Next record</a>', result).group(1)
        self.assertEqual(parse_qs(urlsplit(unescape(href)).query)["detail"], ["3"])
        result = dataframe_preview(self.files, source.name, detail=3, **opts)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", result)
        self.assertNotIn("<script>", result)
        self.assertIn("Previous record", result)
        self.assertNotIn("Next record", result)
        record = json.loads(dataframe_preview(self.files, source.name, detail=1, export="json", **opts))
        self.assertEqual(record, records[0])
        with self.assertRaises(BrowserError):
            dataframe_preview(self.files, source.name, detail=2, **opts)

    def test_controls_grouped_in_table_rows(self):
        import re
        result = dataframe_preview(self.files, self.source.name, sort="Value",
                                   sort_type="number", descending=True,
                                   total1="Value", group="Name", stat="mean")
        controls = result.split('class="dataframe-controls"', 1)[1].split("</table>", 1)[0]
        rows = re.findall(r"<tr>.*?</tr>", controls, re.S)
        self.assertEqual(len(rows), 6)
        for row, names in zip(rows, [
            ("filter", "column"),
            ("sort", "sort_type", "desc"),
            ("stat", "total1", "total2", "total3"),
            ("row_calc", "row_operation", "row_missing"),
            ("group", "period"),
            ("page_size",),
        ]):
            for name in names:
                self.assertIn('name="' + name + '"', row)
        self.assertIn('type="submit">Apply</button>', rows[-1])
        self.assertIn("Grouping help", result)
        navigation = result.split('class="dataframe-navigation"', 1)[1].split("</table>", 1)[0]
        rows = re.findall(r"<tr>.*?</tr>", navigation, re.S)
        self.assertEqual(len(rows), 2)
        self.assertIn("Page 1 of 1", rows[0])
        self.assertIn('name="row"', rows[1])
        self.assertIn('name="page"', rows[1])

    def test_checkbox_column_selection(self):
        import json
        source = self.root / "weather.json"
        records = [{"temperature": 48, "windSpeed": "18 mph", "name": "A"},
                   {"temperature": 46, "windSpeed": "21 mph", "name": "B"}]
        source.write_text(json.dumps({"properties": {"periods": records}}), encoding="utf-8")
        opts = dict(record_path=".properties.periods", group="name",
                    sort="temperature", sort_type="number", total1="temperature")
        result = dataframe_preview(self.files, source.name, visible_columns=["windSpeed", "name"], **opts)
        self.assertIn("Columns (2 of 3 visible)", result)
        self.assertIn('name="visible" value="windSpeed" checked', result)
        self.assertIn('name="visible" value="temperature">', result)
        self.assertIn('name="total1" value=""', result)
        self.assertIn('value=".properties.periods"', result)
        self.assertIn("Apply columns", result)
        self.assertIn("Show all columns", result)
        self.assertIn("2 groups across 2 matching records", result)
        result = dataframe_preview(self.files, source.name, visible_columns=[],
                                   hidden='["temperature"]', record_path=".properties.periods")
        self.assertIn("Previous selection retained", result)
        self.assertIn("Columns (2 of 3 visible)", result)
        with self.assertRaises(BrowserError):
            dataframe_preview(self.files, source.name, visible_columns=["missing"],
                              record_path=".properties.periods")

    def test_row_hiding_preserves_source_and_calculations(self):
        import json
        import re
        source = self.root / "rows.json"
        records = [{"name": "A", "amount": 10}, {"name": "B", "amount": 20},
                   {"name": "A", "amount": 30}]
        source.write_text(json.dumps({"entry": records}), encoding="utf-8")
        original = source.read_bytes()
        opts = dict(record_path=".entry", sort="amount", sort_type="number", descending=True)
        result = dataframe_preview(self.files, source.name, **opts)
        revision = re.search(r'name="row_revision" value="([0-9a-f]{64})"', result).group(1)
        result = dataframe_preview(self.files, source.name, picked_rows=["2"], row_revision=revision,
                                   total1="amount", group="name", **opts)
        self.assertIn("2 matching rows of 3", result)
        self.assertIn("1 manually hidden", result)
        self.assertIn("<strong>40</strong>", result)
        self.assertIn("1 groups across 2 matching records", result)
        self.assertIn("Restore all hidden rows", result)
        self.assertNotIn('name="picked" value="2"', result)
        data = json.loads(dataframe_preview(self.files, source.name, hidden_rows="2",
                                          row_revision=revision, export="json", **opts))
        self.assertEqual(data, [records[2], records[0]])
        result = dataframe_preview(self.files, source.name, hidden_rows="2",
                                   picked_rows=["3"], row_revision=revision, **opts)
        self.assertIn("1 matching rows of 3", result)
        self.assertIn("2 manually hidden", result)
        self.assertEqual(source.read_bytes(), original)
        source.write_text(json.dumps({"entry": records + [{"name": "C", "amount": 40}]}),
                          encoding="utf-8")
        result = dataframe_preview(self.files, source.name, hidden_rows="2", row_revision=revision, **opts)
        self.assertIn("Previous row selection cleared", result)
        self.assertIn("4 matching rows of 4", result)
        with self.assertRaises(BrowserError):
            dataframe_preview(self.files, source.name, hidden_rows="2",
                              row_revision=revision, export="json", **opts)

    def test_spreadsheet_style_row_and_column_selection(self):
        import json
        import re
        source = self.root / "matrix.json"
        records = [{c: f"{c}{n}" for c in "ABCDEFG"} for n in range(1, 51)]
        source.write_text(json.dumps(records), encoding="utf-8")
        result = dataframe_preview(self.files, source.name)
        revision = re.search(r'name="row_revision" value="([0-9a-f]{64})"', result).group(1)
        result = dataframe_preview(self.files, source.name, row_revision=revision,
                                   selection_columns="A,D,G", selection_rows="13,21,45")
        self.assertIn("3 matching rows of 50", result)
        self.assertIn("Columns (3 of 7 visible)", result)
        self.assertIn("<td>A13</td>", result)
        self.assertIn("<td>G45</td>", result)
        self.assertNotIn("<td>B13</td>", result)
        self.assertNotIn("<td>A14</td>", result)
        data = json.loads(dataframe_preview(self.files, source.name, row_revision=revision,
                                           keep_rows="13,21,45", hidden='["B","C","E","F"]',
                                           export="json"))
        self.assertEqual(data, [{c: records[n-1][c] for c in "ADG"} for n in (13, 21, 45)])
        result = dataframe_preview(self.files, source.name, row_revision=revision,
                                   selection_rows="14,16,18", selection_mode="hide",
                                   keep_rows="13,21,45")
        self.assertIn("47 matching rows of 50", result)
        self.assertIn("3 manually hidden", result)
        result = dataframe_preview(self.files, source.name, row_revision=revision,
                                   selection_columns="a-c,g", selection_rows="13-21,45")
        self.assertIn("10 matching rows of 50", result)
        self.assertIn("Columns (4 of 7 visible)", result)
        result = dataframe_preview(self.files, source.name, row_revision=revision,
                                   selection_rows="99", keep_rows="13,21,45")
        self.assertIn("Unknown selection: 99", result)
        self.assertIn("3 matching rows of 50", result)

    def test_horizontal_calculations_and_missing_values(self):
        import json
        source = self.root / "grades.json"
        records = [{"Name": "A", "Exam 1": 80, "Exam 2": 90, "Final": 100},
                   {"Name": "B", "Exam 1": 88, "Exam 2": 92, "Final": None},
                   {"Name": "C", "Exam 1": None, "Exam 2": None, "Final": None}]
        source.write_text(json.dumps(records), encoding="utf-8")
        original = source.read_bytes()
        result = dataframe_preview(self.files, source.name, row_calc="B-D")
        self.assertIn("<th>Row total</th>", result)
        self.assertIn("<th>Row mean</th>", result)
        result = json.loads(dataframe_preview(self.files, source.name,
                                             row_calc="B-D", export="json"))
        self.assertEqual([(r["Row total"], r["Row mean"]) for r in result],
                         [("270", "90"), ("180", "90"), (None, None)])
        result = json.loads(dataframe_preview(self.files, source.name, row_calc="B-D",
                                             row_missing="complete", row_operation="mean",
                                             export="json"))
        self.assertEqual([r["Row mean"] for r in result], ["90", None, None])
        self.assertNotIn("Row total", result[0])
        result = json.loads(dataframe_preview(self.files, source.name, row_calc="B,D",
                                             hidden='["Exam 1","Exam 2","Final"]',
                                             contains="A", column="Name", export="json"))
        self.assertEqual(result, [{"Name": "A", "Row total": "180", "Row mean": "90"}])
        self.assertEqual(source.read_bytes(), original)
        result = dataframe_preview(self.files, source.name, row_calc="A-B",
                                   show_calculation_errors=True)
        self.assertIn("nonnumeric value in Name at source row 1", result)
        self.assertIn("Correct the calculation settings before exporting", result)
        with self.assertRaises(BrowserError):
            dataframe_preview(self.files, source.name, row_calc="A-B", export="json")

    def test_print_selected_contact_records(self):
        import json
        import re
        source = self.root / "contacts.json"
        records = [{"Name": f"Contact {n:03}", "Address": f"{n} Main Street",
                    "Private": f"PRIVATE-{n}", "Category": "family" if n % 2 else "business"}
                   for n in range(1, 61)]
        records[44]["Name"] = "<Recipient & friend>"
        records[44]["Address"] = "45 Main Street\nJonesville, IN"
        source.write_text(json.dumps(records), encoding="utf-8")
        original = source.read_bytes()
        result = dataframe_preview(self.files, source.name)
        self.assertIn("Print preview", result)
        revision = re.search(r'name="row_revision" value="([0-9a-f]{64})"', result).group(1)
        opts = dict(row_revision=revision, keep_rows="13,21,45",
                    hidden='["Private","Category"]', sort="Name", page_size=25)
        result = dataframe_preview(self.files, source.name, print_layout="list",
                                   print_title="Gift list & friends", **opts)
        self.assertTrue(result.startswith("<!doctype html>"))
        self.assertIn("<h1>Gift list &amp; friends</h1>", result)
        self.assertEqual(result.count("<article>"), 3)
        self.assertIn("&lt;Recipient &amp; friend&gt;", result)
        self.assertIn("45 Main Street\nJonesville, IN", result)
        self.assertNotIn("PRIVATE-", result)
        self.assertNotIn("14 Main Street", result)
        self.assertIn("@media print", result)
        self.assertIn("Back to DataFrame", result)
        result = dataframe_preview(self.files, source.name, print_layout="table",
                                   hidden='["Private","Category"]', page_size=25, page=2)
        self.assertIn("<p>60 records</p>", result)
        self.assertIn("<thead><tr><th>Name</th><th>Address</th>", result)
        self.assertEqual(result.count("<tr>"), 61)
        self.assertNotIn("PRIVATE-", result)
        result = dataframe_preview(self.files, source.name, print_layout="list",
                                   group="Category", contains="family", column="Category",
                                   hidden='["Private","Category"]')
        self.assertEqual(result.count("<article>"), 30)
        self.assertNotIn("<div>2 Main Street</div>", result)
        self.assertEqual(source.read_bytes(), original)
        source.write_text(json.dumps(records[:50]), encoding="utf-8")
        with self.assertRaises(BrowserError):
            dataframe_preview(self.files, source.name, print_layout="list", **opts)

    def test_avery_address_labels_and_partial_sheets(self):
        import json
        source = self.root / "mailing.json"
        records = [{"Name": f"Contact {n:02}", "Address": f"{n} Main Street\nJonesville, IN",
                    "Notes": "Private note"} for n in range(1, 32)]
        source.write_text(json.dumps(records), encoding="utf-8")
        original = source.read_bytes()
        result = dataframe_preview(self.files, source.name, print_layout="avery5160",
                                   label_start=7, hidden='["Notes"]')
        self.assertEqual(result.count('<section class="label-sheet">'), 2)
        self.assertEqual(result.count('class="address-label"'), 37)
        self.assertIn('left:0.1875in;top:2.5in">Contact 01', result)
        self.assertIn('left:2.9375in;top:2.5in">Contact 02', result)
        self.assertIn('left:0.1875in;top:0.5in">Contact 25', result)
        self.assertNotIn("Private note", result)
        self.assertIn("size:letter portrait;margin:0", result)
        self.assertIn("width:2.625in;height:1in", result)
        self.assertEqual(source.read_bytes(), original)
        with self.assertRaises(BrowserError):
            dataframe_preview(self.files, source.name, print_layout="avery5160", label_start=31)
        source.write_text(json.dumps([{"Name": "X", "Address": "line\n" * 6}]), encoding="utf-8")
        with self.assertRaises(BrowserError):
            dataframe_preview(self.files, source.name, print_layout="avery5160")

    def test_avery_alignment_offsets(self):
        import json
        source = self.root / "alignment.json"
        source.write_text(json.dumps([{"Name": "Example", "Address": "One Main Street"}]),
                          encoding="utf-8")
        result = dataframe_preview(self.files, source.name, print_layout="avery5160",
                                   label_x=-2, label_y=3)
        self.assertIn("transform:translate(-2mm,3mm)", result)
        self.assertIn('name="label_x" min="-5" max="5" step="1" value="-2"', result)
        self.assertIn("Adjust alignment", result)
        with self.assertRaises(BrowserError):
            dataframe_preview(self.files, source.name, print_layout="avery5160", label_x=6)
