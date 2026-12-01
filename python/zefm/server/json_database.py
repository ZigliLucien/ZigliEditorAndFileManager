"""Small schema-defined JSON tables, editable one row at a time."""
from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import tempfile
import uuid
from html import escape
from pathlib import Path
from urllib.parse import urlencode

from .file_manager import BrowserError, MAX_EDIT_BYTES, _child_name

MAX_FIELDS = 20
MAX_ROWS = 1000
PAGE_SIZE = 25


def _encode(data):
    result = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if len(result.encode("utf-8")) > MAX_EDIT_BYTES:
        raise BrowserError("Database exceeds the browser editing limit", 413)
    return result


def _new_file(path, content):
    """Publish complete contents without overwriting an existing file."""
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".zefm-db-", delete=False) as handle:
            tmp = Path(handle.name)
            handle.write(content.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.link(tmp, path)
    except FileExistsError as exc:
        raise BrowserError("A file with that name already exists", 409) from exc
    except OSError as exc:
        raise BrowserError("Cannot create database or backup: " + str(exc), 403) from exc
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def create_database(files, directory, filename, fields_text, numeric_text, names_text, blank_rows):
    fields = [v.strip() for v in fields_text.split(",")]
    numbers = {v.strip() for v in numeric_text.split(",") if v.strip()}
    if (not fields or len(fields) > MAX_FIELDS or len(set(fields)) != len(fields)
            or any(not v or len(v) > 100 or any(ord(c) < 32 for c in v) for v in fields)
            or not numbers <= set(fields)):
        raise BrowserError("Enter unique, nonblank field names and valid numeric fields (maximum 20 fields)")
    names = [v.strip() for v in names_text.splitlines() if v.strip()]
    if names and fields[0] in numbers:
        raise BrowserError("The first field must be text when entering names")
    if not 0 <= blank_rows <= MAX_ROWS or len(names) + blank_rows > MAX_ROWS:
        raise BrowserError("At most 1000 records are supported")
    schema = {"zefm_table": 1, "fields": [
        {"name": v, "type": "number" if v in numbers else "string"} for v in fields]}
    rows = [dict.fromkeys(fields) for _ in range(len(names) + blank_rows)]
    for record, name in zip(rows, names):
        record[fields[0]] = name
    content = _encode({"schema": schema, "data": rows})
    parent = files.resolve(directory)
    if not parent.is_dir():
        raise BrowserError("Directory not found", 404)
    filename = _child_name(filename)
    if not filename.lower().endswith(".json"):
        filename = _child_name(filename + ".json")
    target = parent / filename
    _new_file(target, content)
    return files.relative(target)


def import_database(files, directory, filename, source_name, pasted, format_name,
                    header, fields_text, numeric_text):
    """Import scalar records into a NEW managed database; never change the source."""
    if bool(source_name.strip()) == bool(pasted.strip()):
        raise BrowserError("Choose a source filename OR paste records, not both")
    parent = files.resolve(directory)
    if not parent.is_dir():
        raise BrowserError("Directory not found", 404)
    if source_name.strip():
        source = parent / _child_name(source_name.strip())
        if source.is_symlink():
            raise BrowserError("Import requires a regular local file")
        pasted, _ = files.read_text(files.relative(source))
    if len(pasted.encode("utf-8")) > MAX_EDIT_BYTES:
        raise BrowserError("Import exceeds the browser editing limit", 413)
    pasted = pasted[1:] if pasted.startswith("\ufeff") else pasted
    fields = [v.strip() for v in fields_text.split(",")] if fields_text.strip() else []
    numbers = {v.strip() for v in numeric_text.split(",") if v.strip()}
    if header not in ("yes", "no"):
        raise BrowserError("Invalid header setting")
    if format_name == "json":
        if fields:
            raise BrowserError("JSON imports take their field names from the record objects")
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("Duplicate JSON field: " + key)
                result[key] = value
            return result
        try:
            records = json.loads(pasted, object_pairs_hook=unique_object)
        except ValueError as exc:
            raise BrowserError("Invalid JSON: " + str(exc)) from exc
        if not isinstance(records, list) or not records or any(not isinstance(v, dict) for v in records):
            raise BrowserError("JSON import requires a nonempty array of record objects")
        if len(records) > MAX_ROWS:
            raise BrowserError("At most 1000 records can be imported", 413)
        fields = list(dict.fromkeys(k for row in records for k in row))
    elif format_name in ("pipe", "csv", "tsv"):
        delimiter = {"pipe": "|", "csv": ",", "tsv": "\t"}[format_name]
        try:
            reader = csv.reader(io.StringIO(pasted, newline=""), delimiter=delimiter, strict=True)
            records = []
            for row in reader:
                if not row or (len(row) == 1 and not row[0].strip()):
                    continue
                if format_name == "pipe":
                    row = [v.strip() for v in row]
                records.append(row)
                if len(records) > MAX_ROWS + (header == "yes"):
                    raise BrowserError("At most 1000 records can be imported", 413)
        except csv.Error as exc:
            raise BrowserError("Invalid delimited records: " + str(exc)) from exc
        if header == "yes":
            if fields:
                raise BrowserError("Leave field names blank when using a header row")
            if not records:
                raise BrowserError("No header row found")
            fields = [v.strip() for v in records.pop(0)]
        if any(len(row) != len(fields) for row in records):
            raise BrowserError("Every record must have the same number of values as the field names")
    else:
        raise BrowserError("Unknown import format")
    if (not 1 <= len(fields) <= MAX_FIELDS or len(set(fields)) != len(fields)
            or any(not v.strip() or len(v) > 100 or any(ord(c) < 32 for c in v) for v in fields)
            or not numbers <= set(fields)):
        raise BrowserError("Enter unique, nonblank field names and valid numeric fields (maximum 20 fields)")
    schema = {"zefm_table": 1, "fields": [
        {"name": v, "type": "number" if v in numbers else "string"} for v in fields]}
    rows = []
    for i, record in enumerate(records, 1):
        if not isinstance(record, dict):
            record = dict(zip(fields, record))
        converted = {}
        for key in fields:
            value = record.get(key)
            if value is None:
                converted[key] = None
                continue
            if type(value) not in (str, int, float) or (type(value) is float and not math.isfinite(value)):
                raise BrowserError(f"Unsupported value in record {i}, field {key}: import scalar text or finite numbers only")
            try:
                converted[key] = _cell(str(value), "number" if key in numbers else "string")
            except BrowserError as exc:
                raise BrowserError(f"Record {i}, field {key}: {exc}") from exc
        rows.append(converted)
    content = _encode({"schema": schema, "data": rows})
    filename = _child_name(filename)
    if not filename.lower().endswith(".json"):
        filename = _child_name(filename + ".json")
    target = parent / filename
    _new_file(target, content)
    return files.relative(target)


def read_database(files, relative):
    if not relative.lower().endswith(".json") or (files.root / relative).is_symlink():
        raise BrowserError("Choose a ZEFM JSON database")
    content, digest = files.read_text(relative)
    try:
        data = json.loads(content)
        schema = data["schema"]
        fields = schema["fields"]
        rows = data["data"]
        if (set(data) != {"schema", "data"} or set(schema) != {"zefm_table", "fields"}
                or schema["zefm_table"] != 1 or not isinstance(fields, list)
                or not 1 <= len(fields) <= MAX_FIELDS or not isinstance(rows, list)
                or len(rows) > MAX_ROWS):
            raise ValueError()
        names = [f["name"] for f in fields]
        if (len(set(names)) != len(names) or any(set(f) != {"name", "type"} or
                not isinstance(f["name"], str) or not f["name"] or len(f["name"]) > 100 or
                f["type"] not in ("number", "string") for f in fields)):
            raise ValueError()
        for row in rows:
            if not isinstance(row, dict) or set(row) != set(names):
                raise ValueError()
            for f in fields:
                value = row[f["name"]]
                if value is not None and (
                    (f["type"] == "string" and not isinstance(value, str)) or
                    (f["type"] == "number" and
                     (type(value) not in (int, float) or
                      (isinstance(value, float) and not math.isfinite(value))))):
                    raise ValueError()
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise BrowserError("Not a valid ZEFM editable JSON database; use the read-only DataFrame for other JSON files", 415) from exc
    return data, content, digest


def _cell(raw, kind):
    if not raw.strip():
        return None
    if kind == "string":
        return raw
    if len(raw) > 100 or not re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", raw.strip()):
        raise BrowserError("Numeric fields require a number or a blank")
    value = json.loads(raw.strip())
    if isinstance(value, float) and not math.isfinite(value):
        raise BrowserError("Numeric fields require finite numbers")
    return value


def save_database_row(files, relative, digest, row, values, file_in_use=None):
    path = files.resolve(relative)
    if file_in_use is not None and file_in_use(path):
        raise BrowserError("Close this file in the desktop editor before changing the database", 409)
    data, original, current = read_database(files, relative)
    if current != digest:
        raise BrowserError("Database changed since opening; reload before saving", 409)
    fields = data["schema"]["fields"]
    rows = data["data"]
    if row == 0:
        if values or len(rows) >= MAX_ROWS:
            raise BrowserError("Cannot add another row")
        rows.append({f["name"]: None for f in fields})
    elif 1 <= row <= len(rows) and set(values) == {str(i) for i in range(len(fields))}:
        rows[row - 1] = {f["name"]: _cell(values[str(i)], f["type"]) for i, f in enumerate(fields)}
    else:
        raise BrowserError("Invalid row or field selection")
    content = _encode(data)
    if content != original:
        # One private, uniquely named backup per successful edit attempt.
        backup = path.with_name(path.name + ".backup-" + uuid.uuid4().hex[:12] + ".bak")
        _new_file(backup, original)
        files.save_text(relative, content, digest)
    return len(rows) if row == 0 else row


def add_database_field(files, relative, digest, name, kind, file_in_use=None):
    """Append a blank field to every record, with the same protection as row saves."""
    path = files.resolve(relative)
    if file_in_use is not None and file_in_use(path):
        raise BrowserError("Close this file in the desktop editor before changing the database", 409)
    data, original, current = read_database(files, relative)
    if current != digest:
        raise BrowserError("Database changed since opening; reload before saving", 409)
    fields = data["schema"]["fields"]
    name = name.strip()
    if (not name or len(name) > 100 or any(ord(c) < 32 for c in name)
            or kind not in ("string", "number") or name in {f["name"] for f in fields}
            or len(fields) >= MAX_FIELDS):
        raise BrowserError("Enter a new unique field name and valid type (maximum 20 fields)")
    fields.append({"name": name, "type": kind})
    for row in data["data"]:
        row[name] = None
    content = _encode(data)
    backup = path.with_name(path.name + ".backup-" + uuid.uuid4().hex[:12] + ".bak")
    _new_file(backup, original)
    files.save_text(relative, content, digest)


def _delete_selection(expression, count):
    """Parse one-based row numbers and inclusive ranges, with no guessing."""
    if not isinstance(expression, str) or len(expression) > 6000:
        raise BrowserError("Invalid row list")
    selected = set()
    for token in re.split(r"[,\s]+", expression.strip()):
        if not token:
            continue
        if not re.fullmatch(r"[1-9][0-9]{0,3}(?:-[1-9][0-9]{0,3})?", token):
            raise BrowserError("Invalid row number or range: " + token)
        ends = token.split("-")
        first, last = int(ends[0]), int(ends[-1])
        if not 1 <= first <= last <= count:
            raise BrowserError("Row selection outside the database: " + token)
        selected.update(range(first, last + 1))
    if not selected:
        raise BrowserError("Enter at least one row number to delete")
    return sorted(selected)


def delete_database_rows(files, relative, digest, expression, file_in_use=None):
    """Permanently remove explicitly selected records after confirmation."""
    path = files.resolve(relative)
    if file_in_use is not None and file_in_use(path):
        raise BrowserError("Close this file in the desktop editor before changing the database", 409)
    data, original, current = read_database(files, relative)
    if current != digest:
        raise BrowserError("Database changed since opening; review the selection again", 409)
    selected = _delete_selection(expression, len(data["data"]))
    excluded = set(selected)
    data["data"] = [record for i, record in enumerate(data["data"], 1) if i not in excluded]
    content = _encode(data)
    backup = path.with_name(path.name + ".backup-" + uuid.uuid4().hex[:12] + ".bak")
    _new_file(backup, original)
    files.save_text(relative, content, digest)
    return len(selected), files.relative(backup)


def delete_preview(files, relative, digest, expression, token):
    """Display the actual records affected before accepting a destructive POST."""
    data, _, current = read_database(files, relative)
    if current != digest:
        raise BrowserError("Database changed since opening; review the selection again", 409)
    fields, rows = data["schema"]["fields"], data["data"]
    selected = _delete_selection(expression, len(rows))
    headings = '<tr><th>Source row</th>' + ''.join('<th>' + _e(f["name"]) + '</th>' for f in fields) + '</tr>'
    table = []
    for i in selected:
        cells = ''.join('<td style="white-space:pre-wrap;overflow-wrap:anywhere">' +
                        _e("" if rows[i - 1][f["name"]] is None else rows[i - 1][f["name"]]) +
                        '</td>' for f in fields)
        table.append('<tr><th>' + str(i) + '</th>' + cells + '</tr>')
    return ('<h2>Confirm deletion — ' + _e(relative) + '</h2>'
            '<p><strong>' + str(len(selected)) + ' of ' + str(len(rows)) +
            ' records will be removed permanently from the database.</strong> '
            'A backup of the original file will be created before deletion.</p>' +
            ('<p>All records are selected. The empty database will retain its field definitions.</p>'
             if len(selected) == len(rows) else '') +
            '<div style="overflow-x:auto"><table border="1" cellpadding="4">' +
            headings + ''.join(table) + '</table></div>'
            '<form method="post" action="/database">' +
            _hidden("csrf", token) + _hidden("path", relative) + _hidden("digest", digest) +
            _hidden("action", "delete_rows") + _hidden("rows", ",".join(map(str, selected))) +
            '<p><button type="submit" name="confirm" value="yes">Confirm permanent deletion</button> '
            '<a href="' + _url("/database", path=relative) + '">Cancel</a></p></form>')


def _e(value):
    return escape(str(value), quote=True)


def _hidden(name, value):
    return '<input type="hidden" name="' + _e(name) + '" value="' + _e(value) + '">'


def _url(route, **params):
    return _e(route + "?" + urlencode(params))


def new_database_page(directory, token):
    return ('<h2>New JSON database</h2><form method="post" action="/new-database" accept-charset="utf-8">' +
            _hidden("path", directory) + _hidden("csrf", token) +
            '<p><label>Filename <input name="name" value="grades.json" required></label></p>'
            '<p><label>Field names (comma separated)<br><input name="fields" style="width:95%" '
            'value="Name, Exam 1, Exam 2, Final, Grade" required></label></p>'
            '<p><label>Numeric fields (comma separated)<br><input name="numeric" style="width:95%" '
            'value="Exam 1, Exam 2, Final"></label></p>'
            '<p><label>Names or first-column values (one per line, optional)<br>'
            '<textarea name="names" style="min-height:8rem"></textarea></label></p>'
            '<p><label>Additional blank rows <input name="blanks" type="number" min="0" max="1000" value="5"></label></p>'
            '<button type="submit">Create database</button></form><hr>'
            '<h2>Import existing records</h2>'
            '<form method="post" action="/new-database" accept-charset="utf-8">' +
            _hidden("path", directory) + _hidden("csrf", token) + _hidden("action", "import") +
            '<p><label>New filename <input name="name" value="addresses.json" required></label></p>'
            '<p><label>Source filename in this directory <input name="source" placeholder="addresses.txt"></label> '
            '<small>Or paste records below.</small></p>'
            '<p><label>Format <select name="import_format"><option value="pipe">Pipe separated (|)</option>'
            '<option value="csv">CSV</option><option value="tsv">Tab separated</option>'
            '<option value="json">JSON record array</option></select></label> '
            '<label>First row is a header <select name="header"><option value="no">No</option>'
            '<option value="yes">Yes</option></select></label></p>'
            '<p><label>Field names (for delimited records without headers)<br>'
            '<input name="fields" style="width:95%" placeholder="Name, Address, Telephone, Category"></label></p>'
            '<p><label>Numeric fields (optional, comma separated)<br><input name="numeric" style="width:95%"></label></p>'
            '<p><label>Paste records<br><textarea name="records" style="min-height:10rem" '
            'placeholder="Name | Address | Telephone | Category"></textarea></label></p>'
            '<p><small>All fields are text unless explicitly numeric. JSON field names come from the records. '
            'Blank values become null. Nested JSON objects, arrays and booleans are not supported. '
            'The original file is unchanged; a new filename is required.</small></p>'
            '<button type="submit">Import into new database</button></form>'
            '<p><a href="' + _url("/listing", path=directory) + '">Back to directory</a></p>')


def database_page(files, relative, token, page=1):
    data, _, digest = read_database(files, relative)
    fields, rows = data["schema"]["fields"], data["data"]
    pages = max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(1, min(page, pages))
    start = (page - 1) * PAGE_SIZE
    base = _hidden("csrf", token) + _hidden("path", relative) + _hidden("digest", digest)
    forms = []
    table = ['<tr><th>Row</th>' + ''.join('<th>' + _e(f["name"]) + '</th>' for f in fields) + '<th></th></tr>']
    for i, row in enumerate(rows[start:start + PAGE_SIZE], start + 1):
        form_id = "db-row-" + str(i)
        forms.append('<form id="' + form_id + '" method="post" action="/database">' +
                     base + _hidden("row", i) + '</form>')
        cells = []
        for j, f in enumerate(fields):
            value = row[f["name"]]
            attrs = (' form="' + form_id + '" name="v' + str(j) +
                     '" aria-label="' + _e(f["name"] + " row " + str(i)) +
                     '" style="width:100%;min-width:7em;box-sizing:border-box;min-height:0"')
            raw = _e("" if value is None else value)
            if f["type"] == "number":
                cells.append('<td><input' + attrs + ' value="' + raw + '" inputmode="decimal"></td>')
            else:
                cells.append('<td><textarea' + attrs + ' rows="2">\n' + raw + '</textarea></td>')
        table.append('<tr><th>' + str(i) + '</th>' + ''.join(cells) +
                     '<td><button form="' + form_id + '" type="submit">Save</button></td></tr>')
    nav = ('<p>' + ('<a href="' + _url("/database", path=relative, page=page-1) + '">Previous</a> · ' if page > 1 else '') +
           'Page ' + str(page) + ' of ' + str(pages) +
           (' · <a href="' + _url("/database", path=relative, page=page+1) + '">Next</a>' if page < pages else '') + '</p>')
    return ('<h2>' + _e(relative) + ' — Edit JSON database</h2>'
            '<p><a href="' + _url("/view", path=relative, format="pandas") + '">DataFrame view</a> · '
            '<a href="' + _url("/listing", path=files.relative(files.resolve(relative).parent)) + '">Directory</a></p>'
            '<p>Save each edited row before moving to another row or page. Blank cells are JSON null. '
            'Numeric columns accept numbers; a backup is made before each change.</p>' + nav +
            ''.join(forms) + '<div style="overflow-x:auto"><table border="1" cellpadding="4">' +
            ''.join(table) + '</table></div>' + nav +
            '<form method="post" action="/database">' + base + _hidden("row", 0) +
            '<button type="submit">Add blank row</button></form>' +
            '<form method="post" action="/database">' + base +
            '<input type="hidden" name="action" value="add_field">' +
            '<p><label>New field <input name="field" required maxlength="100" placeholder="Christmas cards 2026"></label> '
            '<label>Type <select name="kind"><option value="string">Text</option><option value="number">Number</option></select></label> '
            '<button type="submit">Add field</button></p>'
            '<small>The new field starts blank in every record. Save any pending row edits before adding it.</small></form>' +
            '<hr><h3>Delete records</h3><form method="post" action="/database">' + base +
            _hidden("action", "preview_delete") +
            '<p><label>Source rows <input name="rows" required maxlength="6000" placeholder="13,21,45 or 13-18"></label> '
            '<button type="submit">Review deletion</button></p>'
            '<small>Use the row numbers in this editor. Save pending changes first. '
            'Records are not removed until you confirm the review page. A backup is retained.</small></form>')
