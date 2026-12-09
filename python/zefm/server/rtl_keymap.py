"""Original ZEFM Yiddish Alt keymap for browser RTL editing.

The mapping is read from the existing legacy keymap; the browser inserts
Unicode in logical order and handles bidirectional rendering.
"""
import json
from pathlib import Path

from ..editor.legacy_keymaps import read_keymap


def yiddish_keymap_json():
    source = Path(__file__).resolve().parents[2] / "legacy_keymaps" / "Yiddish.keymap"
    keymap = read_keymap(source)
    pairs = {f"{code}{suffix}": mapping.characters
             for (code, suffix), mapping in keymap.items() if suffix in ("", "S")}
    return json.dumps(pairs, ensure_ascii=False, sort_keys=True)


RTL_KEYMAP_JS = r"""
/* Original ZEFM Yiddish Alt mappings; never reverse the text itself. */
(() => {
  "use strict";
  const textarea = document.getElementById("zefm-rtl-content");
  const enabled = document.getElementById("zefm-yiddish-keymap");
  if (!textarea || !enabled) return;
  let map;
  try {
    map = JSON.parse(textarea.dataset.zefmKeymap || "{}");
  } catch (_) {
    return;
  }
  const punctuation = {
    BracketLeft: 91, BracketRight: 93, Semicolon: 59,
    Comma: 44, Period: 46, Slash: 47, Backslash: 92,
    Quote: 222, Minus: 45, Equal: 61
  };
  function javaKeyCode(code) {
    if (/^Key[A-Z]$/.test(code)) return code.charCodeAt(3);
    return Object.prototype.hasOwnProperty.call(punctuation, code)
      ? punctuation[code] : null;
  }
  const lookup = document.getElementById("zefm-dictionary-lookup");
  if (lookup) {
    const popup = document.createElement("dialog");
    popup.setAttribute("aria-label", "Yiddish translation");
    popup.style.cssText = "max-width:min(620px,90vw);max-height:70vh;overflow:auto;padding:1.2rem;border:1px solid #888;border-radius:8px";
    const title = document.createElement("h3");
    const output = document.createElement("div");
    output.setAttribute("role", "status");
    const close = document.createElement("button");
    close.type = "button";
    close.textContent = "Close (Esc)";
    const full = document.createElement("a");
    full.target = "_blank";
    full.rel = "noopener";
    full.textContent = "Full dictionary";
    const actions = document.createElement("p");
    actions.append(close, "  ", full);
    popup.append(title, output, actions);
    document.body.append(popup);
    let requestId = 0;
    let savedStart = 0, savedEnd = 0;
    close.addEventListener("click", () => popup.close());
    popup.addEventListener("close", () => {
      requestId++;
      textarea.focus({preventScroll: true});
      textarea.setSelectionRange(savedStart, savedEnd);
    });
    async function translateWord() {
      if (popup.open) return;
      let start = textarea.selectionStart, end = textarea.selectionEnd;
      savedStart = start;
      savedEnd = end;
      const text = textarea.value;
      const isWord = c => !!c && /[\p{L}\p{M}\u05BE'-]/u.test(c);
      if (start === end) {
        while (start > 0 && isWord(text[start - 1])) start--;
        while (end < text.length && isWord(text[end])) end++;
      }
      const term = text.slice(start, end).trim();
      if (term.length > 200) return;
      const url = "/dictionary?" + new URLSearchParams({q: term, field: "word", mode: "exact"});
      if (typeof popup.showModal !== "function") {
        window.open(url, "_blank", "noopener");
        return;
      }
      full.href = url;
      title.textContent = term || "Yiddish dictionary";
      title.dir = "auto";
      output.textContent = term ? "Looking up…" : "Place the cursor on a word or select an expression.";
      popup.showModal();
      close.focus();
      if (!term) return;
      const id = ++requestId;
      try {
        const response = await fetch("/dictionary-lookup?" + new URLSearchParams({q: term}));
        if (!response.ok) throw new Error("Lookup failed");
        const data = await response.json();
        if (id !== requestId || !popup.open) return;
        output.replaceChildren();
        if (!data.installed) {
          output.textContent = "No Yiddish dictionary installed.";
        } else {
          const suggestions = data.suggestions || [];
          if (!data.matches.length && !suggestions.length) {
            output.textContent = "No match. Try the full dictionary for other spellings.";
          }
          function render(row) {
            const heading = document.createElement("strong");
            heading.dir = "rtl";
            heading.lang = "yi";
            heading.textContent = row.word;
            const entry = document.createElement("p");
            entry.append(heading, " — " + row.data);
            const notes = [row.roman, row.grammar, row.reason].filter(Boolean);
            if (notes.length) {
              const note = document.createElement("small");
              note.textContent = notes.join(" · ");
              entry.append(document.createElement("br"), note);
            }
            output.append(entry);
          }
          for (const row of data.matches) render(row);
          if (data.matches.length === 20) {
            const note = document.createElement("small");
            note.textContent = "First 20 matches; see the full dictionary for more.";
            output.append(note);
          }
          if (suggestions.length) {
            const label = document.createElement("h4");
            label.textContent = "Possible dictionary headwords";
            const warning = document.createElement("small");
            warning.textContent = "Suggested roots, not confirmed translations of the original form.";
            output.append(label, warning);
            for (const row of suggestions) render(row);
          }
        }
      } catch (_) {
        if (id === requestId && popup.open) output.textContent = "Dictionary lookup failed. Try the full dictionary.";
      }
    }
    lookup.addEventListener("click", translateWord);
    textarea.addEventListener("keydown", event => {
      if (event.code === "Space" && event.shiftKey && !event.altKey &&
          !event.ctrlKey && !event.metaKey && !event.isComposing) {
        event.preventDefault();
        if (!event.repeat) translateWord();
      }
    });
  }
  textarea.addEventListener("keydown", (event) => {
    if (!enabled.checked || !event.altKey || event.ctrlKey ||
        event.metaKey || event.isComposing) return;
    const code = javaKeyCode(event.code || "");
    if (code === null) return;
    const key = String(code) + (event.shiftKey ? "S" : "");
    if (!Object.prototype.hasOwnProperty.call(map, key)) return;
    event.preventDefault();
    const insertion = map[key];
    textarea.setRangeText(insertion, textarea.selectionStart,
                          textarea.selectionEnd, "end");
    textarea.dispatchEvent(new Event("input", {bubbles: true}));
  });
})();
"""
