"""Local Yiddish dictionary, using the installed UTF-8 lexicon."""
from html import escape
import re
import unicodedata
from urllib.parse import urlencode

from ..storage.lexicons import default_lexicon_dir, language_entries
from ..storage.lexical_morphology import suggest_yiddish
from .rtl_keymap import yiddish_keymap_json

_LIGATURES = str.maketrans({"װ": "וו", "ױ": "וי", "ײ": "יי", "־": "-", "−": "-"})


def spelling_key(value):
    value = unicodedata.normalize("NFKD", value).translate(_LIGATURES)
    return " ".join("".join(c for c in value.casefold()
                            if not unicodedata.combining(c)).split())


def search(entries, term, field="all", mode="exact", limit=100):
    if field not in ("all", "word", "roman", "data") or mode not in ("exact", "prefix", "contains"):
        raise ValueError("Invalid dictionary search")
    query = spelling_key(term)
    if not query:
        return []
    groups = [[], [], []]
    fields = ("word", "roman", "data") if field == "all" else (field,)
    for row in entries:
        keys = []
        for key in fields:
            value = row.get(key, "")
            keys.append(spelling_key(value))
            if key == "data":
                keys.extend(spelling_key(v) for v in re.split(r"[,;]", value))
        if query in keys:
            rank = 0
        elif mode != "exact" and any(k.startswith(query) for k in keys):
            rank = 1
        elif mode == "contains" and any(query in k for k in keys):
            rank = 2
        else:
            continue
        if len(groups[rank]) < limit:
            groups[rank].append(row)
    return (groups[0] + groups[1] + groups[2])[:limit]


def lookup_results(term):
    """Small read-only result for the RTL editor's inline popup."""
    if len(term) > 200:
        raise ValueError("Search term exceeds 200 characters")
    entries = language_entries(default_lexicon_dir(), "yi")
    matches = search(entries, term, "word", "exact", limit=20)
    if not matches:
        matches = search(entries, term, "roman", "exact", limit=20)
    def compact(row):
        return {key: row.get(key, "") for key in ("word", "roman", "data", "grammar")}
    suggestions = suggest_yiddish(entries, term, limit=12)
    return {"installed": bool(entries), "matches": [compact(row) for row in matches],
            "suggestions": [dict(compact(row), reason=reason)
                            for row, reason in suggestions]}


def dictionary_page(term="", field="all", mode="exact"):
    if len(term) > 200:
        raise ValueError("Search term exceeds 200 characters")
    entries = language_entries(default_lexicon_dir(), "yi")
    matches = search(entries, term, field, mode)
    def options(values, selected):
        return "".join(f'<option value="{v}"{" selected" if v == selected else ""}>{label}</option>'
                       for v, label in values)
    form = (
        '<h2><span lang="yi" dir="rtl">ייִדיש־ענגליש ווערטערבוך</span> — Yiddish dictionary</h2>'
        '<form method="get" action="/dictionary">'
        '<label>Search: <input type="text" name="q" id="zefm-rtl-content" dir="auto" '
        f'value="{escape(term, quote=True)}" data-zefm-keymap="{escape(yiddish_keymap_json(), quote=True)}" '
        'maxlength="200" autofocus></label> '
        '<select name="field" aria-label="Search field">'
        + options((("all", "All fields"), ("word", "Yiddish"), ("roman", "Transliteration"),
                   ("data", "English")), field) + '</select> '
        '<select name="mode" aria-label="Match type">'
        + options((("exact", "Exact"), ("prefix", "Starts with"), ("contains", "Contains")), mode)
        + '</select> <button>Search</button> '
        '<label><input type="checkbox" id="zefm-yiddish-keymap" checked> Yiddish Alt keys</label>'
        '</form><script src="/rtl-keymap.js" defer></script>'
        '<p><small>Search ignores vowel points and expands Yiddish ligatures. '
        'Original spellings are displayed unchanged. Finkel conversion is provisional; '
        'check original source lines where necessary.</small></p>'
    )
    if not entries:
        return form + '<p>No local Yiddish dictionary installed. Import yi.jsonl using the dictionary importer.</p>'
    body = [form, f'<p>{len(entries):,} installed records. ']
    if not term.strip():
        return "".join(body) + 'Enter a word or English gloss.</p>'
    body.append(f'{len(matches)} results{" (first 100 maximum)" if len(matches) == 100 else ""}.</p>')
    suggestions = suggest_yiddish(entries, term) if field in ("all", "word") and mode == "exact" else []
    if not matches:
        href = "/dictionary?" + urlencode({"q": term, "field": field, "mode": "contains"})
        body.append(f'<p>No exact match. <a href="{escape(href, quote=True)}">Try contains search</a>.</p>')
    if suggestions:
        body.append('<h3>Possible dictionary headwords</h3><p>Suggestions are not confirmed translations of the original form.</p><ul>')
        for row, reason in suggestions:
            href = "/dictionary?" + urlencode({"q": row["word"], "field": "word", "mode": "exact"})
            body.append(f'<li><a lang="yi" dir="rtl" href="{escape(href, quote=True)}">{escape(row["word"])}</a>'
                        f' — {escape(row["data"])} <small>({escape(reason)})</small></li>')
        body.append('</ul>')
    if not matches:
        return "".join(body)
    body.append('<h3>Dictionary matches</h3><table><thead><tr><th>Yiddish</th><th>Transliteration</th><th>English / notes</th></tr></thead><tbody>')
    for row in matches:
        metadata = " ".join([row.get("grammar", ""), *row.get("annotations", [])]).strip()
        source = row.get("source", "")
        detail = (f'<details><summary>Original source, line {row.get("source_line", "?")}</summary>'
                  f'<pre>{escape(source)}</pre></details>') if source else ""
        body.append(f'<tr><td lang="yi" dir="rtl" style="font-size:1.4em;text-align:right">{escape(row["word"])}</td>'
                    f'<td>{escape(row.get("roman", ""))}</td><td>{escape(row["data"])}'
                    f'<p><small>{escape(metadata)}</small></p>{detail}</td></tr>')
    body.append('</tbody></table>')
    return "".join(body)
