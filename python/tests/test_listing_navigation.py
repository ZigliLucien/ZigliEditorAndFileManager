"""v52: preserve originating GoFM listing position across file actions."""
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import unittest

from zefm.server.http import BrowserServer
from zefm.server.navigation import safe_listing_return
from zefm.server.file_manager import BrowserError, LocalFiles


class NavigationValidationTests(unittest.TestCase):
    def setUp(self):
        self.t = TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.files = LocalFiles(self.t.name)
        (Path(self.t.name) / "Sub").mkdir()

    def test_implicit_date_sort_is_preserved(self):
        # listing.js intentionally omits sort=timekey from ordinary links.
        # File operations must not reinterpret its absence as 'filename'.
        incoming = "/listing?path=Sub&page=2"
        outgoing = safe_listing_return(self.files, incoming)
        self.assertIn("sort=timekey", outgoing)
        self.assertNotIn("sort=filename", outgoing)
        self.assertEqual(
            safe_listing_return(self.files, "/listing?path=Sub&sort=filename"),
            "/listing?path=Sub&page=1&sort=filename&filter=")
        self.assertEqual(
            safe_listing_return(self.files, None, "Sub"),
            "/listing?path=Sub")

    def test_roundtrip_and_guard(self):
        url = "/listing?" + urlencode({"path":"Sub", "page":"3",
                 "sort":"timekey", "filter":"cœur ייִדיש"})
        self.assertEqual(safe_listing_return(self.files, url),
                         "/listing?" + urlencode({"path":"Sub", "page":"3",
                         "sort":"timekey", "filter":"cœur ייִדיש"}))
        for bad in ("https://example.org/", "//example.org/listing", 
                    "/notes?path=.", "/listing?path=..",
                    "/listing?path=.&page=0", "/listing?path=.&sort=evil",
                    "/listing?path=.&page=1&page=2", 
                    "/listing?path=.&page=1&evil=x"):
            with self.subTest(bad=bad), self.assertRaises(BrowserError):
                safe_listing_return(self.files, bad)


class NavigationBrowserTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "Sub").mkdir()
        self.path = self.root / "Sub" / "bonjour.txt"
        self.path.write_text("hello")
        self.browser = BrowserServer(str(self.root), open_in_editor=lambda _:None)
        self.browser.start()
        self.addCleanup(self.browser.close)
        self.back = "/listing?" + urlencode({
            "path":"Sub","page":"3","sort":"timekey","filter":"bonjour"})

    def get(self, route, fields=None):
        body = urlencode(fields).encode() if fields is not None else None
        request = Request(self.browser.url.rstrip("/") + route, data=body,
                          headers={"Content-Type":"application/x-www-form-urlencoded"} if body else {})
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, response.read().decode("utf-8")
        except HTTPError as error:
            return error.code, error.read().decode("utf-8")

    def test_action_forms_return_to_exact_listing(self):
        for route in ("view", "edit", "copy", "rename", "notes", "note-edit"):
            with self.subTest(route=route):
                status, html = self.get("/" + route + "?" + urlencode({
                    "path":"Sub/bonjour.txt","back":self.back}))
                self.assertEqual(status, 200, html)
                self.assertIn(self.back.replace("&", "&amp;"), html)

    def test_rename_and_copy_confirmation_return(self):
        for route, name in (("copy", "duplicate.txt"),("rename", "newname.txt")):
            with self.subTest(route=route):
                status, html = self.get("/" + route, {
                    "csrf":self.browser.token,"path":"Sub/bonjour.txt",
                    "name":name, "back":self.back})
                self.assertEqual(status, 200 if route == "rename" else 201)
                self.assertIn(self.back.replace("&", "&amp;"), html)
                if route == "rename":
                    self.path = self.root / "Sub" / "newname.txt"

    def test_malicious_return_parameter_rejected(self):
        for bad in ("https://attacker.invalid/", "/listing?path=..",
                    "/listing?path=Sub&sort=bad"):
            with self.subTest(back=bad):
                status, _ = self.get("/view?" + urlencode({
                    "path":"Sub/bonjour.txt","back":bad}))
                self.assertIn(status, (400, 403))
        self.assertEqual(self.get("/edit?" + urlencode({
            "path":"Sub/bonjour.txt","back":self.back}))[0], 200)


    def test_new_browser_tab_controls(self):
        status, html = self.get(self.back)
        self.assertEqual(status, 200)
        self.assertIn('id="new-listing-tab"', html)
        self.assertIn('target="_blank" rel="noopener"', html)
        status, js = self.get("/listing.js")
        self.assertEqual(status, 200)
        for label in ("View in new tab", "Quick Edit in new tab", "view-tab", "quick-tab"):
            self.assertIn(label, js)
        self.assertIn('"_blank", "noopener"', js)
        status, html = self.get("/edit?" + urlencode({
            "path":"Sub/bonjour.txt", "back":self.back}))
        self.assertEqual(status, 200)
        self.assertIn("Open another file in a new tab", html)
        self.assertIn(self.back.replace("&", "&amp;"), html)

    def test_yiddish_extension_defaults_to_rtl(self):
        original = "אַ גוטן טאָג — ZEFM 123"
        for filename in ("diary.yid", "diary.YID"):
            (self.root / "Sub" / filename).write_text(original, encoding="utf-8")
            status, html = self.get("/edit?" + urlencode({"path": "Sub/" + filename}))
            self.assertEqual(status, 200, html)
            self.assertIn('dir="rtl"', html)
            self.assertIn('id="zefm-yiddish-keymap" checked', html)
            self.assertIn('/rtl-keymap.js', html)
            self.assertIn(original, html)
            status, html = self.get("/edit?" + urlencode({
                "path": "Sub/" + filename, "dir": "ltr"}))
            self.assertEqual(status, 200)
            self.assertNotIn('id="zefm-yiddish-keymap"', html)
        status, html = self.get("/edit?path=Sub/bonjour.txt")
        self.assertEqual(status, 200)
        self.assertNotIn('id="zefm-yiddish-keymap"', html)

    def test_yiddish_dictionary_and_rtl_lookup(self):
        import json
        from unittest.mock import patch
        from zefm.storage.lexicons import import_lexicons
        lexicon = self.root / "lexicon"
        source = self.root / "export.jsonl"
        rows = [
            {"lang": "yi", "word": "בוך", "roman": "bukh", "data": "book",
             "grammar": "/N", "annotations": ["n"], "source_line": 7,
             "source": "<example>"},
            {"lang": "yi", "word": "מאַמע", "roman": "mame", "data": "mother"},
            {"lang": "yi", "word": "װײן", "roman": "veyn", "data": "wine"},
        ]
        source.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                          encoding="utf-8")
        self.assertEqual(import_lexicons(source, lexicon), {"yi": 3})
        (self.root / "Sub" / "diary.yid").write_text("בוך", encoding="utf-8")
        with patch("zefm.server.yiddish_dictionary.default_lexicon_dir", return_value=lexicon):
            for query, word in (("בוך", "בוך"), ("bukh", "בוך"), ("book", "בוך"),
                                ("מאמע", "מאַמע"), ("וויין", "װײן")):
                status, html = self.get("/dictionary?" + urlencode({"q": query}))
                self.assertEqual(status, 200, html)
                self.assertIn(f'>{word}</td>', html)
            status, html = self.get("/dictionary?q=book")
            self.assertIn("&lt;example&gt;", html)
            self.assertNotIn("<example>", html)
            status, payload = self.get("/dictionary-lookup?" + urlencode({"q": "בוך"}))
            self.assertEqual(status, 200, payload)
            result = json.loads(payload)
            self.assertTrue(result["installed"])
            self.assertEqual(result["matches"][0]["data"], "book")
            self.assertEqual(self.get("/dictionary-lookup?" + urlencode({"q": "x" * 201}))[0], 400)
            self.assertEqual(self.get("/dictionary-lookup?q=book&path=../secret")[0], 400)
            status, payload = self.get("/dictionary-lookup?" + urlencode({"q": "bukh"}))
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(payload)["matches"][0]["word"], "בוך")
            self.assertEqual(self.get("/dictionary?field=invalid")[0], 400)
            self.assertEqual(self.get("/dictionary?path=../secret")[0], 400)
        status, html = self.get("/edit?path=Sub/diary.yid")
        self.assertEqual(status, 200)
        self.assertIn('id="zefm-dictionary-lookup"', html)
        self.assertIn("Shift+Space", html)
        status, js = self.get("/rtl-keymap.js")
        self.assertEqual(status, 200)
        self.assertIn('event.code === "Space" && event.shiftKey', js)
        self.assertIn("popup.showModal()", js)
        self.assertIn('href="/dictionary"', html)
        self.assertEqual((self.root / "Sub" / "diary.yid").read_text(encoding="utf-8"), "בוך")

    def test_independent_edit_sessions(self):
        import hashlib
        other = self.root / "Sub" / "other.txt"
        other.write_text("second", encoding="utf-8")
        for filename, original, replacement in (
                ("bonjour.txt", "hello", "first edited"),
                ("other.txt", "second", "second edited")):
            relative = "Sub/" + filename
            status, html = self.get("/edit?" + urlencode({"path":relative, "back":self.back}))
            self.assertEqual(status, 200)
            digest = hashlib.sha256(original.encode()).hexdigest()
            self.assertIn(digest, html)
            fields = {"csrf":self.browser.token, "path":relative,
                      "digest":digest, "content":replacement, "back":self.back}
            self.assertEqual(self.get("/edit", fields)[0], 200)
            # A second tab with the original revision must not overwrite the save.
            self.assertEqual(self.get("/edit", fields)[0], 409)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "first edited")
        self.assertEqual(other.read_text(encoding="utf-8"), "second edited")


if __name__ == "__main__":
    unittest.main()
