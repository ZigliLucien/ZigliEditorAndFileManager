"""One local UTF-8 JSONL lexical dictionary per language.

The legacy `dictionaries` SQL table stores (lang, word, data), where `data`
contains translations (often comma-separated), NOT keyboard shortcuts.
Keep it distinct from the small language shortcut/expansion JSON files.
"""
import json
import os
import re
import tempfile
import unicodedata
from pathlib import Path

_LANGUAGE_ALIASES = {'french': 'fr', 'fr': 'fr', 'yiddish': 'yi', 'yi': 'yi'}
_CODE = re.compile(r'[a-z][a-z0-9_-]{0,39}\Z')


def language_code(original):
    if not isinstance(original,str) or not original.strip():
        raise ValueError('Dictionary language must be nonempty text')
    code=_LANGUAGE_ALIASES.get(original.strip().casefold(),original.strip().lower())
    if not _CODE.fullmatch(code):
        raise ValueError(f'Unsafe/invalid dictionary language identifier: {original!r}')
    return code


def default_lexicon_dir():
    root=Path(os.environ.get('XDG_DATA_HOME') or Path.home()/'.local'/'share').expanduser()
    return root/'zefm'/'dictionaries'


def validate_record(entry):
    required = {"lang", "word", "data"}
    optional = {"roman", "grammar", "annotations", "source_line", "source"}
    if not isinstance(entry, dict) or not required <= entry.keys():
        raise ValueError("Dictionary record requires lang, word, data")
    if not all(isinstance(entry[field], str) for field in required):
        raise ValueError("All basic dictionary fields must be Unicode text")
    if not entry["word"].strip():
        raise ValueError("Dictionary word must be nonempty")
    code = language_code(entry["lang"])
    extra = entry.keys() - required
    if extra - optional or (extra and code != "yi"):
        raise ValueError("Unexpected dictionary fields")
    for field in ("roman", "grammar", "source"):
        if field in entry and not isinstance(entry[field], str):
            raise ValueError("Invalid dictionary metadata: " + field)
    if "annotations" in entry and (not isinstance(entry["annotations"], list)
            or not all(isinstance(v, str) for v in entry["annotations"])):
        raise ValueError("Invalid annotations")
    if "source_line" in entry and (type(entry["source_line"]) is not int
            or entry["source_line"] < 1):
        raise ValueError("Invalid source line")
    return dict(entry)


def read_export(source):
    """Stream the JSONL export produced by export_legacy_tables."""
    with Path(source).expanduser().open('r',encoding='utf-8') as f:
        for lineno,line in enumerate(f,1):
            if not line.strip():continue
            try:
                yield validate_record(json.loads(line))
            except (ValueError,TypeError) as exc:
                raise ValueError(f'Invalid dictionary entry, line {lineno}: {exc}') from exc


def import_lexicons(source, output_dir=None, *, overwrite=False, dry_run=False):
    """Split an exported DB table by language, without discarding duplicate words.

    Validates all input before modifying any existing dictionary. Stages every
    output in a private temporary file before commit. Doesn't convert commas
    into new records, since legacy data often contains multiple translations.
    """
    directory=Path(output_dir).expanduser() if output_dir else default_lexicon_dir()
    records={}
    for entry in read_export(source):
        records.setdefault(language_code(entry['lang']),[]).append(entry)
    targets={code:directory/f'{code}.jsonl' for code in records}
    if not overwrite:
        existing=[str(p) for p in targets.values() if p.exists()]
        if existing:raise FileExistsError('Refusing to replace existing dictionaries: '+', '.join(existing))
    counts={code:len(entries) for code,entries in records.items()}
    if dry_run or not records:return counts
    directory.mkdir(parents=True,exist_ok=True,mode=0o700)
    staged={}
    try:
        for code,entries in records.items():
            with tempfile.NamedTemporaryFile('w',encoding='utf-8',newline='\n',dir=directory,
                prefix=f'.{code}-',suffix='.tmp',delete=False) as out:
                path=Path(out.name)
                staged[code]=path
                os.chmod(path,0o600)
                for entry in entries:
                    out.write(json.dumps(entry,ensure_ascii=False)+'\n')
                out.flush();os.fsync(out.fileno())
        for code,path in staged.items():
            os.replace(path,targets[code])
    finally:
        for path in staged.values():path.unlink(missing_ok=True)
    return counts


def french_search_key(text, *, accents=True):
    """Search spelling only; never modify dictionary records."""
    text = unicodedata.normalize("NFC", text).casefold()
    text = text.translate(str.maketrans({"−": "-", "‐": "-", "‑": "-",
                                         "’": "'", "œ": "oe", "æ": "ae"}))
    if not accents:
        text = "".join(c for c in unicodedata.normalize("NFD", text)
                       if not unicodedata.combining(c))
    return " ".join(text.split())


def language_entries(directory, language):
    """Load a single installed language, checking each record's language."""
    code = language_code(language)
    source = Path(directory).expanduser() / f"{code}.jsonl"
    if not source.exists():
        return []
    records = list(read_export(source))
    if any(language_code(entry["lang"]) != code for entry in records):
        raise ValueError(f"Unexpected language in {source}")
    return records


def search_french(entries, term, *, reverse=False, prefix=False, limit=100):
    """Exact matches first, then spelling variants; optional prefix search.

    English search uses the supplied comma-separated glosses, not a new
    independently authored English-French dictionary.
    """
    if not 1 <= limit <= 1000:
        raise ValueError("Invalid search limit")
    if not term.strip():
        return []
    exact = french_search_key(term)
    folded = french_search_key(term, accents=False)
    groups = [[], [], []]
    for entry in entries:
        values = entry["data"].split(",") if reverse else [entry["word"]]
        keys = [french_search_key(value) for value in values]
        if exact in keys:
            group = 0
        elif any(french_search_key(key, accents=False) == folded for key in keys):
            group = 1
        elif prefix and any(french_search_key(key, accents=False).startswith(folded)
                            for key in keys):
            group = 2
        else:
            continue
        if len(groups[group]) < limit:
            groups[group].append(entry)
    return (groups[0] + groups[1] + groups[2])[:limit]


def lookup_lexicon(directory, language, word):
    """Exact-word lookup; French spelling variants only if no exact result."""
    code = language_code(language)
    if not isinstance(word, str) or not word.strip():
        return []
    entries = language_entries(directory, code)
    found = [entry["data"] for entry in entries
             if entry["word"].casefold() == word.casefold()]
    if found or code != "fr":
        return found
    return [entry["data"] for entry in search_french(entries, word, limit=100)]
