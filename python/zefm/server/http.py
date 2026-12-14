"""Local ZEFM browser/file manager; optional authenticated HTTPS LAN mode.

Run: python3 -m zefm.server.http --root ~/Documents
The HTTP form is a local quick editor, not a network/FTP service.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import date
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import secrets
import threading
from pathlib import Path
from socket import gethostname
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from .file_manager import BrowserError, LocalFiles, MAX_EDIT_BYTES, MAX_COPY_BYTES
from .routes import permitted
from ..storage.word_notes import WordNotes
from ..storage.calendar_diary import CalendarDiary, valid_date, CalendarConflictError, CalendarEntryNotFound
from .calendar_pages import month_page, day_page, entry_edit_page, entry_delete_page
from .diary_preview import preview_page
from .diary_search import search_page as diary_search_page
from .diary_agenda import agenda_page
from .week_calendar import week_page
from .ical_export import export_ical
from .calendar_pages import display_entry
from .ical_import import parse_ics, import_page as ical_import_page, import_preview_page
from .rtl_keymap import RTL_KEYMAP_JS, yiddish_keymap_json
from .yiddish_dictionary import dictionary_page, lookup_results
from .listing_view import listing_data, listing_shell
from .listing_paging import paged_listing
from .pdf_delivery import select_pdf, byte_range
from .rename_ops import RenameManager
from .trash_ops import TrashManager
from .navigation import safe_listing_return, preview_navigation
from .html_preview import site_url, site_resource, site_relative_path, HTML_PREVIEW_CSP, STATIC_SITE_EXTENSIONS
from .file_types import handler_for
from .book_preview import epub_page, djvu_page
from .archive_preview import archive_listing
from .archive_extract import member_details, extract_entry, view_text_member
from .postscript_preview import postscript_pdf
from .image_preview import image_preview
from .text_preview import preview_text
from .delimited_preview import csv_preview
from .pandas_table import dataframe_preview, DATAFRAME_EXTENSIONS, JSON_EXTENSIONS, json_record_path_form
from .json_database import create_database, new_database_page, database_page, save_database_row, add_database_field, import_database, delete_preview, delete_database_rows
from .content_search import search_text
from .structured_preview import transformed_document
from .document_build import markdown_html, checked_source, build_pdf
from .mathjax_filter import MATHJAX_PREVIEW_CSP


_STYLE = """<style>body{max-width:1000px;margin:2rem auto;padding:0 1rem;font:16px system-ui,sans-serif}
a{color:#155d91}table{border-collapse:collapse;width:100%}td{padding:.3rem .7rem;border-bottom:1px solid #ddd}
textarea{width:100%;box-sizing:border-box;font:14px/1.4 monospace;min-height:65vh}pre{white-space:pre-wrap;overflow-wrap:anywhere}
.actions a{margin-right:1rem}button{padding:.4rem 1rem}small{color:#555}</style>"""


def _diary_row(value):
    """Reject ambiguous or oversized row identifiers at the HTTP boundary."""
    if (not isinstance(value, str) or not value.isascii()
            or not value.isdecimal() or len(value) > 5
            or int(value) >= 10000):
        raise BrowserError("Invalid diary row number")
    return int(value)


def link(path: str, relative: str = ".") -> str:
    return path + "?" + urlencode({"path": relative})


def page(title: str, body: str) -> bytes:
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>"
            + escape(title) + " — ZEFM</title>" + _STYLE
            + '<link rel="stylesheet" href="/math.css"></head><body class="zefm-local-page">'
            + body + "<hr><small>ZEFM browser · UTF-8</small></body></html>").encode("utf-8")


def note_version(record) -> str:
    """Form revision token for one word-attached note, including absence."""
    payload=json.dumps(record,ensure_ascii=False,sort_keys=True).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def make_handler(files: LocalFiles, token: str, bound_port, notes_path=None, open_in_editor=None, file_in_use=None, file_saved=None, calendar_path=None, lan_host=None, password_auth=None):
    note_lock=threading.RLock()
    database_lock = threading.RLock()
    diary = CalendarDiary(calendar_path)
    rename_manager = RenameManager(files, notes_path, file_in_use)
    trash_manager = TrashManager(files, rename_manager)
    class BrowserHandler(BaseHTTPRequestHandler):
        server_version = "ZEFM-local/1"

        def log_message(self, format, *args):
            pass  # No accidental logging of private filenames into stdout.

        def _send(self, status: int, data: bytes, content_type: str = "text/html; charset=utf-8",
                  extra: dict[str, str] | None = None, allow_local_script: bool = False):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            csp = "default-src 'none'; style-src 'self' 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
            if allow_local_script:
                csp += "; script-src 'self'; connect-src 'self'"
            if extra and "Content-Security-Policy" in extra:
                csp = extra["Content-Security-Policy"]
            self.send_header("Content-Security-Policy", csp)
            for key, value in (extra or {}).items():
                if key.lower() != "content-security-policy":
                    self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def _serve_pdf(self, relative):
            """Stream a native-browser PDF response, including single byte ranges."""
            p = select_pdf(files, relative)
            with p.open("rb") as stream:
                if stream.read(5) != b"%PDF-":
                    raise BrowserError("File does not have a PDF signature", 415)
                stream.seek(0, 2)
                size = stream.tell()
                from .pdf_delivery import MAX_PDF_BYTES
                if size > MAX_PDF_BYTES:
                    raise BrowserError("PDF exceeds browser preview limit", 413)
                header = self.headers.get("Range")
                try:
                    start, end, partial = byte_range(header, size)
                except BrowserError as exc:
                    self.send_response(exc.status)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    return
                amount = end - start + 1 if size else 0
                self.send_response(206 if partial else 200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Disposition", "inline")
                self.send_header("Content-Length", str(amount))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                if partial:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                stream.seek(start)
                remaining = amount
                while remaining:
                    chunk = stream.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)

        def _host_ok(self):
            host = self.headers.get("Host", "")
            if lan_host is not None:
                return host == f"{lan_host}:{bound_port()}"
            return host in {f"127.0.0.1:{bound_port()}", f"localhost:{bound_port()}"}

        def _authorized(self):
            if password_auth is None:
                return True
            if password_auth.accepts(self.headers.get("Authorization", "")):
                return True
            self._send(401, b"ZEFM authentication required", "text/plain; charset=utf-8",
                       extra={"WWW-Authenticate": 'Basic realm="ZEFM LAN", charset="UTF-8"',
                              "Connection": "close"})
            self.close_connection = True
            return False

        def _params(self, body: str, allow_columns=False) -> dict[str, str]:
            try:
                args = parse_qs(body, encoding="utf-8", errors="strict", max_num_fields=280 if allow_columns else 24,
                                strict_parsing=bool(body), keep_blank_values=True)
            except (UnicodeError, ValueError) as exc:
                raise BrowserError("Invalid request parameters") from exc
            # Only the DataFrame column checkbox form permits repeated fields.
            visible = None
            if (allow_columns and args.get("format") == ["pandas"]
                    and args.get("choose_columns") == ["1"]):
                visible = args.pop("visible", [])
                if len(visible) > 100 or len(set(visible)) != len(visible):
                    raise BrowserError("Invalid visible column selection")
            picked = None
            if (allow_columns and args.get("format") == ["pandas"]
                    and args.get("choose_rows") == ["1"]):
                if visible is not None:
                    raise BrowserError("Choose either rows or columns")
                picked = args.pop("picked", [])
                if len(picked) > 250 or len(set(picked)) != len(picked):
                    raise BrowserError("Invalid row selection")
            if any(len(values) != 1 for values in args.values()):
                raise BrowserError("Duplicate parameters")
            result = {key: values[0] for key, values in args.items()}
            if visible is not None:
                result["visible"] = json.dumps(visible, ensure_ascii=False)
            if picked is not None:
                result["picked"] = json.dumps(picked)
            return result

        def _render_listing(self, relative):
            directory, entries = files.list_directory(relative)
            crumb = files.relative(directory)
            header = (f"<h1>Files: {escape(str(directory))}</h1>"
                      f'<p><a href="{escape(link("/listing", files.relative(directory)), quote=True)}">'
                      'Original ZEFM-style listing</a></p>')
            header += (f'<p><a href="{escape(link("/new-file", crumb), quote=True)}">'
                       'New file</a></p>')
            header += '<p><a href="/trash">Recoverable Trash</a></p>'
            if directory != files.root:
                parent = files.relative(directory.parent)
                header += f'<p><a href="{escape(link("/browse", parent), quote=True)}">↑ Parent</a></p>'
            folder_form = (
                '<form action="/mkdir" method="post" accept-charset="utf-8">'
                f'<input type="hidden" name="csrf" value="{escape(token, quote=True)}">'
                f'<input type="hidden" name="path" value="{escape(crumb, quote=True)}">'
                '<label>New folder: <input name="name" required maxlength="255"'
                ' aria-label="New folder name"></label> '
                '<button type="submit">Create folder</button></form>'
            )
            rows = []
            for entry in entries:
                if entry.name == ".zefm-trash":
                    continue
                rel = files.relative(entry)
                is_dir = entry.is_dir()
                action = "browse" if is_dir else ("pdf" if entry.suffix.casefold() == ".pdf" else "view")
                label = entry.name + ("/" if is_dir else "")
                url = escape(link("/" + action, rel), quote=True)
                links = f'<a href="{url}">{escape(label)}</a>'
                if not is_dir:
                    if entry.suffix.casefold() == ".pdf":
                        links += f' &nbsp; <a href="{escape(link("/pdf", rel), quote=True)}">Open PDF</a>'
                    else:
                        if entry.suffix.casefold() == ".ics":
                            links += (' &nbsp; <a href="'
                                      + escape(link("/calendar-import", rel), quote=True)
                                      + '">Preview Invitation</a>')
                        links += (f' &nbsp; <a href="{escape(link("/edit", rel), quote=True)}">Quick edit</a>'
                              f' &nbsp; <a href="{escape(link("/edit", rel) + "&dir=rtl", quote=True)}">RTL edit</a>'
                              f' &nbsp; <a href="{escape(link("/raw", rel), quote=True)}">Download</a>'
                              f' &nbsp; <a href="{escape(link("/copy", rel), quote=True)}">Copy...</a>'
                              f' &nbsp; <a href="{escape(link("/rename", rel), quote=True)}">Rename...</a>'
                              f' &nbsp; <a href="{escape(link("/notes", rel), quote=True)}">Notes</a>')
                    if entry.suffix.casefold() == ".pdf":
                        links += (f' &nbsp; <a href="{escape(link("/raw", rel), quote=True)}">Download</a>'
                                  f' &nbsp; <a href="{escape(link("/notes", rel), quote=True)}">Notes</a>')
                if not is_dir:
                    links += f' &nbsp; <a href="{escape(link("/move", rel), quote=True)}">Move...</a>'
                    links += f' &nbsp; <a href="{escape(link("/delete", rel), quote=True)}">Trash...</a>'
                if not is_dir and open_in_editor is not None:
                    links += (' &nbsp; <form action="/open-editor" method="post" style="display:inline">'
                              f'<input type="hidden" name="csrf" value="{escape(token,quote=True)}">'
                              f'<input type="hidden" name="path" value="{escape(rel,quote=True)}">'
                              '<button type="submit">Open in ZEFM</button></form>')
                rows.append(f"<tr><td>{links}</td></tr>")
            return page("File manager", header + folder_form + "<table>" + "".join(rows) + "</table>"
                        + f"<p><small>{len(entries)} entries. Local files only; browser editing limited to 1 MiB UTF-8 files.</small></p>")

        def do_GET(self):
            try:
                if not self._host_ok():
                    raise BrowserError("Invalid Host header", 403)
                if not self._authorized():
                    return
                parsed = urlsplit(self.path)
                if not permitted("GET", parsed.path):
                    raise BrowserError("Unknown route", 404)
                args = self._params(parsed.query, allow_columns=(parsed.path == "/view"))
                rel = args.get("path", ".")
                back_state = args.get("back")
                if back_state:
                    safe_listing_return(files, back_state)
                if parsed.path.startswith("/site/"):
                    if args:
                        raise BrowserError("Unexpected site resource parameters")
                    site_relative = site_relative_path(parsed.path)
                    site_file = files.resolve(site_relative)
                    if (files.root / site_relative).is_symlink():
                        raise BrowserError("Linked symbolic links are not browsable", 403)
                    if site_file.is_dir():
                        # HTML hyperlinks can point to a directory, not just
                        # a file. The normal listing route owns directories.
                        self._send(302, b"", extra={
                            "Location": link("/listing", site_relative)})
                        return
                    if not site_file.is_file():
                        raise BrowserError("Linked file or directory not found", 404)
                    extension = site_file.suffix.casefold()
                    if extension == ".pdf":
                        # Linked PDFs retain native browser range requests.
                        self._serve_pdf(site_relative)
                        return
                    if extension not in STATIC_SITE_EXTENSIONS:
                        # Every other file link uses the same dispatch as the
                        # main ZEFM listing: text, archives, books, conversion,
                        # or download. Never serve executable browser scripts.
                        self._send(302, b"", extra={
                            "Location": link("/view", site_relative)})
                        return
                    data, media_type, html_document = site_resource(files, parsed.path)
                    if html_document and extension != ".xhtml":
                        directory_url = link("/listing", files.relative(site_file.parent))
                        data = preview_navigation(data.decode("utf-8"), directory_url).encode("utf-8")
                    self._send(200, data, media_type,
                               {"Content-Security-Policy": HTML_PREVIEW_CSP}
                               if html_document else None)
                elif parsed.path in ("/", "/browse"):
                    self._send(200, self._render_listing(rel))
                elif parsed.path == "/calendar-import.js":
                    if args:
                        raise BrowserError("Unexpected chooser script parameters")
                    script = Path(__file__).with_name("calendar_import.js").read_bytes()
                    self._send(200, script, "text/javascript; charset=utf-8")
                elif parsed.path == "/calendar-import":
                    if set(args) - {"path"}:
                        raise BrowserError("Unexpected iCalendar import parameters")
                    source = ""
                    if "path" in args:
                        candidate = files.resolve(args["path"])
                        if (candidate.suffix.lower() != ".ics" or not candidate.is_file()
                                or (files.root / args["path"]).is_symlink()):
                            raise BrowserError("Not a readable local .ics file", 404)
                        if candidate.stat().st_size > 128 * 1024:
                            raise BrowserError("iCalendar invitation exceeds 128 KiB", 413)
                        try:
                            source = candidate.read_text(encoding="utf-8-sig")
                        except UnicodeError as exc:
                            raise BrowserError("iCalendar file must be UTF-8", 415) from exc
                    self._send(200, page("Import Calendar",
                        ical_import_page(token, source=source)),
                        allow_local_script=True)
                elif parsed.path == "/calendar-export":
                    if set(args) - {"kind"}:
                        raise BrowserError("Unexpected calendar export parameters")
                    export_kind = args.get("kind", "appointment")
                    if export_kind not in {"appointment", "diary", "all"}:
                        raise BrowserError("Invalid calendar export type")
                    try:
                        data = export_ical(diary, export_kind)
                    except ValueError as exc:
                        raise BrowserError(str(exc)) from exc
                    self._send(200, data, "text/calendar; charset=utf-8",
                               {"Content-Disposition":
                                'attachment; filename="zefm-calendar.ics"'})
                elif parsed.path == "/calendar-export-one":
                    if set(args) != {"date", "row"}:
                        raise BrowserError("Expected appointment date and row")
                    try:
                        source_date = valid_date(args["date"])
                        index = _diary_row(args["row"])
                        entry = diary.record(index, expected_day=source_date)
                        if entry["kind"] != "appointment":
                            raise BrowserError("Only appointments can be shared", 400)
                        data = export_ical(diary, row_index=index)
                    except CalendarEntryNotFound as exc:
                        raise BrowserError(str(exc), 404) from exc
                    except ValueError as exc:
                        raise BrowserError(str(exc), 400) from exc
                    self._send(200, data, "text/calendar; charset=utf-8",
                               {"Content-Disposition":
                                'attachment; filename="zefm-appointment.ics"'})
                elif parsed.path == "/calendar":
                    if set(args) - {"year", "month"}:
                        raise BrowserError("Unexpected calendar parameters")
                    today = date.today()
                    try:
                        year = int(args.get("year", today.year))
                        month = int(args.get("month", today.month))
                        if not 2 <= year <= 9998 or not 1 <= month <= 12:
                            raise ValueError
                    except ValueError as exc:
                        raise BrowserError("Invalid calendar month") from exc
                    self._send(200, page("Calendar", month_page(diary, year, month)))
                elif parsed.path == "/calendar-week":
                    if set(args) - {"date"}:
                        raise BrowserError("Unexpected weekly calendar parameters")
                    try:
                        content = week_page(diary, args.get("date"))
                    except (ValueError, OverflowError) as exc:
                        raise BrowserError("Invalid weekly calendar date") from exc
                    self._send(200, page("Weekly Calendar", content))
                elif parsed.path == "/diary-agenda":
                    if set(args) - {"days", "kind"}:
                        raise BrowserError("Unexpected agenda parameters")
                    raw_days = args.get("days", "30")
                    if raw_days not in {"7", "30", "90"}:
                        raise BrowserError("Invalid agenda period")
                    try:
                        content = agenda_page(
                            diary, days=int(raw_days), kind=args.get("kind", "all"))
                    except ValueError as exc:
                        raise BrowserError(str(exc)) from exc
                    self._send(200, page("Calendar Agenda", content))
                elif parsed.path == "/diary-search":
                    if set(args) - {"q", "from", "to", "kind"}:
                        raise BrowserError("Unexpected diary search parameters")
                    try:
                        content = diary_search_page(
                            diary, query=args.get("q", ""),
                            start=args.get("from", ""), end=args.get("to", ""),
                            kind=args.get("kind", "all"))
                    except ValueError as exc:
                        raise BrowserError(str(exc)) from exc
                    self._send(200, page("Search Diary", content))
                elif parsed.path == "/diary":
                    if set(args) != {"date"}:
                        raise BrowserError("Expected diary date")
                    try:
                        day = valid_date(args["date"])
                    except ValueError as exc:
                        raise BrowserError(str(exc)) from exc
                    self._send(200, page("Diary", day_page(diary, day, token)))
                elif parsed.path in ("/diary-edit", "/diary-delete"):
                    if set(args) != {"date", "row"}:
                        raise BrowserError("Expected diary date and row number")
                    try:
                        day = valid_date(args["date"])
                    except ValueError as exc:
                        raise BrowserError(str(exc)) from exc
                    index = _diary_row(args["row"])
                    if parsed.path == "/diary-edit":
                        content = entry_edit_page(diary, day, index, token)
                        self._send(200, page("Edit diary entry", content))
                    else:
                        content = entry_delete_page(diary, day, index, token)
                        self._send(200, page("Delete diary entry", content))
                elif parsed.path == "/new-database":
                    if set(args) - {"path"}:
                        raise BrowserError("Unexpected database creation parameters")
                    directory, _ = files.list_directory(rel)
                    self._send(200, page("New JSON database", new_database_page(files.relative(directory), token)))
                elif parsed.path == "/database":
                    if set(args) - {"path", "page"}:
                        raise BrowserError("Unexpected database parameters")
                    raw = args.get("page", "1")
                    if not raw.isascii() or not raw.isdigit() or len(raw) > 4 or int(raw) < 1:
                        raise BrowserError("Invalid database page")
                    self._send(200, page(rel, database_page(files, rel, token, int(raw))))
                elif parsed.path == "/new-file":
                    if set(args) - {"path", "back"}:
                        raise BrowserError("Unexpected new-file parameters")
                    directory, _ = files.list_directory(rel)
                    directory_relative = files.relative(directory)
                    back = escape(safe_listing_return(
                        files, back_state, directory_relative), quote=True)
                    form = (
                        f'<p><a href="{back}">← Back to directory</a></p>'
                        f'<h2>New file in: {escape(directory_relative)}</h2>'
                        f'<p><a href="{escape(link("/new-database", directory_relative), quote=True)}">New JSON database (spreadsheet-style)</a></p>'
                        '<p>Creates an empty file only if its name does not exist. '
                        'You can edit the new file afterward.</p>'
                        '<form action="/new-file" method="post" accept-charset="utf-8">'
                        f'<input type="hidden" name="csrf" value="{escape(token, quote=True)}">'
                        f'<input type="hidden" name="path" value="{escape(directory_relative, quote=True)}">'
                        f'<input type="hidden" name="back" value="{escape(back_state or "", quote=True)}">'
                        '<label>Filename <input name="name" required maxlength="255" '
                        'autocomplete="off" autofocus></label> '
                        '<button type="submit">Create file</button></form>')
                    self._send(200, page("New file", form))
                elif parsed.path == "/search-text":
                    if set(args) - {"path", "q", "case"}:
                        raise BrowserError("Unexpected search parameters")
                    directory, _ = files.list_directory(rel)
                    scope = files.relative(directory)
                    query = args.get("q", "")
                    case_sensitive = args.get("case") == "1"
                    if args.get("case", "0") not in ("0", "1"):
                        raise BrowserError("Invalid case sensitivity flag")
                    listing_back = escape(link("/listing", scope), quote=True)
                    fields = ('<h1>Search file contents</h1>'
                              f'<p><a href="{listing_back}">← Back to directory</a></p>'
                              '<form method="get" action="/search-text" accept-charset="utf-8">'
                              f'<input type="hidden" name="path" value="{escape(scope, quote=True)}">'
                              '<label>Text <input type="search" name="q" required maxlength="200" '
                              f'value="{escape(query, quote=True)}"></label> '
                              '<label><input type="checkbox" name="case" value="1"'
                              + (' checked' if case_sensitive else '') + '> Match case</label> '
                              '<button type="submit">Search</button></form>'
                              '<p><small>Searches this directory and subdirectories; '
                              'only readable UTF-8 files within browsing root. '
                              'At most 100 matching lines are shown.</small></p>')
                    if query:
                        result = search_text(files, scope, query, case_sensitive=case_sensitive)
                        summary = (f'<p>{len(result.hits)} matching lines in '
                                   f'{result.files_scanned} examined files'
                                   + (' (limit reached; results incomplete)' if result.truncated else '')
                                   + '.</p>')
                        rows = []
                        for hit in result.hits:
                            url = escape(link("/view", hit.path), quote=True)
                            rows.append('<tr><td><a href="' + url + '">'
                                        + escape(hit.path) + '</a></td><td>'
                                        + str(hit.line) + '</td><td><code>'
                                        + escape(hit.excerpt) + '</code></td></tr>')
                        body = (fields + summary
                                + '<table><thead><tr><th>File</th><th>Line</th>'
                                '<th>Matching text</th></tr></thead><tbody>'
                                + ''.join(rows) + '</tbody></table>')
                    else:
                        body = fields
                    self._send(200, page("Search String", body))
                elif parsed.path == "/listing":
                    if set(args) - {"path", "page", "sort", "filter"}:
                        raise BrowserError("Unexpected listing parameters")
                    if "page" in args and (not args["page"].isdigit()
                                           or not (1 <= len(args["page"]) <= 9)
                                           or int(args["page"]) < 1):
                        raise BrowserError("Invalid listing page")
                    if args.get("sort", "timekey") not in {
                            "filename", "filetype", "timekey", "size", "notes"}:
                        raise BrowserError("Invalid listing sort")
                    if len(args.get("filter", "")) > 200:
                        raise BrowserError("Filename filter is too long")
                    # Validate the directory before showing a JavaScript shell.
                    files.list_directory(rel)
                    self._send(200, listing_shell(gethostname(), token, open_in_editor is not None),
                               allow_local_script=True)
                elif parsed.path == "/api/listing-page":
                    if set(args) - {"path", "page", "sort", "filter"}:
                        raise BrowserError("Unexpected paging parameters")
                    raw_page = args.get("page", "1")
                    if not raw_page.isdecimal() or len(raw_page) > 7:
                        raise BrowserError("Invalid page number")
                    data = paged_listing(files, rel, page=int(raw_page),
                                         sort=args.get("sort", "timekey"),
                                         filter_text=args.get("filter", ""),
                                         notes_path=notes_path)
                    self._send(200, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                               "application/json; charset=utf-8")
                elif parsed.path == "/api/files":
                    if set(args) - {"path"}:
                        raise BrowserError("Unexpected listing parameters")
                    data = listing_data(files, rel, notes_path)
                    self._send(200, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                               "application/json; charset=utf-8")
                elif parsed.path in ("/listing.css", "/listing.js", "/build.js", "/math.css", "/mathjax-config.js"):
                    if args:
                        raise BrowserError("Unexpected asset parameters")
                    name = parsed.path[1:]
                    data = (Path(__file__).resolve().parent / name).read_bytes()
                    self._send(200, data, ("text/css" if name.endswith(".css")
                                           else "text/javascript") + "; charset=utf-8")
                elif parsed.path == "/dictionary-lookup":
                    if set(args) != {"q"}:
                        raise BrowserError("Invalid dictionary lookup parameters")
                    try:
                        result = lookup_results(args["q"])
                    except (OSError, UnicodeError, ValueError) as exc:
                        raise BrowserError("Dictionary: " + str(exc), 400) from exc
                    self._send(200, json.dumps(result, ensure_ascii=False).encode("utf-8"),
                               "application/json; charset=utf-8")
                elif parsed.path == "/dictionary":
                    if set(args) - {"q", "field", "mode"}:
                        raise BrowserError("Unexpected dictionary parameters")
                    try:
                        content = dictionary_page(args.get("q", ""), args.get("field", "all"),
                                                  args.get("mode", "exact"))
                    except (OSError, UnicodeError, ValueError) as exc:
                        raise BrowserError("Dictionary: " + str(exc), 400) from exc
                    self._send(200, page("Yiddish dictionary", content), allow_local_script=True)
                elif parsed.path == "/rtl-keymap.js":
                    if args:
                        raise BrowserError("Unexpected script parameters")
                    self._send(200, RTL_KEYMAP_JS.encode("utf-8"),
                               "text/javascript; charset=utf-8")
                elif parsed.path == "/build":
                    if set(args) - {"path", "back"}:
                        raise BrowserError("Unexpected build parameters")
                    source, descriptor = checked_source(files, rel, for_build=True)
                    target = escape(safe_listing_return(files, back_state,
                                        files.relative(source.parent)), quote=True)
                    engine = escape(descriptor["build"])
                    content = (
                        f'<p><a href="{target}">← Return to listing</a></p>'
                        f'<h2>Build PDF: {escape(source.name)}</h2>'
                        f'<p>Engine: {engine}. Build may take several seconds. '
                        'The browser opens the new PDF only after a successful build.</p>'
                        '<p><small>Only compile trusted documents. TeX can access '
                        'local files even when shell escape is disabled.</small></p>'
                        '<form action="/build" method="post" id="zefm-build-form">'
                        f'<input type="hidden" name="csrf" value="{escape(token,quote=True)}">'
                        f'<input type="hidden" name="path" value="{escape(rel,quote=True)}">'
                        f'<button type="submit" id="zefm-build-button">Compile and view PDF</button>'
                        '</form>'
                        '<p id="zefm-build-status" role="status"></p>'
                        '<pre id="zefm-build-log" style="white-space:pre-wrap"></pre>'
                        '<script src="/build.js" defer></script>'
                    )
                    self._send(200, page("Build PDF", content), allow_local_script=True)
                elif parsed.path == "/rename":
                    if set(args) - {"path", "back"}:
                        raise BrowserError("Unexpected rename parameters")
                    source = files.resolve(rel)
                    if not source.is_file() or (files.root / rel).is_symlink():
                        raise BrowserError("File not found for rename", 404)
                    back = escape(safe_listing_return(files, back_state, files.relative(source.parent)), quote=True)
                    content = (
                        f'<p><a href="{back}">← Open source directory</a></p>'
                        f'<h2>Rename: {escape(rel)}</h2>'
                        '<p>Existing files are never overwritten. Notes follow the renamed file.'
                        ' Close any open desktop editor buffer before renaming.</p>'
                        '<form method="post" action="/rename" accept-charset="utf-8">'
                        f'<input type="hidden" name="csrf" value="{escape(token,quote=True)}">'
                        f'<input type="hidden" name="path" value="{escape(rel,quote=True)}">'
                        f'<input type="hidden" name="back" value="{escape(back_state or "",quote=True)}">'
                        f'<label>New filename: <input name="name" required maxlength="255"'
                        f' value="{escape(source.name,quote=True)}"></label> '
                        '<button type="submit">Rename file</button></form>'
                    )
                    self._send(200, page("Rename file", content))
                elif parsed.path == "/move":
                    if set(args) - {"path", "back"}:
                        raise BrowserError("Unexpected move parameters")
                    source = files.resolve(rel)
                    if not source.is_file() or (files.root / rel).is_symlink():
                        raise BrowserError("File not found for moving", 404)
                    back = escape(safe_listing_return(files, back_state, files.relative(source.parent)), quote=True)
                    current_directory = escape(files.relative(source.parent), quote=True)
                    content = (
                        f'<p><a href="{back}">← Back</a></p>'
                        f'<h2>Move file: {escape(rel)}</h2>'
                        '<p>Move to another existing directory inside this ZEFM root, '
                        'or rename it in the current directory. '
                        'No file will be overwritten; Notes move with the file. '
                        'Close any open desktop editor buffer first.</p>'
                        '<form method="post" action="/move" accept-charset="utf-8">'
                        f'<input type="hidden" name="csrf" value="{escape(token,quote=True)}">'
                        f'<input type="hidden" name="path" value="{escape(rel,quote=True)}">'
                        f'<input type="hidden" name="back" value="{escape(back_state or "",quote=True)}">'
                        '<p><label>Destination directory (relative to browsing root): '
                        f'<input name="destination" required value="{current_directory}"></label></p>'
                        '<p><label>New filename (optional, leave blank to keep the name): '
                        '<input name="new_name" maxlength="255" value=""></label></p>'
                        '<button type="submit">Move file</button></form>'
                    )
                    self._send(200, page("Move file", content))
                elif parsed.path == "/delete":
                    if set(args) - {"path", "back"}:
                        raise BrowserError("Unexpected Trash parameters")
                    source = files.resolve(rel)
                    if (not source.is_file() or (files.root / rel).is_symlink()
                            or ".zefm-trash" in Path(rel).parts):
                        raise BrowserError("Only ordinary files can be moved to Trash", 404)
                    back = escape(safe_listing_return(
                        files, back_state, files.relative(source.parent)), quote=True)
                    content = (
                        f'<p><a href="{back}">← Cancel and return to directory</a></p>'
                        f'<h2>Move to Trash: {escape(rel)}</h2>'
                        '<p>The file and its attached Notes will be saved in a '
                        'recoverable Trash under the ZEFM browsing root. '
                        'Nothing is permanently deleted. Close any open editor '
                        'buffer before proceeding.</p>'
                        '<form method="post" action="/delete" accept-charset="utf-8">'
                        f'<input type="hidden" name="csrf" value="{escape(token, quote=True)}">'
                        f'<input type="hidden" name="path" value="{escape(rel, quote=True)}">'
                        f'<input type="hidden" name="back" value="{escape(back_state or "", quote=True)}">'
                        '<button type="submit" name="confirm" value="trash">'
                        'Move file to Trash</button></form>'
                    )
                    self._send(200, page("Move file to Trash", content))
                elif parsed.path == "/trash":
                    if set(args):
                        raise BrowserError("Unexpected Trash list parameters")
                    entries = trash_manager.list_items()
                    rows = []
                    for entry in entries:
                        item_id = entry["id"]
                        name = escape(entry["original"])
                        stamp = __import__("datetime").datetime.fromtimestamp(
                            entry["time"]).strftime("%Y-%m-%d %H:%M")
                        rows.append(
                            '<tr><td>' + name + '</td><td>' + escape(stamp) +
                            '</td><td><form action="/restore" method="post">'
                            f'<input type="hidden" name="csrf" value="{escape(token, quote=True)}">'
                            f'<input type="hidden" name="id" value="{item_id}">'
                            '<button type="submit">Restore</button></form></td></tr>')
                    content = (
                        '<h1>Recoverable Trash</h1>'
                        '<p><a href="/listing?path=.">← Back to files</a></p>'
                        '<p>Files and their attached Notes can be restored, '
                        'provided the original directory still exists and '
                        'the original filename is unused. '
                        'ZEFM does not permanently delete these files.</p>'
                        + ('<table><thead><tr><th>Original location</th>'
                           '<th>Moved to Trash</th><th>Action</th></tr>'
                           '</thead><tbody>' + ''.join(rows) + '</tbody></table>'
                           if rows else '<p>Trash is empty.</p>'))
                    self._send(200, page("Recoverable Trash", content))
                elif parsed.path == "/copy":
                    if set(args) - {"path", "back"}:
                        raise BrowserError("Unexpected copy parameters")
                    source = files.resolve(rel)
                    if not source.is_file() or (files.root / rel).is_symlink():
                        raise BrowserError("Source file not found", 404)
                    if source.stat().st_size > MAX_COPY_BYTES:
                        raise BrowserError("File too large to copy in browser", 413)
                    back = escape(safe_listing_return(
                        files, back_state, files.relative(source.parent)), quote=True)
                    default_name = "Copy of " + source.name
                    default_directory = files.relative(source.parent)
                    content = (
                        f'<p><a href="{back}">← Back to directory</a></p>'
                        f'<h2>Copy file: {escape(rel)}</h2>'
                        '<p>Copy within the current directory or to another directory '
                        'inside the selected ZEFM root. Existing files are never replaced.</p>'
                        '<form method="post" action="/copy" accept-charset="utf-8">'
                        f'<input type="hidden" name="csrf" value="{escape(token, quote=True)}">'
                        f'<input type="hidden" name="path" value="{escape(rel, quote=True)}">'
                        f'<input type="hidden" name="back" value="{escape(back_state or "", quote=True)}">'
                        f'<p><label>New filename: <input name="name" maxlength="255" required'
                        f' value="{escape(default_name, quote=True)}"></label></p>'
                        '<p><label>Destination directory (relative to ZEFM root): '
                        f'<input name="destination" size="48" required '
                        f'value="{escape(default_directory, quote=True)}"></label></p>'
                        '<p><button type="submit">Create copy</button></p></form>'
                    )
                    self._send(200, page("Copy file", content))
                elif parsed.path == "/pdf":
                    if set(args) - {"path", "back"}:
                        raise BrowserError("Unexpected PDF parameters")
                    self._serve_pdf(rel)
                elif parsed.path == "/djvu-page":
                    if set(args) - {"path", "page"}:
                        raise BrowserError("Unexpected DjVu parameters")
                    raw_page = args.get("page", "1")
                    if not raw_page.isdecimal() or len(raw_page) > 5:
                        raise BrowserError("Invalid DjVu page")
                    self._send(200, djvu_page(files, rel, int(raw_page)), "image/png")
                elif parsed.path == "/view-entry":
                    if set(args) != {"path", "member"}:
                        raise BrowserError("Unexpected archive preview parameters")
                    member = args["member"]
                    text = view_text_member(files, rel, member)
                    back = escape(link("/view", rel), quote=True)
                    body = (
                        f'<p><a href="{back}">← Back to archive listing</a></p>'
                        f'<h2>Archive text member: {escape(member)}</h2>'
                        '<p>Read-only UTF-8 preview; no file was extracted '
                        'or executed. Only 1 MiB of text can be previewed.</p>'
                        f'<pre dir="auto">{escape(text)}</pre>'
                    )
                    self._send(200, page("Archive text preview", body))
                elif parsed.path == "/extract-entry":
                    if set(args) != {"path", "member"}:
                        raise BrowserError("Unexpected archive extraction parameters")
                    member = args["member"]
                    suggested, size = member_details(files, rel, member)
                    archive_path = files.resolve(rel)
                    folder = files.relative(archive_path.parent)
                    back = escape(link("/view", rel), quote=True)
                    content = (
                        f'<p><a href="{back}">← Back to archive listing</a></p>'
                        f'<h2>Extract one file from {escape(rel)}</h2>'
                        f'<p>Archive member: <code>{escape(member)}</code> '
                        f'({size} bytes)</p>'
                        '<p>Only this regular file will be extracted. Nested '
                        'archive paths are not recreated: output is placed '
                        'directly in the chosen existing directory. '
                        'Existing files are never overwritten. '
                        'Extracted files have private (0600) permissions.</p>'
                        '<form method="post" action="/extract-entry" '
                        'accept-charset="utf-8">'
                        f'<input type="hidden" name="csrf" value="{escape(token, quote=True)}">'
                        f'<input type="hidden" name="path" value="{escape(rel, quote=True)}">'
                        f'<input type="hidden" name="member" value="{escape(member, quote=True)}">'
                        '<p><label>Destination directory (relative to browsing root): '
                        f'<input name="destination" required value="{escape(folder, quote=True)}">'
                        '</label></p>'
                        '<p><label>Output filename: '
                        f'<input name="name" required maxlength="255" value="{escape(suggested, quote=True)}">'
                        '</label></p>'
                        '<button type="submit">Extract this file</button></form>'
                    )
                    self._send(200, page("Extract archive member", content))
                elif parsed.path == "/view":
                    if set(args) - {"path", "back", "chapter", "page", "format", "sort", "desc", "filter", "column", "sort_type", "page_size", "export", "total1", "total2", "total3", "transpose", "hidden", "row", "record_path", "stat", "group", "period", "drill", "detail", "choose_columns", "visible", "hidden_rows", "row_revision", "choose_rows", "picked", "keep_rows", "selection_columns", "selection_rows", "selection_mode", "row_calc", "row_operation", "row_missing", "print_layout", "print_title", "label_start", "label_x", "label_y"}:
                        raise BrowserError("Unexpected view parameters")
                    descriptor = handler_for(rel)
                    if descriptor["extension"] == ".ics":
                        self._send(303, b"", extra={
                            "Location": "/calendar-import?" + urlencode({"path": rel})})
                        return
                    kind = descriptor["view"]
                    if kind == "delimited" or (descriptor["extension"] in DATAFRAME_EXTENSIONS and args.get("format") == "pandas"):
                        table_format = args.get("format", "html")
                        if table_format == "pandas":
                            if args.get("desc", "0") not in ("0", "1"):
                                raise BrowserError("Invalid descending sort flag")
                            if args.get("transpose", "0") not in ("0", "1"):
                                raise BrowserError("Invalid transpose flag")
                            raw_detail = args.get("detail", "")
                            if raw_detail and not (raw_detail.isascii() and raw_detail.isdigit() and len(raw_detail) <= 6 and int(raw_detail) >= 1):
                                raise BrowserError("Invalid record detail number")
                            raw_row = args.get("row", "")
                            if raw_row and not (raw_row.isascii() and raw_row.isdigit() and len(raw_row) <= 6 and int(raw_row) >= 1):
                                raise BrowserError("Invalid DataFrame row number")
                            raw_page = args.get("page", "1")
                            raw_size = args.get("page_size", "50")
                            if not (raw_page.isascii() and raw_page.isdigit() and len(raw_page) <= 6
                                    and raw_size in ("25", "50", "100", "250")):
                                raise BrowserError("Invalid DataFrame paging parameters")
                            raw_label_start = args.get("label_start", "1")
                            if not raw_label_start.isascii() or not raw_label_start.isdigit() or len(raw_label_start) > 2 or not 1 <= int(raw_label_start) <= 30:
                                raise BrowserError("Invalid first label position")
                            offsets = [args.get("label_x", "0"), args.get("label_y", "0")]
                            if any(v not in {str(n) for n in range(-5, 6)} for v in offsets):
                                raise BrowserError("Invalid label alignment offset")
                            export = args.get("export", "")
                            visible_columns = None
                            if "choose_columns" in args or "visible" in args:
                                if args.get("choose_columns") != "1" or "visible" not in args or export:
                                    raise BrowserError("Invalid column selection request")
                                visible_columns = json.loads(args["visible"])
                            picked_rows = None
                            if "choose_rows" in args or "picked" in args:
                                if args.get("choose_rows") != "1" or "picked" not in args or export or raw_detail:
                                    raise BrowserError("Invalid row selection request")
                                picked_rows = json.loads(args["picked"])
                            try:
                                content = dataframe_preview(
                                    files, rel, sort=args.get("sort", ""),
                                    descending=args.get("desc") == "1",
                                    contains=args.get("filter", ""),
                                    column=args.get("column", ""),
                                    sort_type=args.get("sort_type", "text"),
                                    page=int(raw_page), page_size=int(raw_size), export=export,
                                    total1=args.get("total1", ""), total2=args.get("total2", ""),
                                    total3=args.get("total3", ""), transpose=args.get("transpose") == "1",
                                    hidden=args.get("hidden", ""), row_number=int(raw_row or "0"),
                                    record_path=args.get("record_path", ""), stat=args.get("stat", "sum"),
                                    group=args.get("group", ""), period=args.get("period", "value"),
                                    show_calculation_errors=True, drill=args.get("drill", ""),
                                    detail=int(raw_detail or "0"), visible_columns=visible_columns,
                                    hidden_rows=args.get("hidden_rows", ""), row_revision=args.get("row_revision", ""),
                                    picked_rows=picked_rows, keep_rows=args.get("keep_rows", ""),
                                    selection_columns=args.get("selection_columns", ""),
                                    selection_rows=args.get("selection_rows", ""),
                                    selection_mode=args.get("selection_mode", "keep"),
                                    row_calc=args.get("row_calc", ""),
                                    row_operation=args.get("row_operation", "both"),
                                    row_missing=args.get("row_missing", "available"),
                                    print_layout=args.get("print_layout", ""), print_title=args.get("print_title", ""),
                                    label_start=int(raw_label_start), label_x=int(offsets[0]), label_y=int(offsets[1]))
                            except BrowserError as exc:
                                if export or args.get("print_layout") or descriptor["extension"] != ".json" or exc.status not in (400, 415):
                                    raise
                                content = ('<h2>DataFrame view</h2><p>' + escape(str(exc)) + '</p>'
                                           + json_record_path_form(rel, args.get("record_path", "")))
                                self._send(exc.status, page(rel, content))
                                return
                            if args.get("print_layout"):
                                self._send(200, content.encode("utf-8"))
                                return
                            if export:
                                from urllib.parse import quote
                                ext, mime = {
                                    "json": (".json", "application/json"),
                                    "jsonl": (".jsonl", "application/x-ndjson"),
                                    "markdown": (".md", "text/markdown"),
                                    "csv": (".csv", "text/csv"),
                                    "html": (".html", "text/html"),
                                    "bib": (".bib", "application/x-bibtex"),
                                }[export]
                                filename = files.resolve(rel).stem + (f"-record-{raw_detail}" if raw_detail else "-export") + ext
                                self._send(200, content.encode("utf-8"), mime + "; charset=utf-8",
                                           extra={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename, safe="")})
                                return
                        else:
                            if set(args) & {"sort", "desc", "filter", "column", "sort_type", "page_size", "export", "total1", "total2", "total3", "transpose", "hidden", "row", "record_path", "stat", "group", "period", "drill", "detail", "choose_columns", "visible", "hidden_rows", "row_revision", "choose_rows", "picked", "keep_rows", "selection_columns", "selection_rows", "selection_mode", "row_calc", "row_operation", "row_missing", "print_layout", "print_title", "label_start", "label_x", "label_y"}:
                                raise BrowserError("DataFrame options require pandas format")
                            try:
                                content = csv_preview(files, rel, table_format)
                            except BrowserError as exc:
                                if exc.status != 413:
                                    raise
                                data_url = escape("/view?" + urlencode({"path": rel, "format": "pandas"}), quote=True)
                                content = f'<p><a href="{data_url}">pandas DataFrame</a></p><p>{escape(str(exc))}</p>'
                        self._send(200, page(rel, content))
                        return
                    if descriptor["extension"] in (".jsonl", ".ndjson", ".bib"):
                        data_url = escape("/view?" + urlencode({"path": rel, "format": "pandas"}), quote=True)
                        try:
                            content = preview_text(files, rel) or ""
                        except BrowserError as exc:
                            if exc.status != 413:
                                raise
                            content = "<p>" + escape(str(exc)) + "</p>"
                        self._send(200, page(rel, f'<p><a href="{data_url}">pandas DataFrame</a></p>' + content))
                        return
                    if kind == "structured":
                        try:
                            content = transformed_document(files, rel)
                        except BrowserError as exc:
                            if descriptor["extension"] != ".json" or exc.status != 413:
                                raise
                            content = "<p>" + escape(str(exc)) + "</p>"
                        if descriptor["extension"] == ".json":
                            data_url = escape("/view?" + urlencode({"path": rel, "format": "pandas"}), quote=True)
                            content = f'<p><a href="{data_url}">pandas DataFrame</a></p>' + content
                        if descriptor["extension"] == ".ipynb":
                            self._send(200, content.encode("utf-8"),
                                       extra={"Content-Security-Policy":
                                              "default-src 'none'; style-src 'unsafe-inline'; "
                                              "img-src data:; font-src data:; "
                                              "base-uri 'none'; frame-ancestors 'none'"})
                        else:
                            self._send(200, page(rel, content))
                        return
                    if kind == "postscript":
                        self._send(200, postscript_pdf(files, rel), "application/pdf",
                                   {"Content-Disposition": "inline"})
                        return
                    if kind == "archive":
                        self._send(200, page(rel, archive_listing(files, rel, enable_extract=True, enable_preview=True)))
                        return
                    if kind == "image":
                        data = image_preview(files, rel, descriptor["extension"])
                        self._send(200, data, descriptor["mime"])
                        return
                    if kind in ("download", "auto"):
                        if kind == "auto":
                            preview = preview_text(files, rel, automatic=True)
                            if preview is not None:
                                back = escape(safe_listing_return(
                                    files, back_state,
                                    files.relative(files.resolve(rel).parent)), quote=True)
                                self._send(200, page(rel,
                                    f'<p><a href="{back}">← Back</a></p>' + preview))
                                return
                        self._send(302, b"", extra={"Location": link("/raw", rel)})
                        return
                    if kind == "epub":
                        raw_chapter = args.get("chapter", "0")
                        if not raw_chapter.isdecimal() or len(raw_chapter) > 5:
                            raise BrowserError("Invalid EPUB chapter")
                        self._send(200, page(rel, epub_page(files, rel, int(raw_chapter))))
                        return
                    if kind == "djvu":
                        raw_page = args.get("page", "1")
                        if not raw_page.isdecimal() or len(raw_page) > 5 or int(raw_page) < 1:
                            raise BrowserError("Invalid DjVu page")
                        number = int(raw_page)
                        previous = (f'<a href="{escape(link("/view", rel) + "&page=" + str(number-1), quote=True)}">← Previous</a> '
                                    if number > 1 else "")
                        following = f' <a href="{escape(link("/view", rel) + "&page=" + str(number+1), quote=True)}">Next →</a>'
                        src = escape(link("/djvu-page", rel) + "&page=" + str(number), quote=True)
                        body = (f"<h2>{escape(rel)}</h2><nav>{previous}Page {number}{following}</nav>"
                                f'<p><img src="{src}" alt="DjVu page {number}" style="max-width:100%;height:auto"></p>')
                        self._send(200, page(rel, body), extra={
                            "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'self' 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'"})
                        return
                    suffix = files.resolve(rel).suffix.casefold()
                    if suffix == ".pdf":
                        self._serve_pdf(rel)
                        return
                    if handler_for(rel)["view"] == "markdown":
                        directory = files.relative(files.resolve(rel).parent)
                        directory_url = link("/listing", directory)
                        return_url = safe_listing_return(files, back_state, directory)
                        markup = markdown_html(files, rel).decode("utf-8")
                        data = preview_navigation(markup, directory_url, return_url).encode("utf-8")
                        self._send(200, data,
                                   extra={"Content-Security-Policy": MATHJAX_PREVIEW_CSP})
                        return
                    if suffix in (".html", ".htm", ".xhtml"):
                        # Redirect so relative CSS/images resolve beside the
                        # HTML document instead of under the /view endpoint.
                        self._send(302, b"", extra={"Location": site_url(rel)})
                        return
                    preview = preview_text(files, rel)
                    back = escape(safe_listing_return(
                        files, back_state,
                        files.relative(files.resolve(rel).parent)), quote=True)
                    quick_edit = (f' <a href="{escape(link("/edit", rel), quote=True)}">'
                                  'Quick edit</a>'
                                  if files.resolve(rel).stat().st_size <= MAX_EDIT_BYTES
                                  else "")
                    self._send(200, page(rel, f'<p><a href="{back}">← Back</a>'
                                              + quick_edit + '</p>' + preview))
                elif parsed.path == "/edit":
                    if set(args) - {"path", "dir", "back"}:
                        raise BrowserError("Unexpected edit parameters", 400)
                    direction = args.get("dir", "rtl" if Path(rel).suffix.casefold() == ".yid" else "ltr")
                    if direction not in ("ltr", "rtl"):
                        raise BrowserError("Invalid text direction", 400)
                    text, digest = files.read_text(rel)
                    textarea_direction = (' dir="rtl" style="text-align:right" id="zefm-rtl-content"'
                                          f' data-zefm-keymap="{escape(yiddish_keymap_json(), quote=True)}"'
                                          if direction == "rtl" else '')
                    rtl_controls = (
                        '<p><label><input type="checkbox" id="zefm-yiddish-keymap" checked>'
                        ' Enable original Yiddish Alt keymap</label> '
                        '<button type="button" id="zefm-dictionary-lookup">Look up word (Shift+Space)</button> '
                        '<a href="/dictionary" target="_blank" rel="noopener">Yiddish dictionary</a></p>'
                        '<p><small>Alt+B = ב; Alt+Shift+I = אי. '
                        'Characters advance leftward; text is stored in logical Unicode order. '
                        'Uncheck to use the system keyboard.</small></p>'
                        if direction == "rtl" else '')
                    rtl_script = ('<script src="/rtl-keymap.js" defer></script>'
                                  if direction == "rtl" else '')
                    listing_return = escape(safe_listing_return(files, back_state, files.relative(files.resolve(rel).parent)), quote=True)
                    content = (f'<p><a href="{listing_return}">← Back</a> · '
                               f'<a href="{listing_return}" target="_blank" rel="noopener">Open another file in a new tab</a></p>'
                               f'<h2>Quick edit{" (RTL)" if direction == "rtl" else ""}: {escape(rel)}</h2>'
                               '<form action="/edit" method="post" accept-charset="utf-8">'
                               f'<input type="hidden" name="csrf" value="{escape(token, quote=True)}">'
                               f'<input type="hidden" name="path" value="{escape(rel, quote=True)}">'
                               f'<input type="hidden" name="back" value="{escape(back_state or "",quote=True)}">'
                               f'<input type="hidden" name="digest" value="{digest}">'
                               f'{rtl_controls}'
                               f'<textarea name="content"{textarea_direction}>{escape(text)}</textarea><p><button type="submit">Save</button></p></form>'
                               f'{rtl_script}')
                    self._send(200, page(rel, content), allow_local_script=(direction == "rtl"))
                elif parsed.path == "/notes":
                    if set(args) - {"path", "back"}:
                        raise BrowserError("Unexpected notes parameters")
                    p = files.resolve(rel)
                    if not p.is_file():
                        raise BrowserError("Not a file", 404)
                    with note_lock:
                        try:
                            notes = WordNotes(notes_path).for_file(str(p))
                        except (OSError, ValueError) as exc:
                            raise BrowserError(f"Cannot read local notes: {exc}", 500) from exc
                    results = "".join(
                        f'<section><h3>{escape(note["word"])}</h3>'
                        f'<p><a href="{escape(link("/note-edit", rel) + "&word=" + quote(note["word"], safe="") + ("&" + urlencode({"back":back_state}) if back_state else ""), quote=True)}">Edit note</a></p>'
                        f'<pre>{escape(note["data"])}</pre></section>' for note in notes)
                    if not results:
                        results = '<p>No word-attached Notes for this file.</p>'
                    back = escape(safe_listing_return(files, back_state, files.relative(p.parent)), quote=True)
                    create = escape(link("/note-edit", rel) + ("&" + urlencode({"back":back_state}) if back_state else ""), quote=True)
                    self._send(200, page(f"Notes: {rel}", f'<p><a href="{back}">← Back</a></p>'
                                         f'<h2>Notes: {escape(rel)}</h2>'
                                         f'<p><a href="{create}">Add Note</a></p>{results}'))
                elif parsed.path == "/note-edit":
                    if set(args) - {"path", "word", "back"}:
                        raise BrowserError("Unexpected note-edit parameters")
                    p = files.resolve(rel)
                    if not p.is_file():
                        raise BrowserError("Not a file", 404)
                    word=args.get("word", "")
                    if len(word)>500:
                        raise BrowserError("Note word is too long", 400)
                    with note_lock:
                        try:
                            record=WordNotes(notes_path).get(str(p),word) if word else None
                        except (OSError,ValueError) as exc:
                            raise BrowserError(f"Cannot read local notes: {exc}", 500) from exc
                    data=record["data"] if record else ""
                    revision=note_version(record)
                    back=escape(link("/notes",rel) + ("&" + urlencode({"back":back_state}) if back_state else ""),quote=True)
                    word_label=(f'<strong>Word: {escape(word)}</strong>' if word else
                                '<label>Word or phrase: <input name="word" required maxlength="500"></label>')
                    word_field=(f'<input type="hidden" name="word" value="{escape(word,quote=True)}">' if word else "")
                    body=(f'<p><a href="{back}">← Notes</a></p><h2>Note: {escape(rel)}</h2>'
                          '<form action="/note-edit" method="post" accept-charset="utf-8">'
                          f'<input type="hidden" name="csrf" value="{escape(token,quote=True)}">'
                          f'<input type="hidden" name="path" value="{escape(rel,quote=True)}">'
                          f'<input type="hidden" name="back" value="{escape(back_state or "",quote=True)}">'
                          f'<input type="hidden" name="digest" value="{revision}">'
                          f'{word_label}{word_field}'
                          '<p><button type="submit">Save Note</button></p>'
                          f'<textarea name="content" aria-label="Note text">{escape(data)}</textarea>'
                          '<p><button type="submit">Save Note</button></p></form>')
                    self._send(200,page(f"Edit Note: {rel}",body))
                elif parsed.path == "/raw":
                    if set(args) - {"path", "back"}:
                        raise BrowserError("Unexpected raw parameters")
                    p = files.resolve(rel)
                    if not p.is_file():
                        raise BrowserError("Not a file", 404)
                    if p.stat().st_size > 16 * MAX_EDIT_BYTES:
                        raise BrowserError("File too large to download through browser", 413)
                    data = p.read_bytes()
                    filename = quote(p.name)
                    self._send(200, data, "application/octet-stream",
                               {"Content-Disposition": "attachment; filename*=UTF-8''" + filename})
            except CalendarEntryNotFound as exc:
                self._send(404, page("File manager error", f"<h2>{escape(str(exc))}</h2>"))
            except BrowserError as exc:
                self._send(exc.status, page("File manager error", f"<h2>{escape(str(exc))}</h2>"))
            except (OSError, ValueError) as exc:
                self._send(400, page("File manager error", f"<h2>{escape(str(exc))}</h2>"))

        def do_POST(self):
            try:
                if not self._host_ok():
                    raise BrowserError("Invalid Host header", 403)
                if not self._authorized():
                    return
                if not permitted("POST", urlsplit(self.path).path):
                    raise BrowserError("Unknown route", 404)
                if self.headers.get("Content-Type", "").split(";", 1)[0].strip() != "application/x-www-form-urlencoded":
                    raise BrowserError("Expected URL-encoded form", 415)
                try:
                    n = int(self.headers.get("Content-Length", ""))
                except ValueError as exc:
                    raise BrowserError("Missing or invalid Content-Length", 411) from exc
                if n <= 0 or n > 5 * MAX_EDIT_BYTES:
                    raise BrowserError("Form too large", 413)
                body = self.rfile.read(n).decode("utf-8", "strict")
                args = self._params(body)
                if not secrets.compare_digest(args.get("csrf", ""), token):
                    raise BrowserError("Invalid form token", 403)
                route = urlsplit(self.path).path
                return_to = args.get("back")
                if return_to:
                    safe_listing_return(files, return_to)
                if route=="/calendar-import-preview":
                    if set(args) != {"csrf", "ics"}:
                        raise BrowserError("Unexpected calendar import preview fields")
                    try:
                        entries = parse_ics(args["ics"])
                    except ValueError as exc:
                        raise BrowserError(str(exc)) from exc
                    if not entries:
                        raise BrowserError("No importable all-day events")
                    content = import_preview_page(
                        entries, args["ics"], diary.revision(), token)
                    self._send(200, page("Preview Calendar Import", content))
                elif route=="/calendar-import":
                    if set(args) != {"csrf", "ics", "revision"}:
                        raise BrowserError("Unexpected calendar import fields")
                    try:
                        entries = parse_ics(args["ics"])
                        if not entries:
                            raise ValueError("No importable all-day events")
                        imported, skipped = diary.append_many(
                            entries, skip_duplicates=True,
                            expected_revision=args["revision"])
                    except CalendarConflictError as exc:
                        raise BrowserError(str(exc), 409) from exc
                    except ValueError as exc:
                        raise BrowserError(str(exc)) from exc
                    self._send(200, page("Calendar Import Complete",
                        "<h1>Import complete</h1><p>" + str(imported) +
                        " appointments added; " + str(skipped) +
                        ' exact duplicates skipped.</p><p><a href="/calendar">Back to Calendar</a></p>'))
                elif route=="/diary-preview":
                    # Preview uses the same CSRF check as writes but never persists data.
                    if "row" in args:
                        _diary_row(args["row"])
                    try:
                        content = preview_page(args, token, diary)
                    except ValueError as exc:
                        raise BrowserError(str(exc)) from exc
                    self._send(200, page("Diary Preview", content))
                elif route=="/diary":
                    base = {"csrf", "date", "kind", "text"}
                    meta = {"start_time", "end_time", "timezone", "location"}
                    if set(args) not in (base, base | meta):
                        raise BrowserError("Unexpected diary entry parameters")
                    try:
                        diary.add(args["date"], args["text"], args["kind"],
                                  **{key: args[key] for key in meta}
                                  if meta <= set(args) else {})
                    except ValueError as exc:
                        raise BrowserError(str(exc)) from exc
                    # Return to the viewing-zone date, which can differ
                    # from the stored appointment date around midnight.
                    added = diary.read()[-1]
                    display_day = display_entry(added)["date"]
                    self._send(303, b"", extra={"Location": "/diary?" + urlencode({"date": display_day})})
                elif route=="/diary-edit":
                    base = {"csrf", "date", "row", "new_date", "kind", "text", "revision"}
                    meta = {"start_time", "end_time", "timezone", "location"}
                    if set(args) not in (base, base | meta):
                        raise BrowserError("Unexpected diary edit parameters")
                    try:
                        diary.update(_diary_row(args["row"]), args["new_date"],
                                     args["text"], args["kind"],
                                     args["revision"], expected_day=args["date"],
                                     **{key: args[key] for key in meta}
                                     if meta <= set(args) else {})
                    except CalendarConflictError as exc:
                        raise BrowserError(str(exc), 409) from exc
                    except CalendarEntryNotFound as exc:
                        raise BrowserError(str(exc), 404) from exc
                    updated = diary.record(_diary_row(args["row"]))
                    display_day = display_entry(updated)["date"]
                    self._send(303, b"", extra={"Location":
                        "/diary?" + urlencode({"date": display_day})})
                elif route=="/diary-delete":
                    if set(args) != {"csrf", "date", "row", "revision"}:
                        raise BrowserError("Unexpected diary delete parameters")
                    try:
                        diary.delete(_diary_row(args["row"]),
                                     args["revision"], expected_day=args["date"])
                    except CalendarConflictError as exc:
                        raise BrowserError(str(exc), 409) from exc
                    except CalendarEntryNotFound as exc:
                        raise BrowserError(str(exc), 404) from exc
                    self._send(303, b"", extra={"Location":
                        "/diary?" + urlencode({"date": args["date"]})})
                elif route=="/build":
                    if set(args) != {"csrf", "path"}:
                        raise BrowserError("Unexpected build parameters")
                    try:
                        result = build_pdf(files, args["path"])
                    except BrowserError as exc:
                        self._send(exc.status, json.dumps(
                            {"ok": False, "error": str(exc)}).encode("utf-8"),
                            "application/json; charset=utf-8")
                        return
                    self._send(200, json.dumps(result, ensure_ascii=False).encode("utf-8"),
                               "application/json; charset=utf-8")
                elif route == "/new-database":
                    if args.get("action") == "import":
                        if set(args) != {"csrf", "path", "action", "name", "source", "records",
                                         "import_format", "header", "fields", "numeric"}:
                            raise BrowserError("Unexpected database import fields")
                        with database_lock:
                            relative = import_database(files, args["path"], args["name"], args["source"],
                                                       args["records"], args["import_format"], args["header"],
                                                       args["fields"], args["numeric"])
                        self._send(303, b"", extra={"Location": "/database?" + urlencode({"path": relative})})
                        return
                    if set(args) != {"csrf", "path", "name", "fields", "numeric", "names", "blanks"}:
                        raise BrowserError("Unexpected database creation fields")
                    blanks = args["blanks"]
                    if not blanks.isascii() or not blanks.isdigit() or len(blanks) > 4:
                        raise BrowserError("Invalid number of blank rows")
                    with database_lock:
                        relative = create_database(files, args["path"], args["name"], args["fields"],
                                                   args["numeric"], args["names"], int(blanks))
                    self._send(303, b"", extra={"Location": "/database?" + urlencode({"path": relative})})
                elif route == "/database":
                    if args.get("action") == "preview_delete":
                        if set(args) != {"csrf", "path", "digest", "action", "rows"}:
                            raise BrowserError("Unexpected deletion preview parameters")
                        with database_lock:
                            content = delete_preview(files, args["path"], args["digest"], args["rows"], token)
                        self._send(200, page("Review database deletion", content))
                        return
                    if args.get("action") == "delete_rows":
                        if set(args) != {"csrf", "path", "digest", "action", "rows", "confirm"} or args["confirm"] != "yes":
                            raise BrowserError("Explicit confirmation is required")
                        with database_lock:
                            count, backup = delete_database_rows(files, args["path"], args["digest"],
                                                                 args["rows"], file_in_use)
                        if file_saved is not None:
                            try:
                                file_saved(str(files.resolve(args["path"])))
                            except Exception:
                                pass
                        self._send(200, page("Records deleted",
                            f"<h2>{count} records deleted</h2>"
                            f"<p>Backup: {escape(backup)}</p>"
                            f'<p><a href="{escape(link("/database", args["path"]), quote=True)}">Return to database</a></p>'))
                        return
                    if args.get("action") == "add_field":
                        if set(args) != {"csrf", "path", "digest", "action", "field", "kind"}:
                            raise BrowserError("Unexpected add-field parameters")
                        with database_lock:
                            add_database_field(files, args["path"], args["digest"], args["field"],
                                               args["kind"], file_in_use)
                        if file_saved is not None:
                            try:
                                file_saved(str(files.resolve(args["path"])))
                            except Exception:
                                pass
                        self._send(303, b"", extra={"Location": "/database?" + urlencode({"path": args["path"]})})
                        return
                    if not {"csrf", "path", "digest", "row"} <= set(args):
                        raise BrowserError("Missing database save fields")
                    values = {k[1:]: v for k, v in args.items() if k.startswith("v") and k[1:].isdigit()}
                    if set(args) != {"csrf", "path", "digest", "row"} | {"v" + k for k in values}:
                        raise BrowserError("Unexpected database save fields")
                    raw = args["row"]
                    if not raw.isascii() or not raw.isdigit() or len(raw) > 4:
                        raise BrowserError("Invalid database row")
                    with database_lock:
                        saved_row = save_database_row(files, args["path"], args["digest"], int(raw),
                                                       values, file_in_use)
                    if file_saved is not None:
                        try:
                            file_saved(str(files.resolve(args["path"])))
                        except Exception:
                            pass
                    self._send(303, b"", extra={"Location": "/database?" + urlencode({
                        "path": args["path"], "page": (saved_row - 1) // 25 + 1})})
                elif route=="/new-file":
                    if (set(args) - {"csrf", "path", "name", "back"}
                            or not {"csrf", "path", "name"} <= set(args)):
                        raise BrowserError("Unexpected new-file parameters")
                    created = files.create_file(args["path"], args["name"])
                    relative = files.relative(created)
                    back = escape(safe_listing_return(
                        files, return_to, files.relative(created.parent)), quote=True)
                    edit_url = link("/edit", relative)
                    if return_to:
                        edit_url += "&" + urlencode({"back": return_to})
                    desktop_form = ""
                    if open_in_editor is not None:
                        desktop_form = (
                            '<form action="/open-editor" method="post" accept-charset="utf-8">'
                            f'<input type="hidden" name="csrf" value="{escape(token, quote=True)}">'
                            f'<input type="hidden" name="path" value="{escape(relative, quote=True)}">'
                            f'<input type="hidden" name="back" value="{escape(return_to or "", quote=True)}">'
                            '<button type="submit">Open new file in ZEFM editor</button></form>')
                    self._send(201, page("New file created",
                        f'<h2>Created file: {escape(relative)}</h2>'
                        f'<p><a href="{escape(edit_url, quote=True)}">Quick edit new file</a> '
                        f'· <a href="{back}">Back to directory</a></p>'
                        + desktop_form))
                elif route=="/mkdir":
                    if set(args) - {"csrf", "path", "name", "back"} or not {"csrf", "path", "name"} <= set(args):
                        raise BrowserError("Unexpected create-directory parameters")
                    created = files.create_directory(args["path"], args["name"])
                    back = escape(safe_listing_return(files, return_to, files.relative(created.parent)), quote=True)
                    self._send(201, page("Folder created",
                        f'<h2>Created folder: {escape(created.name)}</h2>'
                        f'<p><a href="{back}">Back to directory</a></p>'))
                elif route=="/rename":
                    if set(args) - {"csrf", "path", "name", "back"} or not {"csrf", "path", "name"} <= set(args):
                        raise BrowserError("Unexpected rename parameters")
                    with note_lock:
                        renamed, count = rename_manager.rename(args["path"], args["name"])
                    directory = files.relative(renamed.parent)
                    back = escape(safe_listing_return(files, return_to, directory), quote=True)
                    self._send(200, page("File renamed",
                        f'<h2>Renamed to: {escape(renamed.name)}</h2>'
                        f'<p>{count} attached Notes retained under the new filename.</p>'
                        f'<p><a href="{back}">Back to original-style listing</a></p>'))
                elif route=="/extract-entry":
                    if (set(args) - {"csrf", "path", "member", "destination", "name"}
                            or not {"csrf", "path", "member", "destination", "name"} <= set(args)):
                        raise BrowserError("Unexpected archive extraction fields")
                    target = extract_entry(
                        files, args["path"], args["member"],
                        args["destination"], args["name"])
                    listing_url = escape(
                        link("/listing", files.relative(target.parent)), quote=True)
                    source_url = escape(link("/view", args["path"]), quote=True)
                    self._send(201, page("Archive entry extracted",
                        f'<h2>Extracted: {escape(files.relative(target))}</h2>'
                        '<p>One regular file extracted, without replacing any '
                        'existing file. The archive is unchanged.</p>'
                        f'<p><a href="{listing_url}">Open destination directory</a> · '
                        f'<a href="{source_url}">Back to archive listing</a></p>'))
                elif route=="/move":
                    if (set(args) - {"csrf", "path", "destination", "new_name", "back"}
                            or not {"csrf", "path", "destination"} <= set(args)):
                        raise BrowserError("Unexpected move parameters")
                    with note_lock:
                        moved, count = rename_manager.move(
                            args["path"], args["destination"], args.get("new_name"))
                    back = escape(safe_listing_return(
                        files, return_to, files.relative(moved.parent)), quote=True)
                    destination_link = escape(link("/listing", files.relative(moved.parent)), quote=True)
                    self._send(200, page("File moved",
                        f'<h2>Moved to: {escape(files.relative(moved))}</h2>'
                        f'<p>{count} attached Notes retained.</p>'
                        f'<p><a href="{back}">Return to previous listing</a> · '
                        f'<a href="{destination_link}">Open destination directory</a></p>'))
                elif route=="/delete":
                    if (set(args) - {"csrf", "path", "confirm", "back"}
                            or not {"csrf", "path", "confirm"} <= set(args)
                            or args["confirm"] != "trash"):
                        raise BrowserError("Trash confirmation required")
                    source = files.resolve(args["path"])
                    source_parent = files.relative(source.parent)
                    back = escape(safe_listing_return(files, return_to, source_parent),
                                  quote=True)
                    with note_lock:
                        item_id, count = trash_manager.trash(args["path"])
                    self._send(200, page("File moved to Trash",
                        f'<h2>Moved to Trash: {escape(args["path"])}</h2>'
                        f'<p>{count} attached Notes retained for restoration.</p>'
                        f'<p><a href="{back}">Return to directory</a> · '
                        '<a href="/trash">Open Trash and Restore</a></p>'))
                elif route=="/restore":
                    if set(args) != {"csrf", "id"}:
                        raise BrowserError("Unexpected Restore parameters")
                    with note_lock:
                        restored, count = trash_manager.restore(args["id"])
                    back = escape(link("/listing", files.relative(restored.parent)),
                                  quote=True)
                    self._send(200, page("File restored",
                        f'<h2>Restored: {escape(files.relative(restored))}</h2>'
                        f'<p>{count} attached Notes restored.</p>'
                        f'<p><a href="{back}">Open restored directory</a> · '
                        '<a href="/trash">Back to Trash</a></p>'))
                elif route=="/copy":
                    if (set(args) - {"csrf", "path", "name", "destination", "back"}
                            or not {"csrf", "path", "name"} <= set(args)):
                        raise BrowserError("Unexpected copy parameters")
                    copied = files.copy_file(
                        args["path"], args["name"], args.get("destination"))
                    source_parent = files.relative(files.resolve(args["path"]).parent)
                    back = escape(safe_listing_return(files, return_to, source_parent),
                                  quote=True)
                    target_url = escape(link("/listing", files.relative(copied.parent)), quote=True)
                    self._send(201, page("File copied",
                        f'<h2>Copied to: {escape(files.relative(copied))}</h2>'
                        f'<p><a href="{back}">Back to source directory</a> · '
                        f'<a href="{target_url}">Open destination directory</a></p>'))
                elif route=="/open-editor":
                    if open_in_editor is None:
                        raise BrowserError("Desktop editor integration unavailable", 404)
                    if set(args) - {"csrf", "path", "back"} or not {"csrf", "path"} <= set(args):
                        raise BrowserError("Unexpected editor-open parameters")
                    p=files.resolve(args["path"])
                    if not p.is_file():
                        raise BrowserError("File not found",404)
                    # Never touch Tk widgets from a background HTTP thread.
                    open_in_editor(str(p))
                    self._send(200,page("Open in ZEFM",
                        f'<h2>Sent to ZEFM: {escape(args["path"])}</h2>'
                        '<p>Return to the editor window. An already open buffer is reused.</p>'
                        f'<p><a href="{escape(safe_listing_return(files, return_to, files.relative(p.parent)),quote=True)}">Back to files</a></p>'))
                elif route=="/note-edit":
                    for key in ("path", "word", "digest", "content"):
                        if key not in args:
                            raise BrowserError("Missing form parameter")
                    p=files.resolve(args["path"])
                    if not p.is_file():
                        raise BrowserError("Not a file", 404)
                    word=args["word"].strip()
                    if not word or len(word)>500:
                        raise BrowserError("Enter a word or phrase (at most 500 characters)", 400)
                    if len(args["content"].encode("utf-8"))>MAX_EDIT_BYTES:
                        raise BrowserError("Note exceeds size limit",413)
                    with note_lock:
                        try:
                            store=WordNotes(notes_path)
                            old=store.get(str(p),word)
                            if note_version(old)!=args["digest"]:
                                raise BrowserError("Note changed elsewhere; reopen before saving",409)
                            store.put(str(p),word,args["content"],
                                      link=old["link"] if old else escape(word,quote=True))
                        except (OSError,ValueError) as exc:
                            raise BrowserError(f"Could not save note: {exc}",500) from exc
                    self._send(200,page("Note Saved",f'<h2>Saved note: {escape(word)}</h2>'
                           f'<p><a href="{escape(link("/notes",args["path"]) + ("&" + urlencode({"back": return_to}) if return_to else ""),quote=True)}">Back to Notes</a></p>'))
                else:
                    for key in ("path", "digest", "content"):
                        if key not in args:
                            raise BrowserError("Missing form parameter")
                    files.save_text(args["path"], args["content"], args["digest"])
                    # HTTP workers signal a queue only; Tk widgets are never
                    # accessed outside the desktop editor's main thread.
                    if file_saved is not None:
                        try:
                            file_saved(str(files.resolve(args["path"])))
                        except Exception:
                            # The file has already been saved successfully;
                            # a notification failure must not report Save failed.
                            pass
                    self._send(200, page("Saved", f"<h2>Saved: {escape(args['path'])}</h2>"
                               f'<p><a href="{escape(safe_listing_return(files, return_to, files.relative(files.resolve(args["path"]).parent)), quote=True)}">Back to directory</a></p>'
                               "<p>If this file is open in the desktop editor, reload it there before editing further.</p>"))
            except (BrowserError, UnicodeDecodeError) as exc:
                status = exc.status if isinstance(exc, BrowserError) else 400
                self._send(status, page("Save failed", f"<h2>{escape(str(exc))}</h2>"))
            except (OSError, ValueError) as exc:
                self._send(400, page("Save failed", f"<h2>{escape(str(exc))}</h2>"))
    return BrowserHandler


class BrowserServer:
    def __init__(self, root: str, port: int = 0, notes_path=None, open_in_editor=None, file_in_use=None, file_saved=None, calendar_path=None, *, lan_host=None, password_auth=None, tls=None):
        if lan_host is not None:
            from .lan_security import lan_address
            lan_host = lan_address(lan_host)
            if password_auth is None or tls is None:
                raise ValueError("LAN requires password authentication and TLS")
        elif password_auth is not None or tls is not None:
            raise ValueError("Use LAN mode for TLS/password options")
        self.lan_host = lan_host
        self.files = LocalFiles(root)
        self.token = secrets.token_urlsafe(32)
        server = ThreadingHTTPServer((lan_host or "127.0.0.1", port), make_handler(self.files, self.token,
                                                  lambda: server.server_address[1], notes_path, open_in_editor, file_in_use, file_saved, calendar_path,
                                                  lan_host=lan_host, password_auth=password_auth))
        if tls is not None:
            try:
                server.socket = tls.wrap_socket(server.socket, server_side=True)
            except BaseException:
                server.server_close()
                raise
        server.daemon_threads = True
        self.server = server
        self.thread = None

    @property
    def url(self) -> str:
        if self.lan_host is not None:
            return f"https://{self.lan_host}:{self.server.server_address[1]}/"
        return f"http://127.0.0.1:{self.server.server_address[1]}/"

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self.server.serve_forever, daemon=True, name="ZEFM local browser")
            self.thread.start()
        return self.url

    def close(self):
        if self.thread is not None:
            self.server.shutdown()
            self.thread.join(timeout=3)
            self.thread = None
        self.server.server_close()


def main():
    parser = argparse.ArgumentParser(description="ZEFM local browser/file manager")
    parser.add_argument("--root", default="~", help="directory to browse (defaults to home)")
    parser.add_argument("--port", type=int, default=0, help="loopback port (0 chooses an available port)")
    args = parser.parse_args()
    browser = BrowserServer(args.root, args.port)
    print(browser.start(), flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        browser.close()


if __name__ == "__main__":
    main()
