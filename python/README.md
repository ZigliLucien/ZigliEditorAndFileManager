# ZEFM — Python editor and file manager

ZEFM (Zigli Editor and File Manager) is a lightweight, local working
environment for text, LaTeX, Python, structured data and personal information.
The Python port retains the useful workflows of the original Java system
without requiring Java, a database server or an application framework.

**Status:** preparing for the 1.0 release. See
[RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md) for outstanding verification
and scope decisions. This is not a declaration of a stable 1.0 release.

## Quick start

Use a modern Python 3 installation (3.11 or newer recommended for a new
installation; the full minimum-version compatibility matrix has not been
verified). From the repository root:

```sh
cd python
python3 -m zefm --help
python3 -m zefm                       # Tk editor
python3 -m zefm notes.tex             # edit a file
python3 -m zefm -t notes.tex          # terminal editor
python3 -m zefm --mode files --root "$HOME"
python3 -m zefm --mode both
```

The editor opens named files, but creates a nonexistent file only when
saved. The browser service is local to the machine and its selected
filesystem root. Stop a standalone browser service with Ctrl-C;
closing the combined editor also stops its service.

For a convenient command, from the repository root (not python/):

```sh
chmod +x python/bin/zefm
mkdir -p "$HOME/.local/bin"
ln -s "$(pwd)/python/bin/zefm" "$HOME/.local/bin/zefm"
```

Ensure `$HOME/.local/bin` is on PATH. If a launcher already exists, inspect
it before changing it; existing /usr/local/bin/zefm installations need not
be replaced. The launcher resolves its symlink to the checkout. Update
an existing python-port checkout with `git pull --ff-only`, then restart ZEFM.

## Install only what you use

| Component | Requirements |
|---|---|
| Desktop editor | Python and Tkinter with a graphical display |
| Terminal editor | Python with curses and a terminal; no Tk display |
| Local browser file manager | Python standard-library HTTP service and a browser |
| DataFrame analysis | pandas, imported on demand |
| BibTeX analysis | pandas and bibtexparser 1.x (1.4.3 used in testing) |
| LaTeX compilation | LuaLaTeX; latexmk for optional automatic multi-pass builds |
| Advanced JSON queries | jq, installed separately |
| Markdown rendering and document PDF | Discount makepage/markdown and, for PDF, WeasyPrint as appropriate |

Use the same Python interpreter for optional packages as for the launcher:
```sh
python3 -m pip install pandas 'bibtexparser==1.4.3'
```

Only install these if you need DataFrame or bibliography analysis.
On distributions with externally managed Python, use the distribution's
packages or a virtual environment instead of modifying system Python.
A native Tk installation can be checked using `python3 -m tkinter`.
On Alpine Linux, install `python3-tkinter` for the desktop editor; no
graphical toolkit is needed for terminal-only use. On macOS use a
Python installation with compatible Tk support. Exact OS package versions
and older Python compatibility are still subject to release testing.

## Current workflows

- **Desktop editor:** tabbed buffers, UTF-8, undo/redo, search/replace,
  LaTeX outline and compilation, syntax highlighting and structural
  navigation for Python, JSON/JSONL and Markdown. File and folder choosers
  support mouse-wheel viewport scrolling without changing selection.
  Change Folder is independent of filename and extension filters.
- **Terminal editor:** `zefm -t filename`, a small curses editor with
  Emacs-style navigation, save, search, undo and redo. Status displays
  current/total lines and column, for example `Ln 245/1280 Col 17`.
  Ctrl-G accepts a one-based line number, `$` for the last line, or
  `-10` for ten lines before the last. The final editable blank line
  counts when the document ends in a newline.
- **Browser file manager:** GoFM-style directory browsing, sort/filter,
  pagination, text/PDF viewing, Quick Edit, file operations and notes.
  Ordinary filename clicks stay in the current tab. Ctrl/Cmd-click,
  middle-click and the new-tab context actions allow independent tabs.
- **Data:** DataFrame views of CSV, JSON, JSONL and BibTeX, with filtering,
  sorting, column and row selection, grouping by value/year/month,
  statistics, row totals/means, transposition and export. Nested JSON
  arrays can be selected by a simple record path (e.g. .feed.entry).
  Managed JSON databases support creating fields and rows, record import,
  row editing/deletion and backups. Print views support tables, lists
  and 30-per-sheet address labels. Ordinary files remain the storage.
- **Calendar and diary:** local calendar, ICS import/export, diary entries
  and search. No external calendar service is required.
- **Language tools:** Unicode insertion, Alt keymaps, dictionaries and RTL
  browser editing. Tk's text widget has bidi limitations; use the browser
  workflow where appropriate. Original lexical dictionary recovery and
  comprehensive mixed-direction testing remain separate tasks.

## Testing and documentation

From python/:

```sh
python3 -m unittest discover -s tests -v
```

Tk GUI tests need a display; a headless run may skip them. External
programs and browser behavior require additional live smoke tests.

- [Release checklist](RELEASE_CHECKLIST.md)
- [Browser file manager](BROWSER_FILE_MANAGER.md)
- [Port status and historical development notes](PORT_STATUS.md)
- [Process map](PROCESS_MAP.md)
- [Dictionary migration](DICTIONARY_MIGRATION.md)

---

## Historical development notes (v6 onward)

The following entries record the incremental port. Statements about
missing features, old requirements, wheel selection, default behavior
and experimental status describe their respective versions, not the
current feature set. Where they conflict, use the current overview above.


## Minimal terminal editor (experimental)

For quick editing in a console or over SSH, without Tk, X11 or menus:

```sh
zefm --terminal hello.tex
# equivalent:
zefm -t hello.tex
```

This is intentionally a small, single-file `curses` editor, **not a vi
replacement**. It provides typing, Enter, Backspace/Delete, arrow keys,
Home/End, Page Up/Down, Ctrl-A (start of line), Ctrl-E (end of line),
Ctrl-B (backward), Ctrl-F (forward), Ctrl-P (previous line),
Ctrl-N (next line),
Ctrl-D (delete forward), Ctrl-K (kill to end of line or remove newline),
Ctrl-Y (yank killed text), Ctrl-S (save), and Ctrl-Q (quit; press again to
discard unsaved edits). Ctrl-X is a prefix: Ctrl-X Ctrl-S saves and
Ctrl-X Ctrl-C quits. Ctrl-_ (or Ctrl-Z) undoes the last edit, and
Ctrl-X Ctrl-R redoes it. Ctrl-G prompts for a one-based line number;
Ctrl-R searches backward, while Ctrl-X Ctrl-F searches forward.
Matches are displayed incrementally as the search text changes.
Enter with an empty search repeats the last search; Escape cancels and
restores the original cursor location.
Undo retains up to 100 editing operations.
No Vim modes, menus, highlighting, or advanced
search. Files are written using the existing atomic UTF-8 save helper;
an absent filename is created only on Save. The terminal session blocks
until quit, and the screen is restored by `curses.wrapper`.

To make this mode the external editor for terminal programs:

```sh
export EDITOR='zefm --terminal'
export VISUAL='zefm --terminal'
```

`zefm hello.tex` still launches the full Tk editor as before.

## Command-line editor and Midnight Commander integration

The editor accepts filenames, including new files:

```sh
python3 -m zefm hello.tex
python3 -m zefm first.py second.json
```

CLI filenames take precedence over the remembered startup file. Relative filenames
are resolved against the current shell directory. Existing files are opened;
a nonexistent file opens an empty, named buffer, but is **not created until Save**.
With no filename, the normal last-edited-file restore behavior remains. The process
runs Tk's main loop until the window exits, so callers such as Midnight Commander
can wait for editing to finish. File names are allowed in editor or both mode,
not in files-only mode.

For the `zefm` command, in your local checkout:

```sh
chmod +x python/bin/zefm
sudo ln -s "$(pwd)/python/bin/zefm" /usr/local/bin/zefm
zefm hello.tex
```

If a symlink already exists, review it before replacing it. The wrapper resolves
its own symlink and imports the corresponding local ZEFM Python source directory.
It requires an installed Python 3 and Tkinter; X11/desktop environment must be
available when called from a terminal file manager.

To use as an external editor in Bash or Zsh:

```sh
export EDITOR=zefm
export VISUAL=zefm
```

Put these exports in your shell startup file to make them permanent. In Midnight
Commander, disable its internal editor if necessary so F4 invokes the external
`EDITOR`. ZEFM stays running until its editor window closes; closing the window
returns control to Midnight Commander.


On Alpine: `apk add python3 python3-tkinter unzip`

From the extracted directory: `python3 -m zefm.editor.gui.tk_editor`

Implemented preview: multiple tabbed buffers, UTF-8 open/save/save as,
clipboard, native Tk undo/redo, find/find next, replace-all (literal,
case-sensitive), revert, close buffer, dirty tabs, cursor status. Some
legacy menu commands remain explicit placeholders. This is not a complete
port of TPEditorX. See PROCESS_MAP.md and PORT_STATUS.md.

Tests: `python3 -m unittest discover -s tests -v`
\nV10: Query Replace offers clickable buttons if popup key focus is unreliable. Basic .properties import via zefm.config_import.import_properties(source,target); review unusual Java escaping manually.\n
V11 hybrid Vim search:
- Ordinary typing remains the default. Press Esc in the text widget for NORMAL command mode.
- In NORMAL mode: / forward regex, ? backward regex, n repeat, N opposite, : substitution, i resumes typing.
- :s/pat/repl/ current line; :%s/pat/repl/g whole buffer; c confirms with y/n/!/q; i ignores case.
- Regex syntax is Python re, not full Vim regex syntax. Capture replacements use \\1, \\2.
- Query-replace popup from earlier versions remains available. GUI behavior requires live Alpine verification.

V13 maintenance: fixed missing pathlib.Path import (used for tab titles and Revert);
added :noh / :nohlsearch to clear search highlighting; added regression tests for
regex capture replacements, case-insensitive confirmation and line-scoped substitution.
Ordinary typing remains default. Existing search/replace/quit behavior preserved.

V14 configuration: see config/README.md. From project root, use
`python3 -m zefm.config_import old.properties config/imported.json`.
Edit config/keyboard.json only to override known menu command shortcuts.
The original Java-derived mapping remains default; v13 search and replace
are not intentionally modified. GUI shortcut override requires app restart.

V15 buffer modes: config/modes.json is the validated UTF-8 registry. Detection: manual override > exact filename > extension > shebang/XML declaration > plain text. Each open tab stores its own mode; use Mode > Select Buffer Mode... to override without renaming. Mode shown in status line. This version supplies metadata and indentation preferences only; highlighting, automatic indentation, Run, validation, and preview are NOT yet attached. Natural-language dictionaries remain separate.

V16: Tab inserts indentation according to the current buffer mode (spaces or a
literal tab); an active selection retains Tk's native Tab behavior. Mode >
Validate Buffer checks JSON with line/column diagnostics. No external command
execution or syntax highlighting is claimed. Ordinary typing and Vim search
remain unchanged.


V17 JSON structural tools (Mode menu):
- Show jq Path at Cursor / Copy jq Path: uses source-offset structural parsing.
- Validate JSON; Run jq on Buffer: prompts for a filter and passes unsaved buffer
  through subprocess argv with stdin, captured output and 10-second timeout.
  jq must be installed separately (Alpine: apk add jq). Results open in a new tab.
- JSON paths use jq notation; Python json decoding is used for strict validation.
- Mode-specific Tab insertion is now actually wired to Tk.
- These features have headless tests; GUI needs live Alpine verification.

V18:
- JSON cursor path now includes object key spans and whitespace between key and value.
- Native Python JSON value-at-path and formatting use the current unsaved buffer.
  The path evaluator is intentionally limited to simple paths, not full jq.
- External jq remains available as an explicitly labeled optional command.
- Run > Trace is presented as Debug Python (original Ctrl+O retained). It launches
  interactive pdb in xterm for a SAVED Python-mode buffer. Alpine: apk add xterm.
  This debugger requires a terminal, but not Java or an external debug library.
- 41 automated tests pass; GUI changes require Alpine verification.

V19: JSON parent/next sibling/previous sibling navigation in Mode menu, jq path displayed automatically in JSON status line. No extra utilities required. Source offset indexing is headless-testable. GUI requires Alpine verification.

V21: File dialogs start in the configured home directory (~ by default). File > Set Working Directory... changes the dialog directory without changing process cwd. With remember_last_directory=true, successfully opened/saved files update the dialog directory for this session. Settings live in config/zefm.json; last directory is not persisted between sessions.


V23: successful File > Save / Save As now shows persistent `Saved: filename`
in the status bar until the next edit. The tab's leading `*` disappears
on successful save and returns after modification. A failed/cancelled save
does not report success. Status feedback is maintained separately per tab.

### Retired legacy functionality (v24)
The old TXML, HXML, JXML, and CLSV modes are intentionally excluded. The Utils menu operations Remote Save, Remote Edit, Upload, and FTP are also excluded from the Python port. Local file operations, ordinary XML and HTML modes, and the planned local browser/editor integration remain in scope.


## V25 Unicode and fonts

Unicode menu: enter a Unicode code point or browse a bounded range (double-click
a named character to insert). Fonts menu: choose from installed Tk/X11 families,
set point size, toggle bold or italic. All tabs share the editor font; no font
files are bundled. Glyph availability depends on fonts installed on the host.
Tk GUI needs live verification on Slackware.


V26: Unicode > Search Unicode Names... searches Unicode character names and inserts selected characters. Results limited to 200.

### Version 27: Unicode and font usability

- Fonts > Choose Font Family offers case-insensitive filtering and a live
  preview of Latin, Greek, mathematical symbols, and Hebrew/Yiddish.
- Apply commits the selection; Cancel leaves the current font unchanged.
- Unicode > Common Symbols provides quick insertion buttons for common
  mathematical, Greek, and typographic characters.
- Font availability and glyph coverage depend on the Linux font installation.
- GUI interactions need testing on Slackware; automated headless tests cover
  the existing non-GUI components.

### Version 28: faster Unicode browsing and font preview

- Unicode > Browse Common Blocks provides direct browsing of Hebrew/Yiddish, Greek,
  mathematical operators, arrows, and Latin-1 without manually typing a range.
- Font chooser previews **size, bold, italic, and family together** before applying.
- Cancel leaves the editor unchanged, and the applied font settings affect all tabs.
- This build does not include any font files or change Unicode input methods.

### Version 29: Recent Files and Unicode character inspection

- **File → Recent Files** remembers up to 12 opened or saved file paths across
  restarts, in `~/.config/zefm/recent_files.json`. The list is most-recent-first,
  deduplicated, and can be cleared. Existing buffers are reselected instead
  of duplicated. Missing files can be removed by confirmation.
- **Unicode → Describe Character at Cursor** displays the Unicode code point,
  official Unicode name, and (where applicable) its combining class in the
  status line. This is particularly helpful with Yiddish combining marks.
- The font preview was enlarged slightly, with more Yiddish marks to check
  installed font coverage. This does not install fonts or configure input methods.
- The GUI changes require live verification on Slackware.


## v30: Fonts, Unicode, Notes decision

- Font selections persist at `~/.config/zefm/font.json`. The chooser, direct size
  setting, bold and italic toggle all save settings. Corrupt/missing preferences
  restore default font; no font files are bundled. Font availability depends on
  the local Tk/X11 installation.
- `Unicode → Describe Character Sequence at Cursor` identifies the base code point
  and contiguous Unicode combining marks (helpful for Hebrew/Yiddish niqqud and
  other combining accents). This is a codepoint sequence inspector, **not** a full
  grapheme-cluster segmenter; ZWJ emoji and noncombining modifiers are excluded.
- **Notes**: preserve the existing Java/browser email annotation semantics until
  the email download/render pipeline is audited. Do not yet reimplement the generic
  per-word editor popup, nor erase historic notes. Future path: email-bound
  annotations stored alongside the downloaded-message metadata, with stable
  message IDs and safe HTML display. No Notes menu is claimed in this release.

### v31: macOS testing and email notes foundation

- Keyboard shortcuts now load from the package's `config/keyboard.json` even when
  ZEFM is launched from `~` or another working directory.
- On macOS, when no font preference file exists, Menlo is the initial family;
  existing font preferences remain authoritative.
- `zefm.storage.email_notes.EmailNotes` provides UTF-8, atomic, local notes
  indexed by email Message-ID. This is a **storage foundation only**: browser
  integration and annotation popup are not implemented yet.

**Mac launch** (from the extracted project root, with Python 3 and Tkinter):

```sh
python3 -m tkinter
python3 -m unittest discover -s tests -v
python3 -m zefm.editor.gui.tk_editor
```

The macOS window manager may render menus at the top of the screen; test
Command+O/S alongside the menu accelerators.

### v32 macOS clipboard correction
On macOS, use Tk Aqua native Command+C/X/V/Z bindings for Copy/Cut/Paste/Undo/Redo; do not register duplicate app-level global shortcuts. File commands such as Command+S/O remain explicitly bound. Linux Ctrl shortcuts are unchanged.


V33: Escape toggles NORMAL search-command mode and INSERT editing mode.
The status line displays the current mode. `i` remains an optional way to
return to editing. Escape inside an active search prompt cancels the prompt
first; Escape in the editor then switches modes.


## v34 multilingual editing
**Language → System Default / French / Yiddish** sets a ZEFM dictionary language for the current buffer; it does **not** switch macOS/Linux keyboard input sources. **Language → Expand Dictionary Shortcut at Cursor** explicitly expands the longest matching shortcut immediately before the cursor. The illustrative French dictionary contains `coeur` → `cœur`; Yiddish mappings remain unpopulated pending the original dictionary. System input methods remain available and are not intercepted. See `dictionaries/README.md`.


## v35 migration overview

See `SYSTEM_OVERVIEW.md` for the whole-system architecture, the legacy database
metadata inventory, and the original keymap reader. No MyISAM extraction yet.

## v36: original Alt keymaps (source-guided)

Use **Language → Alt Keymaps (per buffer)** to select French, Yiddish, Greek,
Polish, Russian, or Assamese; **System keyboard (off)** restores your usual
operating-system input method. Selection is per tab and is off by default.
In INSERT mode, use **Alt + letter** and **Alt+Shift + letter** following the
original Java `Alphabet.java` mapping; press ESC to enter/leave command mode.
For example, French Alt+E inserts `é`, Yiddish Alt+B inserts `ב`, and
Yiddish Alt+Shift+I inserts `אי`. ZEFM does not change the operating-system
keyboard layout or dictionary language when switching its Alt keymap.

On macOS, Option/Alt may be handled by the operating system as a dead key or
compose sequence; the editor-local mapper is experimental there. Use the
native system input source instead if chords do not reach Tk as Alt events.
On X11, window-manager Alt shortcuts may take precedence. The original
`English.keymap` duplicates Greek and is intentionally hidden from the menu.

Legacy keymap payloads are interpreted according to source in
`ZEdit_ZEFM_src.jar/Alphabet.java`: values shorter than seven digits are a
single decimal Unicode point; eight-digit values are pairs of four-digit
Unicode values. Source archives are reference material, not included in this
binary-independent Python distribution.

### Version 37: Original word-attached Notes

Notes > Annotate Selected Word / Word at Cursor... saves an annotation for the
word in a **saved** file without modifying its text. Notes > Notes for Current
File... lists and reopens the annotations. Supports Unicode combining marks.
The local private store is under ~/.local/share/zefm/word_notes.json by default
(or `$XDG_DATA_HOME`).

For migration from the original MyISAM tables, see
`NOTES_AND_DB_MIGRATION.md`. A separately restored database can be exported
once with optional PyMySQL; the final ZEFM editor does not require SQL.
Historical database records are **not** packaged into this ZIP.

### v38 — keymap reference and lexical dictionary migration

**Language → Show Keymap / Keyboard Reference...** displays the original
French/Yiddish/Greek/etc Alt mappings. Filter by key, Unicode character,
or name; insert a selected character, copy the table, or activate the keymap.
The installed original `.keymap` files remain unchanged. The system keyboard
is unaffected, and the custom map stays off unless enabled for a buffer.

**Language → Look Up Word in Dictionary...** reads original lexical dictionary
entries after import; this is different from the existing dictionary-shortcut
expansion command. Dictionary records are imported from a verified JSONL
SQL export into private, per-language UTF-8 JSONL files. See
`DICTIONARY_MIGRATION.md` for commands and limitations. The original raw
MyISAM files have not been restored or converted. The browser/quick-editor
subsystem remains the next major development stage.

## v39: Local browser / file manager (source-guided by ServPakDir)

**File → Open Local File Manager in Browser...** starts a loopback-only HTTP
browser rooted at your chosen working directory. It supports directory listings,
UTF-8 text previews, downloads, up-to-1 MiB UTF-8 Quick Edit with explicit
save/conflict detection, and read-only browser views of the word-attached Notes
already stored by the desktop editor. Standalone use:

```sh
python3 -m zefm.server.http --root "$HOME"
```

No SQL, external command handlers, FTP, or remote editing is exposed. The
browser does **not** yet open a desktop editor tab or synchronize modified
buffers after Quick Edit. See `BROWSER_FILE_MANAGER.md` for use, safety scope,
and precise source references.

### v40 — Notes save controls (desktop and browser)

- Desktop Notes popup: Save Note toolbar at the top so it remains visible with
  large fonts or a small display; Ctrl+S / Command+S saves the note.
- Confirm before discarding unsaved note edits; main editor shows saved status.
- Browser Notes: Add Note and Edit note now open editable UTF-8 forms, with a
  visible Save Note button and confirmation page. Browser and editor use the
  same Notes store. Stale note edits are rejected rather than overwritten.
- Test: `python3 -m unittest discover -s tests -v`.


## v44: local email archive browser

The File menu now includes **Open Local Email Archive in Browser...**.
It reads existing Maildir folders via Python's email parser (read-only), and
shows recent messages as escaped text with no active HTML or attachments.
Annotations for a message can be added through **Notes for this message**
and are stored separately from the original email using WordNotes.
The original getmail/DavMail and Python-generated HTML index are unchanged.
See [MAIL_ARCHIVE.md](MAIL_ARCHIVE.md) for local account configuration and
the standalone browser command. Never commit real mail data.

## v45: Yiddish / Hebrew RTL editing

Choosing Yiddish in either the Language selector or the per-buffer Alt keymaps
right-aligns the Tk editor's paragraphs. This is only **alignment**: Tk 8.6/X11
cannot guarantee correct Unicode bidirectional visual order or RTL cursor motion.

For accurate RTL text entry and mixed Hebrew/Latin/numeric layout, save the file
and choose **File → Edit Current File RTL in Browser...**. The local browser
uses its native `dir="rtl"` textarea; Save writes logical-order UTF-8 text
with the usual digest and CSRF safeguards. External-change notification from
v43 then lets you Reload from disk in the Tk editor. The browser uses the
system's input method or paste, not ZEFM's Tk-only Alt keymaps.

The normal file-browser listing also offers **RTL edit**. See
[BROWSER_FILE_MANAGER.md](BROWSER_FILE_MANAGER.md) for details.

## v46 — Yiddish Alt keymap with actual right-to-left browser editing

Tk 8.6 on X11 cannot place successive Yiddish glyphs leftward just by
right-aligning the text widget. For correct RTL entry, use the saved
file's **Language → Edit Yiddish RTL in Browser (Alt keymap)...** or
**File → Edit Current File RTL in Browser...** command.

The local browser RTL editor now loads `legacy_keymaps/Yiddish.keymap`
and enables its original Alt/Alt+Shift combinations by default, e.g.
Alt+B → ב and Alt+Shift+I → אי. A checkbox disables the mapping to
use the operating-system keyboard. The native browser renders text RTL;
files retain standard logical UTF-8 sequence. Save in the browser and
use ZEFM's external-file change Reload control to update the desktop tab.

## v47 — local ServPakDir FileOps increment

The browser file manager can now **Create folder** and **Copy...** a file
within the current directory. Both operations stay inside the selected root,
require a session CSRF token, reject path traversal, and never overwrite
existing files. Copying supports binary files to 64 MiB and preserves their
permissions. Rename, move and delete are deliberately not exposed yet.
See [BROWSER_FILE_MANAGER.md](BROWSER_FILE_MANAGER.md) for details.

## v48 — original ZEFM listing design, rebuilt without XML/XSLT

The Java-to-Python browser file manager now offers the original visual
listing design from `lister.xsl`, `locxsorter.xsl`, `listing.css`,
`listing.js`, `Xlster.java` and `XCommands.java`, reconstructed as
plain HTML/CSS/JavaScript with a small read-only `/api/files` JSON endpoint.

Choose **File → Open Local File Manager in Browser...** in the Tk editor to
open the styled interface. The existing plain Python listing remains at
`/` or via **Basic listing** in the new page. Styled listing preserves
the original directory matrix, pastel striped filename/notes table,
sort/clock controls, colored file-operation radio buttons, and pagination.
Move/delete and old unported utilities are shown disabled, not executed.

See [ORIGINAL_LISTING_DESIGN.md](ORIGINAL_LISTING_DESIGN.md) for a source
crosswalk, design details and known differences.

## v49 — GoFM page navigation port

Pagination now follows the original GoFM.java and Xlster.java approach:
**Top**, **Bottom**, **Previous**, **Next**, `Listing N of M`, and a
progressively growing row of short page descriptors. Standard sorting
uses 25 files per page; **File Type** uses one page per extension, just as
the old Xlster constructed its XML HEADER sections. Page numbers use
1-based `/listing?path=...&page=N` links that work with browser
Back/Forward. The directory grid stays visible above the file table.
See ORIGINAL_LISTING_DESIGN.md for the Java-source comparison.

## v50 — native browser PDF viewing

PDF filenames in the original-style listing now open the browser's built-in
PDF viewer in **View** mode. The local server sends `application/pdf`
with `Content-Disposition: inline` and supports single HTTP byte ranges
for PDF page seeking. The existing **Download** route still offers a
download, while text files continue to open in the standard HTML view.

PDF previews are limited to 128 MiB and require a PDF header. Requests
remain confined to the current loopback filesystem root; no external PDF
software or subprocess is invoked. Viewer availability depends on the
browser's own PDF settings. See BROWSER_FILE_MANAGER.md for details.

## v51 — renaming in the original ZEFM listing

Select the **rename** operation and click a file in the styled browser
listing, or use **Rename...** in Basic listing. The operation stays in the
same directory, refuses to replace an existing file, and migrates the
file's associated word Notes to its new filename. When launched from
the desktop editor, an open file must be closed before renaming. This
increment does not expose move or delete operations. See
[BROWSER_FILE_MANAGER.md](BROWSER_FILE_MANAGER.md) for safety limits.

## v52 — context-preserving GoFM navigation

The original-style listing keeps its directory, page, sort and filter after
opening files or using Notes, Copy and Rename. Return links from forms
restore the same view. PDFs opened from the styled listing appear in a
separate tab so the listing stays where you left it. Search/filter typing no
longer adds a Back-history entry for every character.

## v53 — original ZEFM filename click behavior

Left-click a filename to open its natural browser representation (PDF or
rendered HTML; other text formats in the text viewer). Right-click or use
Shift+F10 for the original file operations menu: View, Copy, Rename, Edit,
Quick Edit and Notes. This preserves the styled listing while making
ordinary browsing natural again. HTML previews use confined static assets
and sandbox restrictions for untrusted local pages.

## v54 — smaller ZEFM listing and Move file

The original-style web listing is now scaled to 85% on desktop browsers,
preserving the original colors and layout. Right-click a filename and
choose **Move** to place it in another existing directory beneath the selected
root, retaining its associated Notes. No overwrites or cross-filesystem
moves are allowed. The original Basic listing also provides **Move...**.
See [BROWSER_FILE_MANAGER.md](BROWSER_FILE_MANAGER.md).

## v55 — Markdown preview and LaTeX/Markdown PDF building

Left-click Markdown (`.md`/`.markdown`) in the original-style listing
to see a sandboxed HTML rendering made with **Pandoc** (or escaped source
when Pandoc is unavailable). Left-click `.tex` to view its text source.

Right-click either Markdown or TeX and choose **Compile PDF**. ZEFM
opens a separate browser build tab; press **Compile and view PDF**.
It uses Pandoc with LuaLaTeX for Markdown, or LuaLaTeX for TeX.
The tab shows compilation status/errors and opens the newly generated
PDF on success. PDF output is under the source directory's
`.zefm-build` folder. Required external programs must be installed
and on `PATH`; compile only trusted documents. See
[BROWSER_FILE_MANAGER.md](BROWSER_FILE_MANAGER.md) for safeguards.

## v56 — Discount makepage for Markdown (supersedes v55 Pandoc)

Markdown left-click preview now prefers Discount's `makepage` to produce
the complete HTML document, retaining the original ZEFM/GoMD convention
(`latex` and `nostyle` flags). If `makepage` is absent, ZEFM tries
Discount's `markdown` CLI and wraps its fragment as HTML. Raw embedded
HTML is disabled by the `nohtml` flag and the browser keeps its restrictive
HTML sandbox. If neither tool exists, an escaped source view is displayed.

Markdown **Compile PDF** no longer uses Pandoc. It converts Markdown to
HTML with Discount and, if installed, uses **WeasyPrint** to generate PDF.
The existing LuaLaTeX pipeline for `.tex` is unchanged. On Slackware,
check `command -v makepage` and optionally `command -v weasyprint`.

## v58 — MathJax filter without Perl or jQuery

The Markdown browser presentation now incorporates the original
`makepage | mathjaxfilterr` processing as Python:
Discount renders Markdown, server-side Python formats theorem/equation
structures, and a small Python filter injects modern MathJax scripts
before `</head>`. The MathJax configuration is served locally;
the renderer itself currently uses the HTTPS jsDelivr CDN.

Mathematical inline delimiters `$…$` and `\\(…\\)`, and display
delimiters `$$…$$` and `\\[…\\]` are supported. The preview
runs in an isolated browser sandbox; normal HTML pages still disallow
scripts. No jQuery or remote legacy MathJax 2 APIs are required.

## v59 — choose editor, file manager or both at startup

Use the new common launcher from `python/`:

```sh
python3 -m zefm --mode editor
python3 -m zefm --mode files
python3 -m zefm --mode both
```

`editor` is the default when `--mode` is omitted. `files` runs
only the local HTTP file manager and opens the original-style GoFM
listing in your default browser; it does **not** create a Tk window.
`both` starts the Tk editor and the browser listing from the same
process, sharing one local file-manager service, editor-open callbacks,
Notes and file-in-use checks. The server closes when the editor exits.

For `files` and `both`, use `--root DIR` to choose the browser
root and `--port N` to use a particular loopback port (default
automatic). `--no-browser` starts the service without opening a tab;
the standalone mode prints the address. In `both` mode the root
defaults to the editor's configured working directory; in `files`
mode it defaults to your home directory.

The existing commands are preserved:

```sh
python3 -m zefm.editor.gui.tk_editor
python3 -m zefm.server.http --root ~/Documents
```

Type `python3 -m zefm --help` for complete options.

## v60 — wheel file chooser and Yiddish RTL shortcut

File → Open and File → Save As now use a Tk file chooser with a list whose
mouse wheel **moves the current selection** and scrolls it into view.
Linux/X11 Button-4/Button-5, Windows MouseWheel and macOS wheel deltas are
handled. Double-click a directory to enter it, use **Up** to return to
the parent, or select a filename and press Open/Save. The chooser sorts
directories first and files by name. No external toolkit dependency.

The Tk editor now has an **RTL Browser** shortcut at the bottom right.
Yiddish text remains stored in its normal logical Unicode order. Tk 8.6
on X11 does not properly implement bidirectional glyph layout in a Text
widget, so merely right-aligning text cannot correct its on-screen
character order. The shortcut opens the already-working local HTML
RTL editor for the saved file, with correct browser bidirectional
typesetting and its existing save/reload protections. Save the current
Tk buffer before opening the RTL browser editor. This is a supported
workaround, not an implementation of native Tk BiDi editing.

## v61 — mouse-wheel file selection and standalone browser navigation

The editor's Open/Save As chooser now accepts wheel events over the file
list, scrollbar or its surrounding panel. On Slackware X11, Button-4/5
events advance the highlighted file by one row; the row is made visible
and its filename updated immediately. MouseWheel events also work on
macOS/Windows. Use double-click to enter a folder or Up to return.

The browser file manager (`python3 -m zefm --mode files`) has explicit
**Home** and **Up** directory controls in addition to its GoFM
breadcrumbs. The **Top** page control has one click action, and the
current URL is corrected if a requested page has been clamped because
the directory contents or filter changed. Previous/Next/Bottom and
browser Back/Forward remain available, without needing Tk.
