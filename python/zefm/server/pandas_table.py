"""Read-only, paginated pandas data browser for local CSV/TSV files."""
from __future__ import annotations

from html import escape
from pathlib import PurePosixPath
from urllib.parse import urlencode, urlsplit, quote
import math
from decimal import Decimal, localcontext
import re
import json

DATAFRAME_EXTENSIONS = frozenset({".csv", ".tsv", ".json", ".jsonl", ".ndjson", ".bib"})
JSON_EXTENSIONS = frozenset({".json", ".jsonl", ".ndjson"})

from .delimited_preview import MAX_CSV_COLUMNS, MAX_CSV_CELL
from .file_manager import BrowserError

PAGE_SIZES = (25, 50, 100, 250)
MAX_DATA_BYTES = 32 * 1024 * 1024
MAX_DATA_ROWS = 100_000
MAX_HIDDEN_ROWS = 500
MAX_DATA_CELLS = 2_000_000


def _column_letter(index):
    """Zero-based index to spreadsheet column label (A, Z, AA, ...)."""
    label = ""
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        label = chr(65 + remainder) + label
    return label


def _selection_list(expression, lookup, limit):
    """Resolve comma/space separated labels, including inclusive ranges."""
    if len(expression) > 4000:
        raise ValueError("Selection is too long")
    tokens = re.split(r"[,\s]+", expression.strip().upper())
    values = set()
    for token in tokens:
        if not token:
            continue
        parts = token.split("-")
        if len(parts) > 2 or any(part not in lookup for part in parts):
            raise ValueError("Unknown selection: " + token)
        first, last = lookup[parts[0]], lookup[parts[-1]]
        if last < first or last - first + 1 > limit:
            raise ValueError("Invalid or oversized range: " + token)
        values.update(range(first, last + 1))
        if len(values) > limit:
            raise ValueError("Too many selected items (limit " + str(limit) + ")")
    if not values:
        raise ValueError("Select at least one item")
    return values


def _check_shape(rows, columns):
    if rows > MAX_DATA_ROWS or rows * max(1, columns) > MAX_DATA_CELLS:
        raise BrowserError("DataFrame exceeds 100,000 rows or 2,000,000 cells", 413)


def _select_json_records(data, expression):
    from ..editor.json_tools import parse_simple_path
    if len(expression) > 512:
        raise ValueError("JSON record path is too long")
    for part in parse_simple_path(expression):
        if isinstance(part, int):
            if not isinstance(data, list) or part >= len(data):
                raise ValueError("JSON record path not found: " + expression)
        elif not isinstance(data, dict) or part not in data:
            raise ValueError("JSON record path not found: " + expression)
        data = data[part]
    return data


def json_record_path_form(relative, expression=""):
    """Independent form: changing the collection resets table-specific options."""
    return ('<form method="get" action="/view" accept-charset="utf-8">'
            '<input type="hidden" name="format" value="pandas">'
            '<input type="hidden" name="path" value="' + escape(relative, quote=True) + '">'
            '<label>JSON record path <input name="record_path" maxlength="512" size="32" value="' +
            escape(expression or ".", quote=True) + '"></label> '
            '<button type="submit">Open collection</button> '
            '<small>Simple jq path, e.g. .feed.entry; . selects the root.</small></form>')


def _read_json_records(path, pd, limit, record_path=""):
    """Accept records and indexed records; retain nested values and native scalars."""
    def invalid_constant(value):
        raise ValueError("Nonstandard JSON constant: " + value)
    def decode(line):
        return json.loads(line, parse_constant=invalid_constant)
    index_field = None
    schema_columns = []
    managed_database = False
    if path.suffix.casefold() == ".json":
        data = decode(path.read_text(encoding="utf-8-sig"))
        if record_path:
            data = _select_json_records(data, record_path)
        if isinstance(data, dict) and "schema" in data and "data" in data:
            schema = data["schema"]
            if not record_path and isinstance(schema, dict) and schema.get("zefm_table") == 1:
                fields = schema.get("fields")
                if isinstance(fields, list) and all(isinstance(f, dict) and isinstance(f.get("name"), str) for f in fields):
                    schema_columns = list(dict.fromkeys(f["name"] for f in fields))
                    managed_database = bool(schema_columns)
            data = data["data"]
        if isinstance(data, dict) and all(isinstance(v, dict) for v in data.values()):
            # Interpret object-of-objects as pandas orient="index".
            # Keep the original keys as an ordinary, exportable column.
            fields = {key for record in data.values() for key in record}
            index_field = "index"
            while index_field in fields:
                index_field = "_" + index_field
            from itertools import islice
            items = data.items() if limit is None else islice(data.items(), limit)
            records = [{index_field: key, **record} for key, record in items]
        elif isinstance(data, list):
            records = data if limit is None else data[:limit]
        else:
            raise ValueError("Expected a JSON array, indexed records, or pandas table data")
    else:
        records = []
        with path.open(encoding="utf-8-sig") as stream:
            for line_no, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    records.append(decode(line))
                except ValueError as exc:
                    raise ValueError(f"Invalid JSONL at line {line_no}: {exc}") from exc
                if limit is not None and len(records) >= limit:
                    break
    if any(not isinstance(record, dict) for record in records):
        raise ValueError("Every record must be a JSON object")
    columns = list(dict.fromkeys(schema_columns + [key for record in records for key in record]))
    if len(columns) > MAX_CSV_COLUMNS:
        raise ValueError("Too many columns")
    _check_shape(len(records), len(columns))
    # Object dtype avoids converting integer identifiers or nulls to floats.
    frame = pd.DataFrame([[record.get(key) for key in columns] for record in records],
                         columns=columns, dtype=object)
    if managed_database:
        frame.attrs["zefm_managed_database"] = True
    if index_field is not None:
        frame.attrs["zefm_index_field"] = index_field
    return frame


def _bib_module():
    try:
        import bibtexparser
        from bibtexparser.bparser import BibTexParser
        from bibtexparser.bwriter import BibTexWriter
        from bibtexparser.bibdatabase import BibDatabase
    except ImportError as exc:
        raise BrowserError("BibTeX requires bibtexparser 1.x: install bibtexparser>=1.4,<2", 501) from exc
    return bibtexparser, BibTexParser, BibTexWriter, BibDatabase


def _read_bib_records(path, pd):
    module, parser_class, _, _ = _bib_module()
    parser = parser_class(ignore_nonstandard_types=False, homogenize_fields=False,
                          interpolate_strings=False, common_strings=True)
    try:
        database = module.loads(path.read_text(encoding="utf-8-sig"), parser=parser)
    except Exception as exc:
        raise BrowserError("Invalid BibTeX: " + str(exc), 415) from exc
    from bibtexparser.bibdatabase import BibDataString, BibDataStringExpression
    unresolved = set()

    def expand(value, active=frozenset()):
        if isinstance(value, BibDataStringExpression):
            return "".join(expand(part, active) for part in value.expr)
        if isinstance(value, BibDataString):
            name = value.name
            if name in active or name not in database.strings:
                unresolved.add(name)
                return name
            return expand(database.strings[name], active | {name})
        return str(value)

    records = [{key: expand(value) for key, value in entry.items()}
               for entry in database.entries]
    columns = ["ID", "ENTRYTYPE"]
    columns += [key for key in dict.fromkeys(k for row in records for k in row)
                if key not in columns]
    if len(columns) > MAX_CSV_COLUMNS:
        raise BrowserError("Too many BibTeX fields", 413)
    _check_shape(len(records), len(columns))
    frame = pd.DataFrame([[record.get(k) for k in columns] for record in records],
                         columns=columns, dtype=object)
    frame.attrs["unresolved_bib_strings"] = sorted(unresolved)
    return frame


def _bib_export(frame):
    _, _, writer_class, database_class = _bib_module()
    database = database_class()
    database.entries = [{k: str(v) for k, v in row.items() if v is not None}
                        for row in frame.to_dict(orient="records")]
    writer = writer_class()
    writer.order_entries_by = None
    return writer.write(database)


def _display(value):
    if value is None:
        return ""
    if isinstance(value, (dict, list, bool)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


_URL = re.compile(r"""https?://[^\s<>"'\\]+""", re.IGNORECASE)


def _linked_text(text):
    """Escape all content; link only explicit HTTP(S) URLs."""
    pieces = []
    offset = 0
    for match in _URL.finditer(text):
        url = match.group().rstrip(".,;:!?")
        for left, right in (("(", ")"), ("[", "]"), ("{", "}")):
            while url.endswith(right) and url.count(right) > url.count(left):
                url = url[:-1]
        try:
            parsed = urlsplit(url)
            valid = parsed.scheme.lower() in ("http", "https") and bool(parsed.hostname)
        except ValueError:
            valid = False
        if not valid:
            continue
        pieces.append(escape(text[offset:match.start()]))
        safe = escape(url, quote=True)
        pieces.append('<a href="' + safe + '" target="_blank" rel="noopener noreferrer">' + safe + '</a>')
        offset = match.start() + len(url)
    pieces.append(escape(text[offset:]))
    return "".join(pieces)


def _linked_cell(value):
    """Render nested JSON recursively so URL boundaries remain intact."""
    if isinstance(value, list):
        return "[" + ", ".join(_linked_cell(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(
            escape(json.dumps(key, ensure_ascii=False)) + ": " + _linked_cell(item)
            for key, item in value.items()) + "}"
    if isinstance(value, str):
        return _linked_text(value)
    return escape(_display(value))


def _preview_cell(column, value, record=None):
    text = _display(value)
    if len(text) > MAX_CSV_CELL:
        return escape(text[:MAX_CSV_CELL]) + ' <em>[preview shortened; full value in export]</em>'
    if record is not None:
        return _bibliography_cell(column, value, record)
    return _linked_cell(value)


def _bibliography_cell(column, value, record):
    if isinstance(value, str):
        raw = value.strip()
        target = None
        if column.casefold() == "doi" and re.fullmatch(r"10\.\d{4,9}/[^\s<>]+", raw):
            target = "https://doi.org/" + quote(raw, safe="/")
        elif column.casefold() == "eprint":
            archive = str(record.get("archiveprefix") or record.get("archivePrefix") or "").casefold()
            if archive == "arxiv" or raw.lower().startswith("arxiv:"):
                identifier = re.sub(r"^arxiv:\s*", "", raw, flags=re.I)
                if re.fullmatch(r"(?:\d{4}\.\d{4,5}|[a-zA-Z.-]+/\d{7})(?:v\d+)?", identifier):
                    target = "https://arxiv.org/abs/" + quote(identifier, safe="/")
        if target:
            return '<a href="' + escape(target, quote=True) + '" target="_blank" rel="noopener noreferrer">' + escape(value) + '</a>'
    return _linked_cell(value)


# Bounded process-local LRU. Only parsed, validated source frames are cached;
# callers must not modify them in place.
from collections import OrderedDict
from threading import RLock

_CACHE = OrderedDict()
_CACHE_LOCK = RLock()
CACHE_MAX_FILES = 8
CACHE_MAX_CELLS = MAX_DATA_CELLS
CACHE_MAX_BYTES = 128 * 1024 * 1024


def _signature(path):
    stat = path.stat()
    return (stat.st_dev, stat.st_ino, stat.st_size,
            stat.st_mtime_ns, stat.st_ctime_ns)


def _read_frame(path, pd, full, record_path=""):
    suffix = path.suffix.casefold()
    if suffix == ".bib":
        frame = _read_bib_records(path, pd)
    elif suffix in JSON_EXTENSIONS:
        frame = _read_json_records(path, pd, MAX_DATA_ROWS + 1, record_path)
    else:
        frame = pd.read_csv(
            path, sep="\t" if suffix == ".tsv" else ",",
            encoding="utf-8-sig", dtype=str, keep_default_na=False,
            nrows=MAX_DATA_ROWS + 1, on_bad_lines="error")
    _check_shape(*frame.shape)
    if frame.shape[1] > MAX_CSV_COLUMNS:
        raise BrowserError("Delimited file has too many columns", 413)
    return frame


def _cached_frame(path, pd, full=False, record_path=""):
    # All supported sources now use one complete, bounded frame for every view.
    full = True
    with _CACHE_LOCK:
        signature = _signature(path)
        if signature[2] > MAX_DATA_BYTES:
            raise BrowserError("Data file exceeds 32 MiB size limit", 413)
        for key in list(_CACHE):
            if key[0] == path and key[1] != signature:
                del _CACHE[key]
        key = (path, signature, full, record_path)
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return _CACHE[key][0]
        frame = _read_frame(path, pd, full, record_path)
        if _signature(path) != signature:
            raise BrowserError("Data file changed while reading; retry", 409)
        cells = frame.shape[0] * max(1, frame.shape[1])
        # Estimate object storage, including nested JSON's serialized contents.
        size = int(frame.memory_usage(index=True, deep=True).sum())
        size += sum(len(_display(v).encode("utf-8"))
                    for row in frame.itertuples(index=False, name=None)
                    for v in row if isinstance(v, (dict, list)))
        if cells <= CACHE_MAX_CELLS and size <= CACHE_MAX_BYTES:
            while _CACHE and (len(_CACHE) >= CACHE_MAX_FILES
                              or sum(v[1] for v in _CACHE.values()) + size > CACHE_MAX_BYTES
                              or sum(v[2] for v in _CACHE.values()) + cells > CACHE_MAX_CELLS):
                _CACHE.popitem(last=False)
            _CACHE[key] = (frame, size, cells)
        return frame


STATISTICS = {"sum": "Total", "mean": "Mean", "count": "Count",
              "min": "Minimum", "max": "Maximum", "median": "Median",
              "std": "Sample standard deviation"}


def _column_statistics(frame, selected, stat="sum"):
    """Numeric statistics on nonblank fields; count also accepts text."""
    results = {}
    label = STATISTICS[stat]
    for column in selected:
        numbers = []
        used = 0
        with localcontext() as ctx:
            ctx.prec = 512
            for index, value in frame[column].items():
                if value is None or (isinstance(value, str) and not value.strip()):
                    continue
                used += 1
                if stat == "count":
                    continue
                raw = _display(value).strip()
                if (len(raw) > 100 or not re.fullmatch(
                        r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d{1,3})?", raw)):
                    raise BrowserError(f"Cannot calculate {label.lower()} for {column}: nonnumeric value at source row {index + 1}")
                number = Decimal(raw)
                if not number.is_finite() or abs(number.as_tuple().exponent) > 200 or abs(number.adjusted()) > 200:
                    raise BrowserError(f"Cannot calculate {label.lower()} for {column}: number out of range at source row {index + 1}")
                numbers.append(number)
            if stat == "count":
                result = Decimal(used)
            elif not used or (stat == "std" and used < 2):
                results[column] = ""
                continue
            elif stat == "sum":
                result = sum(numbers, Decimal(0))
            elif stat == "min":
                result = min(numbers)
            elif stat == "max":
                result = max(numbers)
            elif stat == "median":
                numbers.sort()
                middle = used // 2
                result = numbers[middle] if used % 2 else (numbers[middle - 1] + numbers[middle]) / 2
            else:
                mean = sum(numbers, Decimal(0)) / used
                result = mean if stat == "mean" else (
                    sum(((n - mean) ** 2 for n in numbers), Decimal(0)) / (used - 1)).sqrt()
                # Avoid printing hundreds of digits for nonterminating results.
                with localcontext() as rounded:
                    rounded.prec = 16
                    result = (+result).normalize()
        results[column] = format(result, "f")
    return results


def _row_statistics(frame, selected, operation, missing):
    """Calculate across explicit source columns, without changing the frame."""
    results = {}
    for row in frame[selected].itertuples(index=True, name=None):
        index, values = row[0], row[1:]
        numbers = []
        with localcontext() as ctx:
            ctx.prec = 512
            for column, value in zip(selected, values):
                if value is None or (isinstance(value, str) and not value.strip()):
                    continue
                raw = _display(value).strip()
                if (len(raw) > 100 or not re.fullmatch(
                        r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d{1,3})?", raw)):
                    raise BrowserError(f"Row calculation: nonnumeric value in {column} at source row {index + 1}")
                number = Decimal(raw)
                if not number.is_finite() or abs(number.as_tuple().exponent) > 200 or abs(number.adjusted()) > 200:
                    raise BrowserError(f"Row calculation: number out of range in {column} at source row {index + 1}")
                numbers.append(number)
            if not numbers or (missing == "complete" and len(numbers) != len(selected)):
                results[index] = [None] * (2 if operation == "both" else 1)
                continue
            total = sum(numbers, Decimal(0))
            with localcontext() as rounded:
                rounded.prec = 16
                mean = (total / len(numbers)).normalize()
            values = {"sum": format(total, "f"), "mean": format(mean, "f")}
            results[index] = [values[k] for k in (("sum", "mean") if operation == "both" else (operation,))]
    return results


def _column_totals(frame, selected):
    return _column_statistics(frame, selected, "sum")


def _calendar_key(value, period):
    """Accept ISO dates/timestamps, partial ISO dates and XML text wrappers."""
    from datetime import date
    if isinstance(value, dict):
        # XML-to-JSON converters commonly wrap element text with attributes.
        text_keys = [key for key in ("#text", "$t", "_text", "text", "$") if key in value]
        if len(text_keys) != 1:
            raise ValueError("Expected a date value")
        value = value[text_keys[0]]
    if isinstance(value, list) and len(value) == 1:
        return _calendar_key(value[0], period)
    raw = _display(value).strip()
    if re.fullmatch(r"\d{4}", raw) and period == "year":
        return date(int(raw), 1, 1).isoformat()[:4]
    if re.fullmatch(r"\d{4}-\d{2}", raw):
        day = date.fromisoformat(raw + "-01")
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[T ].+)?", raw):
        day = date.fromisoformat(raw[:10])
    else:
        raise ValueError("Expected an ISO date")
    return day.isoformat()[:7 if period == "month" else 4]


def _group_key(value, index, group, period):
    """Shared exact key for summaries and drill-down."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if period != "value":
        try:
            return _calendar_key(value, period)
        except ValueError as exc:
            sample = _display(value)[:150]
            raise BrowserError(f"Cannot group {group} by {period}: source row {index + 1} "
                               f"has date value {sample!r}. Expected ISO date"
                               + (" or four-digit year." if period == "year" else " or YYYY-MM.")) from exc
    if isinstance(value, (str, int, float, bool)):
        return (type(value).__name__, value)
    raise BrowserError(f"Grouping requires scalar values in {group} at source row {index + 1}")


def _group_token(group, period, key):
    # Fixed-size key digest avoids huge URLs for long category values.
    from hashlib import sha256
    digest = sha256(json.dumps(key, ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()
    return json.dumps([group, period, digest], ensure_ascii=True, separators=(",", ":"))


def _group_buckets(frame, group, period):
    buckets = {}
    for index, value in frame[group].items():
        key = _group_key(value, index, group, period)
        # Normalize signed floating-point zero, since both zeros compare equal.
        if isinstance(key, tuple) and key[0] == "float" and key[1] == 0:
            key = ("float", 0.0)
        buckets.setdefault(key, []).append(index)
    return buckets


def _group_statistics(frame, pd, group, period, selected, stat, buckets=None):
    """Aggregate matching rows by scalar value or ISO calendar month/year."""
    if buckets is None:
        buckets = _group_buckets(frame, group, period)
    group_label = group
    if group_label in selected:
        group_label += " (group)"
        while group_label in selected:
            group_label += "_"
    count_label = "Records"
    while count_label in selected or count_label == group_label:
        count_label += "_"
    records = []
    for key, indices in buckets.items():
        value = key[1] if isinstance(key, tuple) else key
        records.append({group_label: value, count_label: len(indices),
                        **_column_statistics(frame.loc[indices], selected, stat)})
    records.sort(key=lambda row: (row[group_label] is None, _display(row[group_label]).casefold()))
    return pd.DataFrame(records, columns=[group_label, count_label] + selected, dtype=object)


def _transpose_frame(frame, pd):
    """Rotate a complete source table, preserving both axes as data."""
    if len(frame) + 1 > MAX_CSV_COLUMNS:
        raise BrowserError("Transpose requires at most " + str(MAX_CSV_COLUMNS - 1) +
                           " source rows; the result would have too many columns", 413)
    index_field = frame.attrs.get("zefm_index_field")
    if index_field is not None and index_field in frame.columns:
        labels = [str(v) for v in frame[index_field]]
        values = frame.drop(columns=[index_field])
    else:
        labels = [str(i + 1) for i in range(len(frame))]
        values = frame
    field = "field"
    while field in labels:
        field = "_" + field
    rotated = values.T.copy()
    rotated.columns = labels
    rotated.insert(0, field, [str(c) for c in values.columns])
    return rotated.reset_index(drop=True)


def dataframe_preview(files, relative, sort="", descending=False, contains="",
                      column="", sort_type="text", page=1, page_size=50, export="", total1="", total2="", total3="", transpose=False, hidden="", row_number=0, record_path="", stat="sum", group="", period="value", show_calculation_errors=False, drill="", detail=0, visible_columns=None, hidden_rows="", row_revision="", picked_rows=None, keep_rows="", selection_columns="", selection_rows="", selection_mode="keep", row_calc="", row_operation="both", row_missing="available", print_layout="", print_title="", label_start=1, label_x=0, label_y=0):
    if export not in ("", "json", "jsonl", "markdown", "csv", "html", "bib"):
        raise BrowserError("Unknown DataFrame export format")
    if print_layout not in ("", "table", "list", "avery5160") or len(print_title) > 200 or not 1 <= label_start <= 30:
        raise BrowserError("Invalid print options")
    if any(type(v) is not int or not -5 <= v <= 5 for v in (label_x, label_y)):
        raise BrowserError("Label offsets must be whole millimeters from -5 to 5")
    if print_layout and (export or detail):
        raise BrowserError("Print preview requires the DataFrame record view")
    if detail < 0 or (detail and export not in ("", "json")):
        raise BrowserError("Invalid record detail options")
    if row_operation not in ("sum", "mean", "both") or row_missing not in ("available", "complete"):
        raise BrowserError("Invalid row calculation settings")
    if stat not in STATISTICS or period not in ("value", "month", "year"):
        raise BrowserError("Unknown statistical operation or grouping period")
    if row_calc.strip() and export == "bib":
        raise BrowserError("Row calculations cannot be exported as BibTeX")
    if group and export == "bib":
        raise BrowserError("Grouped statistics cannot be exported as BibTeX")
    path = files.resolve(relative)
    if not path.is_file() or path.suffix.casefold() not in DATAFRAME_EXTENSIONS:
        raise BrowserError("Data file not found", 404)
    if path.stat().st_size > MAX_DATA_BYTES:
        raise BrowserError("Data file exceeds 32 MiB size limit", 413)
    if len(contains) > 200:
        raise BrowserError("Filter is too long")
    if sort_type not in ("text", "number") or page < 1 or page_size not in PAGE_SIZES or row_number < 0:
        raise BrowserError("Invalid table display options")
    try:
        import pandas as pd
    except ImportError as exc:
        raise BrowserError("Pandas is not installed; install it to use the DataFrame view", 501) from exc
    record_path = record_path.strip()
    if record_path == ".":
        record_path = ""
    if record_path and path.suffix.casefold() != ".json":
        raise BrowserError("JSON record paths require a .json file")
    is_json = path.suffix.casefold() in JSON_EXTENSIONS
    is_bib = path.suffix.casefold() == ".bib"
    if export == "bib" and not is_bib:
        raise BrowserError("BibTeX export currently requires a BibTeX source")
    selected = list(dict.fromkeys(c for c in (total1, total2, total3) if c))
    if transpose and is_bib:
        raise BrowserError("Transpose is not supported for bibliographies")
    if selected and export == "bib":
        raise BrowserError("Totals are not supported in BibTeX exports")
    signature = _signature(path)
    try:
        frame = _cached_frame(path, pd, full=bool(export or selected or transpose), record_path=record_path)
    except (UnicodeError, ValueError, pd.errors.ParserError, pd.errors.EmptyDataError) as exc:
        raise BrowserError("Invalid data table: " + str(exc), 415) from exc
    if _signature(path) != signature:
        raise BrowserError("Data file changed while reading; retry", 409)
    managed_database = frame.attrs.get("zefm_managed_database", False)
    if transpose:
        frame = _transpose_frame(frame, pd)
    source_count = len(frame)
    from hashlib import sha256
    revision = sha256(json.dumps([str(path), signature, record_path, transpose],
                                 ensure_ascii=True).encode("ascii")).hexdigest()
    row_notice = ""
    selection_notice = ""
    excluded = set()
    included = set()
    if selection_mode not in ("keep", "hide"):
        raise BrowserError("Invalid row selection mode")
    if hidden_rows or keep_rows or picked_rows is not None or selection_rows.strip() or selection_columns.strip():
        if row_revision != revision:
            row_notice = "Source or record collection changed. Previous row selection cleared; select rows again."
            if export or detail or print_layout:
                raise BrowserError(row_notice, 409)
        else:
            def parse_rows(values, limit):
                if (not isinstance(values, list) or len(values) > limit or
                        any(not isinstance(v, str) or not re.fullmatch(r"[1-9][0-9]{0,5}", v)
                            or int(v) > source_count for v in values)):
                    raise BrowserError("Invalid source row selection")
                return {int(v) for v in values}
            excluded = parse_rows(hidden_rows.split(",") if hidden_rows else [], MAX_HIDDEN_ROWS)
            included = parse_rows(keep_rows.split(",") if keep_rows else [], MAX_HIDDEN_ROWS)
            if picked_rows is not None:
                additions = parse_rows(picked_rows, max(PAGE_SIZES))
                if len(excluded | additions) > MAX_HIDDEN_ROWS:
                    row_notice = "At most 500 rows may be hidden in one view. Previous selection retained."
                elif not additions:
                    row_notice = "Select one or more rows to hide."
                else:
                    excluded |= additions
                    row_notice = str(len(additions)) + " selected rows hidden; source unchanged."
            if selection_rows.strip():
                try:
                    chosen = _selection_list(selection_rows,
                                             {str(n): n for n in range(1, source_count + 1)},
                                             MAX_HIDDEN_ROWS)
                except ValueError as exc:
                    selection_notice = str(exc)
                else:
                    # Typed row selection replaces the previous manual row restriction.
                    included = chosen if selection_mode == "keep" else set()
                    excluded = chosen if selection_mode == "hide" else set()
                    page = 1
    hidden_rows = ",".join(str(n) for n in sorted(excluded))
    keep_rows = ",".join(str(n) for n in sorted(included))
    if included:
        frame = frame.loc[frame.index.isin([n - 1 for n in included])]
    if excluded:
        frame = frame.loc[~frame.index.isin([n - 1 for n in excluded])]
    unresolved = frame.attrs.get("unresolved_bib_strings", [])
    columns = [str(col) for col in frame.columns]
    try:
        omitted = json.loads(hidden) if hidden else []
        if not isinstance(omitted, list) or any(not isinstance(c, str) or c not in columns for c in omitted):
            raise ValueError("Unknown hidden column")
    except (ValueError, TypeError) as exc:
        raise BrowserError("Invalid column selection") from exc
    visibility_notice = ""
    letters = {c: _column_letter(i) for i, c in enumerate(columns)}
    if selection_columns.strip() and row_revision == revision:
        try:
            chosen_columns = _selection_list(selection_columns,
                                             {letter: i for i, letter in enumerate(letters.values())},
                                             len(columns))
        except ValueError as exc:
            selection_notice = (selection_notice + " · " if selection_notice else "") + str(exc)
        else:
            visible_columns = [c for i, c in enumerate(columns) if i in chosen_columns]
    if visible_columns is not None:
        if (not isinstance(visible_columns, list) or
                any(not isinstance(c, str) or c not in columns for c in visible_columns) or
                len(set(visible_columns)) != len(visible_columns)):
            raise BrowserError("Invalid visible column selection")
        if not visible_columns and columns:
            visibility_notice = "Select at least one column. Previous selection retained."
        else:
            visible_set = set(visible_columns)
            omitted = [c for c in columns if c not in visible_set]
            hidden = json.dumps(omitted, ensure_ascii=False) if omitted else ""
            total1, total2, total3 = (c if c in visible_set else "" for c in (total1, total2, total3))
            selected = list(dict.fromkeys(c for c in (total1, total2, total3) if c))
        page = 1
    shown = [c for c in columns if c not in omitted]
    if columns and not shown:
        raise BrowserError("At least one column must remain visible")
    if omitted and export == "bib":
        raise BrowserError("Show all fields before exporting BibTeX")
    if any(c not in shown for c in selected):
        raise BrowserError("Unknown total column")
    if group and group not in columns:
        raise BrowserError("Unknown grouping column")
    if column and column not in columns:
        raise BrowserError("Unknown filter column")
    if sort and sort not in columns:
        raise BrowserError("Unknown column for sorting")
    if contains:
        if column:
            mask = frame[column].map(_display).str.contains(contains, case=False, regex=False, na=False)
        else:
            mask = frame.apply(
                lambda col: col.map(_display).str.contains(contains, case=False, regex=False, na=False)
            ).any(axis=1)
        frame = frame.loc[mask]
    if sort:
        if sort_type == "number":
            frame = frame.sort_values(by=sort, ascending=not descending, kind="stable",
                                      key=lambda values: pd.to_numeric(values.map(_display), errors="coerce"),
                                      na_position="last")
        else:
            frame = frame.sort_values(by=sort, ascending=not descending, kind="stable", key=lambda values: values.map(_display))
    if drill:
        try:
            token = json.loads(drill)
            if (not isinstance(token, list) or len(token) != 3
                    or not all(isinstance(v, str) for v in token)
                    or not re.fullmatch(r"[0-9a-f]{64}", token[2])):
                raise ValueError()
        except (ValueError, TypeError) as exc:
            raise BrowserError("Invalid group selection") from exc
        # Applying a different grouping starts a new index.
        if token[:2] != [group, period] or not group:
            drill = ""
        else:
            drill = json.dumps(token, ensure_ascii=True, separators=(",", ":"))
    summary_label = STATISTICS[stat]
    calculation_error = ""
    group_count = len(frame)
    drill_label = ""
    drill_found = False
    totals = {}
    grouped_frame = None
    try:
        if period != "value" and not group:
            raise BrowserError("Select a column in Group by for calendar grouping")
        if group:
            buckets = _group_buckets(frame, group, period)
            grouped_frame = _group_statistics(frame, pd, group, period, selected, stat, buckets)
            if drill:
                for key, indices in buckets.items():
                    if _group_token(group, period, key) == drill:
                        frame = frame.loc[indices]
                        value = key[1] if isinstance(key, tuple) else key
                        drill_label = "(blank)" if value is None else _display(value)
                        drill_found = True
                        break
                if not drill_found:
                    frame = frame.iloc[0:0]
        totals = _column_statistics(frame, selected, stat)
    except BrowserError as exc:
        if export or not show_calculation_errors:
            raise
        calculation_error = str(exc)
        totals = {}
    row_results = {}
    row_labels = []
    row_calc_error = ""
    if row_calc.strip() and not calculation_error and not detail and not (export and group and not drill):
        try:
            indices = _selection_list(row_calc, {letter: i for i, letter in enumerate(letters.values())}, len(columns))
            inputs = [c for i, c in enumerate(columns) if i in indices]
            row_results = _row_statistics(frame, inputs, row_operation, row_missing)
            for label in (("Row total", "Row mean") if row_operation == "both" else
                          ("Row total",) if row_operation == "sum" else ("Row mean",)):
                while label in columns or label in row_labels:
                    label += "_"
                row_labels.append(label)
        except (ValueError, BrowserError) as exc:
            if export or not show_calculation_errors:
                raise BrowserError(str(exc)) from exc
            row_calc_error = str(exc)
    if detail:
        if detail - 1 not in frame.index:
            raise BrowserError("Record is not in the current filtered view", 404)
        if calculation_error and drill:
            raise BrowserError("Correct the grouping before opening a record")
        position = int(frame.index.get_loc(detail - 1))
        page = position // page_size + 1
        if export == "json":
            record = dict(zip(columns, frame.iloc[position].tolist()))
            return json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if export and group and not drill:
        frame = grouped_frame
        shown = list(frame.columns)
        totals = {}
    if export:
        frame = frame[shown].copy() if row_labels else frame[shown]
        for j, label in enumerate(row_labels):
            frame[label] = pd.Series([row_results[i][j] for i in frame.index], index=frame.index, dtype=object)
        columns = shown + row_labels
        if totals:
            # A dedicated, collision-safe label column distinguishes the
            # derived summary row from actual source records.
            label = "__summary__"
            while label in columns:
                label += "_"
            frame = frame.copy()
            frame[label] = None
            columns = [label] + columns
            frame = frame[columns]
            summary_record = dict.fromkeys(columns)
            summary_record.update(totals)
            summary_record[label] = summary_label
            frame = pd.concat([frame, pd.DataFrame([summary_record], columns=columns, dtype=object)],
                              ignore_index=True)
        if export == "bib":
            return _bib_export(frame)
        if export == "json":
            return json.dumps(frame.to_dict(orient="records"), ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        if export == "jsonl":
            return "".join(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n" for record in frame.to_dict(orient="records"))
        if export == "csv":
            return frame.apply(lambda col: col.map(_display)).to_csv(index=False)
        if export == "html":
            return ('<!doctype html>\n<html><head><meta charset="utf-8">'
                    '<title>' + escape(path.name) + '</title></head><body>\n'
                    + frame.apply(lambda col: col.map(_display)).to_html(index=False, escape=True) + '\n</body></html>\n')
        # Avoid requiring the optional tabulate dependency. Escape table
        # separators, HTML, and inline Markdown formatting in literal cells.
        def cell(value):
            value = escape(_display(value), quote=False).replace("\\", "\\\\")
            for char in "|*_[]~" + chr(96):
                value = value.replace(char, "\\" + char)
            return value.replace("\r\n", "<br>").replace("\r", "<br>").replace("\n", "<br>")
        def row(values):
            return "| " + " | ".join(cell(v) for v in values) + " |"
        return "\n".join([row(columns), "| " + " | ".join(["---"] * len(columns)) + " |"]
                         + [row(values) for values in frame.itertuples(index=False, name=None)]) + "\n"
    count = len(frame)
    pages = max(1, math.ceil(count / page_size))
    jump_message = ""
    found_row = False
    if row_number:
        if row_number - 1 in frame.index:
            position = int(frame.index.get_loc(row_number - 1))
            page = position // page_size + 1
            found_row = True
        else:
            jump_message = f"Row {row_number} is not in the current filtered view."
    page = min(page, pages)
    start = (page - 1) * page_size
    visible = frame.iloc[start:start + page_size]

    def e(value):
        return escape(str(value), quote=True)

    params = {"path": relative, "format": "pandas", "sort": sort,
              "desc": int(descending), "filter": contains, "column": column,
              "sort_type": sort_type, "page_size": page_size, "page": page,
              "total1": total1, "total2": total2, "total3": total3,
              "transpose": int(transpose), "hidden": hidden}
    if record_path:
        params["record_path"] = record_path
    params.update(stat=stat, group=group, period=period)
    if row_calc.strip():
        params.update(row_calc=row_calc, row_operation=row_operation, row_missing=row_missing)
    if drill:
        params["drill"] = drill
    if excluded or included:
        params.update(hidden_rows=hidden_rows, keep_rows=keep_rows, row_revision=revision)

    def link(label, **changes):
        return '<a href="' + e('/view?' + urlencode(dict(params, **changes))) + '">' + e(label) + '</a>'

    def options(items, selected):
        return ''.join('<option value="' + e(value) + '"' +
                       (' selected' if value == selected else '') + '>' +
                       e(label) + '</option>' for value, label in items)

    if print_layout:
        if calculation_error or row_calc_error or selection_notice or visibility_notice:
            raise BrowserError("Correct the view settings before printing", 409)
        if count > 1000:
            raise BrowserError("Print preview is limited to 1000 matching records; narrow the selection", 413)
        title = print_title.strip() or path.stem
        # Only the current visible source fields are printed. No row numbers,
        # calculation footers, group totals or hidden contact information.
        def print_value(value):
            return e(_display(value))
        if print_layout == "avery5160":
            from textwrap import wrap
            from unicodedata import east_asian_width
            labels = [""] * (label_start - 1)
            for number, record in zip(frame.index, frame[shown].itertuples(index=False, name=None)):
                lines = []
                for value in record:
                    for line in _display(value).splitlines():
                        if line.strip():
                            # Conservative character width for a 10pt monospace label.
                            width = 14 if any(east_asian_width(c) in ("W", "F") for c in line) else 28
                            lines.extend(wrap(line.strip(), width=width, break_long_words=True,
                                              break_on_hyphens=False))
                if len(lines) > 5:
                    raise BrowserError(f"Address label at source row {number + 1} exceeds five lines; hide unnecessary fields or shorten the address")
                if not lines:
                    raise BrowserError(f"Blank address label at source row {number + 1}; exclude the blank record")
                labels.append(e("\n".join(lines)))
            sheets = []
            for offset in range(0, len(labels), 30):
                cells = []
                for i, value in enumerate(labels[offset:offset + 30]):
                    x = .1875 + (i % 3) * 2.75
                    y = .5 + (i // 3)
                    cells.append(f'<div class="address-label" style="left:{x}in;top:{y}in">{value}</div>')
                sheets.append('<section class="label-sheet">' + ''.join(cells) + '</section>')
            return ('<!doctype html><html lang="en"><head><meta charset="utf-8"><title>' + e(title) + '</title>'
                    '<style>@page{size:letter portrait;margin:0}'
                    'body{margin:0;color:black;background:#eee;font:12pt system-ui,sans-serif}'
                    '.toolbar{margin:1rem auto;max-width:8.5in;padding:0 .5rem}'
                    '.label-sheet{position:relative;width:8.5in;height:11in;background:white;margin:1rem auto;box-shadow:0 0 4px #aaa}'
                    '.address-label{position:absolute;box-sizing:border-box;width:2.625in;height:1in;'
                    'padding:.08in .09in;display:flex;align-items:center;white-space:pre-wrap;' +
                    f'transform:translate({label_x}mm,{label_y}mm);' +
                    'font:10pt/12pt monospace;overflow-wrap:anywhere;outline:1px dashed #ccc}'
                    '@media print{body{background:white}.toolbar{display:none}'
                    '.label-sheet{margin:0;box-shadow:none;height:10.99in;break-after:page;page-break-after:always}'
                    '.label-sheet:last-child{break-after:auto;page-break-after:auto}.address-label{outline:none}}'
                    '</style></head><body><div class="toolbar">' + link("Back to DataFrame") +
                    '<h2>Avery 5160 / 8160 — ' + e(count) + ' labels</h2>'
                    '<p>US Letter, portrait, 100% scale (actual size), margins none, headers and footers off. '
                    'Print a plain-paper test and compare against your label sheet first. '
                    'Only visible columns are printed, in source column order. Starting position: ' +
                    e(label_start) + ' (left to right, top to bottom).</p>' +
                    '<form method="get" action="/view">' +
                    ''.join('<input type="hidden" name="' + e(k) + '" value="' + e(v) + '">'
                            for k, v in dict(params, print_layout="avery5160", print_title=print_title, label_start=label_start).items()) +
                    '<label>Horizontal offset (mm) <input type="number" name="label_x" min="-5" max="5" step="1" value="' + e(label_x) + '"></label> '
                    '<label>Vertical offset (mm) <input type="number" name="label_y" min="-5" max="5" step="1" value="' + e(label_y) + '"></label> '
                    '<button type="submit">Adjust alignment</button></form>'
                    '<small>Positive moves right/down. Negative moves left/up. Start with zero.</small></div>' +
                    ''.join(sheets) + '</body></html>')
        if print_layout == "table":
            body = '<table><thead><tr>' + ''.join('<th>' + e(c) + '</th>' for c in shown) + '</tr></thead><tbody>'
            body += ''.join('<tr>' + ''.join('<td>' + print_value(v) + '</td>' for v in record) + '</tr>'
                            for record in frame[shown].itertuples(index=False, name=None))
            body += '</tbody></table>'
        else:
            blocks = []
            for record in frame[shown].itertuples(index=False, name=None):
                lines = [print_value(v) for v in record if _display(v).strip()]
                blocks.append('<article>' + ('<strong>' + lines[0] + '</strong>' +
                              ''.join('<div>' + v + '</div>' for v in lines[1:]) if lines else '<em>Blank record</em>') +
                              '</article>')
            body = '<section class="contact-list">' + ''.join(blocks) + '</section>'
        if len(body.encode("utf-8")) > 2 * 1024 * 1024:
            raise BrowserError("Print preview exceeds 2 MiB; narrow the selection or hide long fields", 413)
        return ('<!doctype html><html lang="en"><head><meta charset="utf-8"><title>' + e(title) + '</title>'
                '<style>body{font:12pt/1.4 system-ui,sans-serif;color:#222;max-width:950px;margin:1.5rem auto;padding:0 1rem}'
                'h1{font-size:19pt;margin:0 0 .4em}table{border-collapse:collapse;width:100%;table-layout:fixed}'
                'th,td{text-align:left;padding:.35em .5em;vertical-align:top;border-bottom:1px solid #bbb;white-space:pre-wrap;overflow-wrap:anywhere}'
                'thead{display:table-header-group}tr,article{break-inside:avoid;page-break-inside:avoid}'
                '.contact-list{column-count:2;column-gap:2rem}article{margin:0 0 .8em;padding:0 0 .6em;border-bottom:1px solid #ccc;white-space:pre-wrap;overflow-wrap:anywhere}'
                '.toolbar{border-bottom:1px solid #bbb;padding:.6em 0;margin-bottom:1rem;font-size:11pt}'
                '@media screen and (max-width:600px){.contact-list{column-count:1}}'
                '@page{margin:15mm}@media print{body{margin:0;padding:0;max-width:none;font-size:11pt}.toolbar{display:none}}'
                '</style></head><body><div class="toolbar">' + link("Back to DataFrame") +
                ' · Use your browser Print command (Ctrl+P / Cmd+P) to print or save as PDF. '
                'Disable browser headers and footers for a clean page.</div>'
                '<h1>' + e(title) + '</h1><p>' + e(count) + ' records</p>' + body + '</body></html>')

    if detail:
        # Always show every source field, including fields hidden in the table.
        record = dict(zip(columns, frame.iloc[position].tolist()))
        def detail_nav():
            links = [link("Back to DataFrame", row=detail),
                     link("Export this record as JSON", detail=detail, export="json")]
            if position:
                links.insert(1, link("Previous record", detail=int(frame.index[position - 1]) + 1))
            if position + 1 < count:
                links.insert(-1, link("Next record", detail=int(frame.index[position + 1]) + 1))
            return '<p>' + ' · '.join(links) + '</p>'
        fields = []
        remaining = 512_000
        for c, value in record.items():
            nested = isinstance(value, (dict, list))
            raw = json.dumps(value, ensure_ascii=False, indent=2) if nested else _display(value)
            limit = min(remaining, 256_000)
            if len(raw) > limit:
                cell = escape(raw[:limit]) + ' <em>[preview shortened; export this record for full value]</em>'
            elif value is None:
                cell = '<em>null</em>'
            elif nested:
                cell = _linked_text(raw)
            elif is_bib:
                cell = _bibliography_cell(c, value, record)
            else:
                cell = _linked_cell(value)
            remaining -= min(len(raw), limit)
            fields.append('<tr><th style="vertical-align:top;text-align:left;width:20%">' + e(c) +
                          '</th><td style="white-space:pre-wrap;overflow-wrap:anywhere">' + cell + '</td></tr>')
        return ('<h2>' + e(path.name) + ' — Record ' + e(detail) + '</h2>'
                '<p>Record ' + e(position + 1) + ' of ' + e(count) +
                ' matching records · Source row ' + e(detail) + ' · Read-only</p>' +
                ('<p>JSON record path: ' + e(record_path) + '</p>' if record_path else '') +
                ('<p>Selected group: ' + e(group) + ' = ' + e(drill_label) + '</p>' if drill_found else '') +
                detail_nav() + '<table border="1" cellspacing="0" cellpadding="6" style="width:100%;table-layout:fixed">'
                '<tr><th>Field</th><th>Value</th></tr>' + ''.join(fields) + '</table>' + detail_nav())

    headings = []
    for c in shown:
        arrow = (' ↓' if descending else ' ↑') if c == sort else ''
        headings.append('<th><small>' + e(letters[c]) + '</small><br>' + link(c + arrow, sort=c, desc=int(not descending) if c == sort else 0, page=1) + '</th>')
    headings += ['<th>' + e(label) + '</th>' for label in row_labels]
    rows = ['<tr><th>Row (open)</th>' + ''.join(headings) + '</tr>']
    for values in visible.itertuples(index=True, name=None):
        record = dict(zip(columns, values[1:]))
        number = values[0] + 1
        tag = ('<tr id="selected-row" style="outline:2px solid #b8860b;outline-offset:-2px">' 
               if found_row and number == row_number else '<tr>')
        rows.append(tag + '<th><label><input type="checkbox" form="hide-rows-form" name="picked" value="' +
                    e(number) + '" aria-label="Select source row ' + e(number) + '"></label> ' +
                    link(str(number), detail=int(number)) + '</th>' +
                    ''.join('<td>' + _preview_cell(c, record[c], record if is_bib else None) + '</td>' for c in shown) +
                    ''.join('<td>' + e(_display(v)) + '</td>' for v in row_results.get(values[0], [])) + '</tr>')
    if totals:
        rows.append('<tr><th>' + e(summary_label) + '</th>' + ''.join('<td><strong>' + e(totals.get(c, "")) + '</strong></td>' for c in shown) + '<td></td>' * len(row_labels) + '</tr>')
    back = '/view?' + urlencode({"path": relative} if is_json or is_bib else {"path": relative, "format": "html"})
    parent = str(PurePosixPath(relative).parent)
    directory = '/listing?' + urlencode({"path": "" if parent == "." else parent})
    reset = '/view?' + urlencode({"path": relative, "format": "pandas", "transpose": int(transpose),
                                  "record_path": record_path})
    orientation = "" if is_bib else (" · " + link(
        "Normal view" if transpose else "Transpose", transpose=int(not transpose),
        sort="", desc=0, filter="", column="", total1="", total2="", total3="", hidden="", page=1, group="", period="value", drill="", hidden_rows="", keep_rows="", row_revision="", row_calc="", row_operation="both", row_missing="available"))
    column_controls = ""
    if columns:
        # A separate GET form changes visibility without resetting filters,
        # sort, grouping, or the selected JSON record collection.
        fields = ''.join('<input type="hidden" name="' + e(k) + '" value="' + e(v) + '">'
                         for k, v in dict(params, page=1).items())
        checks = ''.join(
            '<label style="display:flex;align-items:center;gap:.3rem;overflow-wrap:anywhere">'
            '<input type="checkbox" name="visible" value="' + e(c) + '"' +
            (' checked' if c in shown else '') + '> <strong>' + e(letters[c]) + '</strong> ' + e(c) + '</label>'
            for c in columns)
        column_controls = ('<details' + (' open' if visible_columns is not None else '') +
                           '><summary>Columns (' + str(len(shown)) + ' of ' +
                           str(len(columns)) + ' visible)</summary>' +
                           ('<p role="alert">' + e(visibility_notice) + '</p>' if visibility_notice else '') +
                           '<form method="get" action="/view" accept-charset="utf-8">' +
                           fields + '<input type="hidden" name="choose_columns" value="1">' +
                           '<p><small>Check the columns to display; uncheck the rest.</small></p>'
                           '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(13rem,1fr));'
                           'gap:.4rem .8rem;margin:.5rem 0">' + checks + '</div>'
                           '<p><button type="submit">Apply columns</button> · ' +
                           link("Show all columns", hidden="", page=1) + '</p></form></details>')
    def control_select(label, name, items, selected):
        return ('<label>' + e(label) + ' <select name="' + e(name) +
                '" style="max-width:100%">' + options(items, selected) +
                '</select></label>')

    def control_row(label, *controls):
        return ('<tr><th scope="row" style="text-align:left;vertical-align:top;padding:.4rem .7rem;'
                'border-bottom:1px solid #ddd;white-space:nowrap">' + e(label) +
                '</th><td><div style="display:flex;flex-wrap:wrap;align-items:center;gap:.4rem 1rem">'
                + ''.join(controls) + '</div></td></tr>')

    total_controls = [
        control_select("Column " + str(i), "total" + str(i),
                       [("", "None")] + [(c, c) for c in shown], chosen)
        for i, chosen in enumerate((total1, total2, total3), 1)]
    path_control = json_record_path_form(relative, record_path) if path.suffix.casefold() == ".json" else ""
    path_hidden = ('<input type="hidden" name="record_path" value="' + e(record_path) + '">'
                   if record_path else "")
    rows_hidden = ('<input type="hidden" name="hidden_rows" value="' + e(hidden_rows) + '">'
                   '<input type="hidden" name="keep_rows" value="' + e(keep_rows) + '">'
                   '<input type="hidden" name="row_revision" value="' + e(revision) + '">' if excluded or included else "")
    drill_hidden = ('<input type="hidden" name="drill" value="' + e(drill) + '">' if drill else "")
    form = ('<form method="get" action="/view" accept-charset="utf-8">'
            '<input type="hidden" name="format" value="pandas">'
            '<input type="hidden" name="transpose" value="' + str(int(transpose)) + '">'
            '<input type="hidden" name="path" value="' + e(relative) + '">'
            '<input type="hidden" name="hidden" value="' + e(hidden) + '">' + path_hidden + drill_hidden + rows_hidden +
            '<table class="dataframe-controls" aria-label="DataFrame options" style="width:100%;margin:.6rem 0;border:1px solid #ccc"><tbody>' +
            control_row("Filter",
                        '<label>Text <input name="filter" maxlength="200" value="' + e(contains) + '"></label>',
                        control_select("Column", "column", [("", "All columns")] + [(c, c) for c in columns], column)) +
            control_row("Sort",
                        control_select("Column", "sort", [("", "Original row order")] + [(c, c) for c in columns], sort),
                        control_select("Sort as", "sort_type", [("text", "Text"), ("number", "Number")], sort_type),
                        '<label><input type="checkbox" name="desc" value="1"' +
                        (' checked' if descending else '') + '> Descending</label>') +
            control_row("Calculate",
                        control_select("Statistic", "stat", list(STATISTICS.items()), stat),
                        *total_controls) +
            control_row("Across rows",
                        '<label>Columns <input name="row_calc" size="16" maxlength="4000" placeholder="B-D" value="' + e(row_calc) + '"></label>',
                        control_select("Calculate", "row_operation", [("both", "Total and mean"), ("sum", "Total"), ("mean", "Mean")], row_operation),
                        control_select("Blanks", "row_missing", [("available", "Ignore blanks"), ("complete", "Require all values")], row_missing)) +
            control_row("Grouping",
                        control_select("Group by", "group", [("", "None")] + [(c, c) for c in columns], group),
                        control_select("Interval", "period", [("value", "Exact value"), ("month", "Month (ISO date)"),
                                                               ("year", "Year (ISO date)")], period)) +
            control_row("Display",
                        control_select("Rows per page", "page_size", [(n, n) for n in PAGE_SIZES], page_size),
                        '<button type="submit">Apply</button>',
                        '<a href="' + e(reset) + '">Reset</a>') +
            '</tbody></table>'
            '<details><summary><small>Grouping help</small></summary>'
            '<p><small>To count records by year or month, select a date column in Group by, choose the interval, and leave Calculate columns set to None. Records are counted automatically.</small></p></details></form>')
    nav = '<table class="dataframe-navigation" aria-label="DataFrame navigation" style="margin:.5rem 0;border:1px solid #ccc"><tbody>' + control_row("Page", (' · '.join([link("First", page=1), link("Previous", page=page-1)]) if page > 1 else '') 
                , '<strong>Page ' + str(page) + ' of ' + str(pages) + '</strong>',
                (' · '.join([link("Next", page=page+1), link("Last", page=pages)]) if page < pages else ''))

    def jump_form(name, label, upper, value, button):
        fields = ''.join('<input type="hidden" name="' + e(key) + '" value="' + e(val) + '">'
                         for key, val in params.items() if key != name)
        return ('<form method="get" action="/view" accept-charset="utf-8" style="display:inline-block;margin:0">'
                + fields + '<label>' + e(label) + ' <input type="number" name="' + e(name) +
                '" min="1" max="' + e(upper) + '" value="' + e(value) +
                '" required style="width:7em"></label> <button type="submit">' +
                e(button) + '</button></form>')

    jumps = [jump_form("page", "Go to page", pages, page, "Go")]
    if source_count:
        jumps.append(jump_form("row", "Go to row (source number)", source_count,
                               row_number if found_row else "", "Find row"))
    nav += control_row("Jump", *jumps) + '</tbody></table>'
    if found_row:
        nav += ('<p>Located row ' + e(row_number) + ' on page ' + e(page) +
                ' · <a href="#selected-row">Jump to highlighted row</a> · ' +
                link("Open record", detail=row_number) + '</p>')
    elif jump_message:
        nav += '<p>' + e(jump_message) + '</p>'
    summary = str(count) + ' matching rows of ' + str(source_count)
    if included:
        summary += ' — ' + str(len(included)) + ' manually selected source rows'
    if excluded:
        summary += ' — ' + str(len(excluded)) + ' manually hidden; excluded from calculations and exports'
    if count:
        summary += ' — showing ' + str(start + 1) + '–' + str(start + len(visible))
    if transpose:
        summary += ' — transposed view'
    if totals:
        summary += ' — ' + summary_label.lower() + ' across all matching rows (blank values omitted)'
    grouped_html = ""
    if grouped_frame is not None:
        # Keep raw record navigation intact. Group results are a separate,
        # derived table above the source rows, with an explicit preview limit.
        group_columns = list(grouped_frame.columns)
        grouped_rows = ['<tr>' + ''.join('<th>' + e(c) + '</th>' for c in group_columns) + '</tr>']
        for values in grouped_frame.head(250).itertuples(index=False, name=None):
            value = values[0]
            key = None if value is None else (_group_key(value, 0, group, period) if period == "value" else value)
            token = _group_token(group, period, key)
            name = "(blank)" if value is None else _display(value)
            cell = '<strong>' + e(name) + ' (selected)</strong>' if token == drill else link(name, drill=token, page=1)
            count_cell = e(values[1]) if token == drill else link(str(values[1]), drill=token, page=1)
            grouped_rows.append('<tr><td>' + cell + '</td><td>' + count_cell + '</td>' +
                                ''.join('<td>' + e("(blank)" if v is None else _display(v)) + '</td>'
                                        for v in values[2:]) + '</tr>')
        grouped_html = ('<h3>Grouped summary — ' + e(summary_label) + '</h3><p>' +
                        str(len(grouped_frame)) + ' groups across ' + str(group_count) + ' matching records. Click a group or count to see its records.' +
                        (' Showing first 250 groups; export includes all groups.' if len(grouped_frame) > 250 else '') +
                        '</p><div style="overflow-x:auto"><table border="1" cellspacing="0" cellpadding="4">' +
                        ''.join(grouped_rows) + '</table></div>')
    drill_html = ""
    if drill:
        message = ("Selected group: " + group + " = " + drill_label if drill_found else
                   "Selected group no longer matches the current filters.")
        drill_html = '<p><strong>' + e(message) + '</strong> · ' + link("Show all groups' records", drill="", page=1) + '</p>'
    export_label = ("Export grouped summary (all groups): " if group and not drill
                    else "Export selected group records (visible columns): " if drill
                    else "Export all matching records (visible columns): ")
    exports = '<p>' + export_label + ' · '.join(
        link(label, export=kind) for kind, label in (
            ("json", "JSON"), ("jsonl", "JSONL"), ("markdown", "Markdown"),
            ("csv", "CSV"), ("html", "HTML")) + ((("bib", "BibTeX"),) if is_bib and not selected and not omitted and not group and not row_calc.strip() else ())) + '</p>'
    if calculation_error or row_calc_error:
        exports = '<p>Correct the calculation settings before exporting.</p>'
    print_fields = ''.join('<input type="hidden" name="' + e(k) + '" value="' + e(v) + '">'
                           for k, v in params.items())
    print_controls = ('<form method="get" action="/view" accept-charset="utf-8">' + print_fields +
                      '<p><label>Print title <input name="print_title" maxlength="200" placeholder="Gift list"></label> '
                      '<label>Layout <select name="print_layout"><option value="list">Address / record list</option>'
                      '<option value="table">Table</option><option value="avery5160">Avery 5160 / 8160 (30 labels)</option></select></label> '
                      '<label>First label <input type="number" name="label_start" min="1" max="30" value="1" style="width:4em"></label> '
                      '<button type="submit">Print preview</button></p>'
                      '<small>Print all matching records, not just the current page; visible source fields only.</small></form>')
    if calculation_error or row_calc_error:
        print_controls = ""
    row_fields = ''.join('<input type="hidden" name="' + e(k) + '" value="' + e(v) + '">'
                         for k, v in dict(params, row_revision=revision).items())
    selection_fields = ''.join('<input type="hidden" name="' + e(k) + '" value="' + e(v) + '">'
                               for k, v in dict(params, row_revision=revision, page=1).items())
    selection_controls = ('<form method="get" action="/view" accept-charset="utf-8">' +
                          selection_fields +
                          '<table class="dataframe-selection" aria-label="Select rows and columns" style="margin:.5rem 0;border:1px solid #ccc"><tbody>' +
                          control_row("Select",
                                      '<label>Columns <input name="selection_columns" placeholder="A, D, G" size="16" maxlength="4000"></label>',
                                      '<label>Rows <input name="selection_rows" placeholder="13, 21, 45" size="20" maxlength="4000"></label>',
                                      control_select("Rows to", "selection_mode", [("keep", "Keep only"), ("hide", "Hide")], selection_mode),
                                      '<button type="submit">Apply selection</button>',
                                      link("Show all rows", hidden_rows="", keep_rows="", row_revision="", page=1),
                                      link("Show all columns", hidden="", page=1)) +
                          '</tbody></table><small>Use original column letters and source row numbers; ranges such as A-C or 13-21 work too. Blank fields leave that selection unchanged.</small></form>')
    row_controls = ('<form id="hide-rows-form" method="get" action="/view" accept-charset="utf-8">' +
                    row_fields + '<input type="hidden" name="choose_rows" value="1">' +
                    '<p><button type="submit">Hide selected rows</button> · ' +
                    (link("Restore all hidden rows", hidden_rows="", row_revision=revision if included else "", page=1) + ' · '
                     if excluded else '') +
                    '<small>Check boxes beside row numbers. Source file is unchanged.</small></p></form>')
    if included:
        row_controls += '<details><summary>Selected source rows (' + str(len(included)) + ')</summary><p>' + e(keep_rows.replace(",", ", ")) + '</p></details>'
    if excluded:
        row_controls += '<details><summary>Hidden source rows (' + str(len(excluded)) + ')</summary><p>' + e(hidden_rows.replace(",", ", ")) + '</p></details>'
    warning = ('<p role="status">' + e(row_notice) + '</p>') if row_notice else ""
    if selection_notice:
        warning += '<p role="alert">' + e(selection_notice) + '</p>'
    if row_calc_error:
        warning += '<p role="alert"><strong>Row calculation:</strong> ' + e(row_calc_error) + '</p>'
    if row_labels:
        warning += '<p><small>Calculated columns: ' + e(row_calc) + ' · ' + ('Blank cells omitted from totals and means' if row_missing == "available" else 'Results blank until all selected cells have values') + '. Derived values included in record exports, not saved to source.</small></p>'
    if unresolved:
        warning += ('<p><strong>Unresolved BibTeX strings:</strong> ' +
                   e(", ".join(unresolved[:20])) +
                   (' (more omitted)' if len(unresolved) > 20 else '') +
                   '. Names retained as literal text in this view and derived exports; source unchanged.</p>')
    if calculation_error:
        warning += ('<p role="alert"><strong>Calculation:</strong> ' + e(calculation_error) +
                    ' — change the options below and click Apply. The selected records are unchanged.</p>')
    return ('<h2>' + e(path.name) + ' — pandas DataFrame</h2>'
            '<p><a href="' + e(directory) + '">Return to source directory</a> · '
            '<a href="' + e(back) + '">Standard source view</a>'
            + orientation + (' · <a href="' + e("/database?" + urlencode({"path": relative})) + '">Edit JSON database</a>' if managed_database else "")
            + ' · Read-only, original string identifiers preserved</p>'
            + warning + path_control + form + selection_controls + column_controls + grouped_html + drill_html + exports + print_controls + '<p>' + e(summary) + '</p>' + nav
            + row_controls + '<div style="overflow-x:auto"><table border="1" cellspacing="0" cellpadding="4">'
            + ''.join(rows) + '</table></div>' + nav)
