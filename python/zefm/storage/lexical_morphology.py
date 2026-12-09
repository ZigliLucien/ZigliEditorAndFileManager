"""Conservative, dictionary-checked morphology; suggestions, never translations
invented for an unlisted compound. No external linguistic dependencies.
"""
import re
import unicodedata
from collections import defaultdict

_LIG = str.maketrans({"װ":"וו", "ױ":"וי", "ײ":"יי", "־":"-", "−":"-"})
_FINAL = str.maketrans("ךםןףץ", "כמנפצ")


def yi_key(text):
    text = unicodedata.normalize("NFKD", text).translate(_LIG)
    return "".join(c for c in text if not unicodedata.combining(c)).translate(_FINAL)


# Only the simple phonetic subset of Finkel's /B and /V codes.
# Reject explicit spelling markup instead of misinterpreting it.
_ROMAN = {"tsh":"טש", "sh":"ש", "zh":"זש", "kh":"כ", "ts":"צ",
          "ay":"יי", "ey":"יי", "oy":"וי", "a":"א", "o":"א",
          "b":"ב", "v":"וו", "g":"ג", "d":"ד", "h":"ה", "u":"ו",
          "z":"ז", "t":"ט", "i":"י", "y":"י", "k":"ק", "l":"ל",
          "m":"מ", "n":"נ", "s":"ס", "e":"ע", "p":"פ", "f":"פ", "r":"ר"}
_ROMAN_PATTERN = re.compile("|".join(sorted(_ROMAN, key=len, reverse=True)))


def roman_key(text):
    if not re.fullmatch("[a-z]+", text):
        return ""
    pieces = _ROMAN_PATTERN.findall(text)
    if "".join(pieces) != text:
        return ""
    return yi_key(("א" if pieces[0] in ("ay","ey","oy","i","u") else "")
                  + "".join(_ROMAN[p] for p in pieces))


_PREFIXES = sorted({yi_key(p) for p in (
    "אויף", "אויס", "אַרײַן", "אַרויס", "אַראָפּ", "אַרויף", "אַריבער",
    "אַוועק", "אײַן", "אָפּ", "אָן", "אונטער", "איבער", "פֿאָר",
    "צו", "צוריק", "צוזאַמען", "מיט", "דורך", "פֿאַרבײַ", "נאָך",
    "צונויף", "אַקעגן", "בײַ", "פֿונאַנדער", "אַרום")}, key=lambda p: (-len(p), p))
_GE = yi_key("גע")
_TSU = yi_key("צו")


def _verb_forms(row):
    """Finkel verb stem plus explicitly recorded infinitive/participle forms."""
    stem = yi_key(row["word"])
    if not re.fullmatch("[א-ת]+", stem) or len(stem) < 2:
        return set()
    grammar = row.get("grammar", "")
    if not re.match(r"^/V(?:[^/]*)(?:/|$)", grammar):
        return set()
    forms = {stem, stem+"נ", stem+"ענ", stem+"סט", stem+"ט", stem+"ענסט", stem+"ענט"}
    for code in re.findall(r"/[VB]([^/]+)", grammar):
        converted = roman_key(code)
        if converted:
            forms.add(converted)
    if "T" in grammar.split("/"):
        forms.add(_GE + stem + ("" if stem.endswith("ט") else "ט"))
    # A separate tsu in an infinitive is not part of the dictionary stem.
    return forms


def suggest_yiddish(entries, term, limit=20):
    """Return (original record, explanation) pairs; no edits to the lexicon."""
    query = yi_key(term.strip())
    if not re.fullmatch("[א-ת]+", query) or len(query) < 3 or len(query) > 80:
        return []
    direct, verbs, nouns = defaultdict(list), defaultdict(list), defaultdict(list)
    for row in entries:
        key = yi_key(row["word"])
        direct[key].append(row)
        for form in _verb_forms(row):
            verbs[form].append(row)
        grammar = row.get("grammar", "")
        if re.fullmatch("[א-ת]+", key) and len(key) >= 2:
            codes = grammar.split("/")
            # /N and /S are regular plural classes. /X carries explicit
            # nonregular forms, e.g. bukh/Xbikher and tog/Xteg.
            forms = set()
            if "N" in codes:
                forms.update((key + "נ", key + "ענ"))
            if "S" in codes:
                forms.add(key + "ס")
            for code in re.findall(r"/X([^/]+)", grammar):
                converted = roman_key(code)
                if converted:
                    forms.add(converted)
            for form in forms:
                nouns[form].append(row)
    result, seen = [], set()
    def add(rows, reason):
        for row in rows:
            identity = (row["word"], row["data"])
            if identity not in seen and yi_key(row["word"]) != query:
                seen.add(identity)
                if len(result) < limit:
                    result.append((row, reason))
    add(verbs[query], "Possible verb form (dictionary stem or recorded conjugation)")
    # Remove an internal ge-/tsu- only after a recognized separable prefix.
    # Prefer an attested complete compound before its underlying verb.
    bases = []
    for prefix in _PREFIXES:
        if not query.startswith(prefix):
            continue
        rest = query[len(prefix):]
        if len(rest) < 3:
            continue
        marker = next((m for m in (_GE, _TSU) if rest.startswith(m)
                       and len(rest) > len(m)+1), "")
        core = rest[len(marker):]
        if marker:
            whole = prefix + core
            add(direct[whole], "Possible compound with internal גע/צו removed")
            add(verbs[whole], "Possible compound verb with internal גע/צו removed")
        candidates = verbs.get(rest, []) + (verbs.get(core, []) if marker else [])
        for row in candidates:
            stem = yi_key(row["word"])
            infinitives = [stem, stem + "נ", stem + "ענ"]
            for code in re.findall(r"/V([^/]+)", row.get("grammar", "")):
                converted = roman_key(code)
                if converted and converted not in infinitives:
                    infinitives.append(converted)
            for form in infinitives:
                combined = prefix + form
                add(direct[combined], "Possible complete compound verb")
                add(verbs[combined], "Possible complete compound verb")
            bases.append(row)
    add(bases, "Underlying verb only; compound meaning may differ")
    add(nouns[query], "Possible noun form (recorded or regular plural)")
    # Plural/adjectival endings and regular infinitives in the legacy data.
    # Only suggest attested dictionary entries and do not strip arbitrary infixes.
    for suffix in ("ערס", "ער", "עס", "ען", "ים", "ות", "סט", "טע", "נ", "ס", "ע", "ט"):
        if query.endswith(suffix) and len(query)-len(suffix) >= 3:
            add(direct[query[:-len(suffix)]], "Possible stem after removing an ending")
    return result


def suggest_french(entries, term, limit=20):
    from .lexicons import french_search_key
    query = french_search_key(term)
    if not query.isalpha() or len(query) < 3 or len(query) > 80:
        return []
    index = defaultdict(list)
    for row in entries:
        index[french_search_key(row["word"])].append(row)
    out, seen = [], set()
    def add(key, reason):
        for row in index.get(key, ()):
            ident = (row["word"], row["data"])
            if key != query and ident not in seen and len(out) < limit:
                seen.add(ident)
                out.append((row, reason))
    for endings, replacements in (
        (("eraient","erions","eriez","eront","erais","erait","erez","eras","erai","era","erons"), ("er",)),
        (("iraient","irions","iriez","iront","irais","irait","irez","iras","irai","ira","irons"), ("ir",)),
        (("issaient","issions","issiez","issent","issons","issait","issais","issez","issant"), ("ir",)),
        (("aient","ions","iez","ais","ait","ant","ons","ez","ent","ées","ée","és","é","es","e"), ("er","ir","re")),
        (("issent","issais","issait","issons","issez","issant","is","it","ies","ie","i"), ("ir",)),
    ):
        for suffix in endings:
            if query.endswith(suffix) and len(query)-len(suffix) >= 2:
                stem = query[:-len(suffix)]
                for ending in replacements:
                    add(stem+ending, "Possible infinitive")
                    if stem.endswith(("ge","ce")):
                        add(stem[:-1]+ending, "Possible infinitive (spelling change)")
                    if "ç" in stem:
                        add(stem.replace("ç","c")+ending, "Possible infinitive (spelling change)")
    for suffix, replacement in (("aux","al"),("eaux","eau"),("es","e"),("s",""),("x",""),("e","")):
        if query.endswith(suffix) and len(query)-len(suffix) >= 2:
            add(query[:-len(suffix)]+replacement, "Possible singular or base form")
    return out
