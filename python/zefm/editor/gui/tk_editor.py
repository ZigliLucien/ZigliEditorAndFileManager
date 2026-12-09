"""Tkinter/ttk desktop adapter for the ZEFM editor.

Run: python3 -m zefm.editor.gui.tk_editor
Each tab has a TPEditor controller and a Tk Text widget. Tk's undo manager
handles typed input; controller handles the three explicit clipboard commands.
"""
import sys
import re
import tempfile
from uuid import uuid4
from queue import Queue, Empty
from urllib.parse import urlencode
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog, font as tkfont
from ..model import Buffer
from ...config import load as load_config
from ..working_directory import WorkingDirectory
from ..external_changes import disk_signature, changed_on_disk, ExternalChangeDismissals
from ..recent_files import RecentFiles
from ..startup_file import last_recent_buffer
from ..cursor_positions import CursorPositions
from ..latex_outline import latex_outline
from ..python_outline import python_outline
from ..code_delimiters import code_matching_delimiter
from ..browser_launcher import open_browser
from ..syntax_highlight import (COLORS, MAX_CHARS, syntax_spans, latex_match,
                                latex_environment_match, latex_math_match,
                                latex_issues, latex_matching_delimiter)
from ..latex_master import resolve_latex_master
from ..latex_master_preferences import LatexMasterPreferences
from ..latex_diagnostics import parse_latex_errors
from ..synctex_forward import synctex_page, pdf_page_uri
from ..pdf_viewer import PdfViewerPreference, launch_okular
from ..inverse_synctex import InverseSynctexServer
from ..run_commands import RunCommands, execute_command
from ..shell_command import parse_shell_command, run_shell_command
from ..terminal_launcher import open_terminal
from ..latex_engine_preferences import LatexEnginePreference, ENGINES
from ..print_preview import write_print_preview
from ..clickpad import PALETTES, palette_for
from ..font_settings import read_font, write_font
from ..interface_settings import read_interface, write_interface, DEFAULT_INTERFACE
from ..language_tools import LANGUAGES, language_dictionary, expand_suffix
from ..legacy_keymaps import read_keymap,translation
from ..keymap_view import mapping_rows, mapping_text
from ...storage.lexicons import default_lexicon_dir, lookup_lexicon, language_entries, search_french
from ...storage.word_notes import WordNotes, word_at
from ..tp_editor import TPEditor
from ..shortcut_config import load_menus
from ..modes import ModeRegistry
from ..json_path import paths_at, navigate, locate_path, jq_path, record_at
from ..json_records import record_bounds, record_index, adjacent_record, outline_rows
from ..json_tools import parse_simple_path, value_at_path, format_json
from ..mode_tools import validate_json, validate_json_details, indentation
from .tk_clipboard import TkClipboard
from .file_chooser import choose_file, choose_folder
from .keyboard_policy import install_editor_shortcut

class Window:
    def __init__(self, root=None, startup_files=None):
        self.root = root or tk.Tk()
        self.root.title("ZEFM Python editor (preview)")
        self.interface_settings_path = (
            Path.home() / ".config" / "zefm" / "interface.json")
        self.interface_size = read_interface(self.interface_settings_path)["size"]
        self._configure_interface_fonts()
        self.tabs = ttk.Notebook(self.root, style="Zefm.TNotebook")
        # Pack the notebook after bottom controls so resizing cannot unmap the
        # Save/status row when the Text widget requests a large minimum size.
        self.font_settings_path=Path.home()/".config"/"zefm"/"font.json"
        font_options=read_font(self.font_settings_path)
        # Prefer a native-looking monospace font on macOS, but preserve saved preferences.
        if sys.platform=="darwin" and not self.font_settings_path.exists():
            font_options["family"]="Menlo"
        self.editor_font=tkfont.Font(root=self.root,**font_options)
        self.views = {}
        self.print_preview_directory = None  # Created only for explicit Print.
        self.line_gutters = {}  # Tab -> (Canvas, enabled), never edits file contents.
        self._highlight_jobs = {}  # Debounced, per-tab presentation only.
        self.saved_messages = {}
        # Disk-synchronized text; a delayed Tk <<Modified>> is not an edit.
        self.saved_snapshots = {}
        self.latex_masters = {}  # Per-tab overrides loaded from local preferences.
        self.latex_error_lists = {}  # Log-tab -> (diagnostics, next index, master).
        self.last_latex_log_tab = None
        self.last_latex_log_source = None
        self.recent_latex_logs = {}  # Master Path -> last completed build result.
        self.latest_latex_log_tabs = {}  # Master Path -> tab showing latest result.
        self.latex_master_preferences = LatexMasterPreferences()
        self.disk_signatures = {}
        self.external_dismissals = ExternalChangeDismissals()
        # Tab IDs with unacknowledged external disk revisions; text is untouched.
        self.external_changed_tabs = set()
        settings=load_config(Path(__file__).resolve().parents[3] / "config/zefm.json")
        self.working_directory=WorkingDirectory(settings["home_directory"],settings["remember_last_directory"],
            state_path=Path.home()/".config"/"zefm"/"session.json")
        self.mode_registry = ModeRegistry.load(Path(__file__).resolve().parents[3] / "config/modes.json")
        self.buffer_modes = {}
        self.buffer_languages = {}
        self.buffer_keymaps = {}
        self.keymap_dir=Path(__file__).resolve().parents[3] / "legacy_keymaps"
        self.available_keymaps={p.stem:p for p in self.keymap_dir.glob("*.keymap")}
        self._keymap_cache={}
        self.dictionary_dir=Path(__file__).resolve().parents[3] / "dictionaries"
        self.word_notes = None  # Initialized when first used; storage errors are displayed.
        self.local_browser = None  # Start only on explicit File menu request.
        self.mail_browser = None  # Separately scoped local Maildir reader.
        self.browser_open_requests = Queue()
        self.browser_saved_requests = Queue()
        self._compile_results = Queue()
        self.latest_synctex_pdfs = {}  # Master path -> matching fresh preview PDF
        self.latest_latex_pdfs = {}  # Master path -> last successful PDF preview
        self.inverse_synctex = InverseSynctexServer()
        self._inverse_synctex_poll_id = None
        self.pdf_viewer = PdfViewerPreference()
        self._synctex_results = Queue()
        self._synctex_busy = False
        self._synctex_poll_id = None
        self.run_commands = RunCommands()
        self.latex_engine_preference = LatexEnginePreference()
        self._run_results = Queue()
        self._run_busy = False
        self._run_poll_id = None
        self._compile_running = False
        self._compile_poll_id = None
        self._browser_open_paths = frozenset()
        self.browser_poll_id = None
        self.recent_files = RecentFiles()
        self.cursor_positions = CursorPositions()
        self._last_active_tab = None
        self.recent_menu = None
        self.search_term = ""
        self.vim_normal = False
        self.vim_direction = 1
        self._vim_pending = ""
        self._json_record_cache = {}
        self.status = tk.StringVar(value="Ready")
        self.status_bar = ttk.Frame(
            self.root, style="Zefm.Status.TFrame", padding=(7, 6))
        self.status_bar.pack(side="bottom", fill="x")
        # Clear upper boundary: the previous thin bottom border effectively
        # disappeared on some Linux ttk themes.
        self.status_divider = tk.Frame(
            self.root, height=3, background="#64748b")
        self.status_divider.pack(side="bottom", fill="x")
        self.status_divider.pack_propagate(False)
        # Reserve visible space for Save/RTL regardless of the length of the
        # cursor/mode/JSON status text. A long packed label previously hid both.
        self.status_bar.columnconfigure(0, weight=1)
        self.status_detail_label = ttk.Label(
            self.status_bar, textvariable=self.status, anchor="w",
            width=1, style="Zefm.Status.TLabel")
        self.status_detail_label.grid(row=0, column=0, sticky="ew", padx=(5, 4))
        self.save_indicator = tk.StringVar(value="")
        self.save_indicator_label = ttk.Label(
            self.status_bar, textvariable=self.save_indicator,
            anchor="e", width=26, style="Zefm.Save.TLabel")
        self.save_indicator_label.grid(row=0, column=1, sticky="e", padx=(4, 6))
        # Keep the existing RTL browser shortcut at the bottom-right.
        ttk.Button(self.status_bar, text="RTL Browser",
                   command=self.edit_current_file_rtl).grid(
                       row=0, column=2, sticky="e", padx=(0, 5), pady=2)
        # A nonmodal warning above the status line; it never replaces user edits.
        self.external_notice_text = tk.StringVar()
        self.external_notice = ttk.Frame(self.root, padding=(6, 4))
        ttk.Label(self.external_notice, textvariable=self.external_notice_text, wraplength=500).pack(
            side="left", fill="x", expand=True)
        self.external_reload = ttk.Button(
            self.external_notice, text="Reload from disk...", command=self._reload_external)
        self.external_reload.pack(side="right", padx=4)
        ttk.Button(self.external_notice, text="Dismiss this change",
                   command=self._dismiss_external).pack(side="right", padx=4)
        self.noticed_signature = None
        self.disk_poll_id = None
        self.command_bar = ttk.Frame(self.root)
        self.command_label = ttk.Label(self.command_bar, text="/")
        self.command_label.pack(side="left")
        self.command_value = tk.StringVar()
        self.command_entry = ttk.Entry(self.command_bar, textvariable=self.command_value)
        self.command_entry.pack(side="left", fill="x", expand=True)
        self.command_entry.bind("<Return>", self._vim_submit)
        self.command_entry.bind("<Escape>", self._vim_cancel)
        self.clipboard = TkClipboard(self.root)
        self.menus = load_menus(Path(__file__).resolve().parents[3] / "config/keyboard.json")
        from ..command_registry import Command
        self.menus = {group:[Command("Debug Python" if item.label=="Trace" else item.label,item.shortcut)
                              for item in items] for group,items in self.menus.items()}
        self._make_menus()
        self.recent_popup = tk.Menu(self.root, tearoff=False)
        self.root.bind("<Unmap>", self._dismiss_recent_popup, add="+")
        self.root.bind("<FocusOut>", self._check_recent_popup_focus, add="+")
        # The ClickPad is hidden initially, as in the original editor.
        # Its buttons are independent of the actual document text.
        self.clickpad_frame = ttk.Frame(self.root, padding=3)
        self.clickpad_palette = tk.StringVar(value="Math")
        self.clickpad_selector = ttk.Combobox(
            self.clickpad_frame, textvariable=self.clickpad_palette,
            values=tuple(PALETTES), state="readonly", width=10)
        self.clickpad_selector.pack(side="left", padx=(2, 6))
        self.clickpad_selector.bind("<<ComboboxSelected>>",
                                    lambda event: self._render_clickpad())
        self.clickpad_buttons = ttk.Frame(self.clickpad_frame)
        self.clickpad_buttons.pack(side="left", fill="x", expand=True)
        self._render_clickpad()
        self.tabs.pack(fill="both", expand=True)
        # Startup restores the latest readable document rather than adding
        # an unused Untitled tab. Keep a blank buffer as the safe fallback.
        if startup_files:
            self._open_startup_files(startup_files)
        else:
            self._restore_startup_file()
        self.tabs.bind("<<NotebookTabChanged>>", self._tab_changed)
        self.disk_poll_id = self.root.after(3000, self._disk_monitor_tick)
        self.root.geometry("920x680")
        # Open the active saved Yiddish file once after startup, not on
        # every tab switch. In combined mode the listing starts first.
        self.root.after_idle(self._auto_yiddish_browser)
        # Only enable the listener when Okular is selected. Ordinary
        # browser-only editor sessions do not need a background server.
        if self.pdf_viewer.viewer == "okular":
            self._start_inverse_synctex()

    def _configure_interface_fonts(self):
        """Make menus, tabs and status legible without changing editor text."""
        size = self.interface_size
        default_family = tkfont.nametofont(
            "TkDefaultFont", root=self.root).actual("family")
        # Reuse the same Font objects on live resizing so ttk widgets do
        # not hold references to repeatedly allocated fonts.
        if not hasattr(self, "interface_font"):
            self.interface_font = tkfont.Font(
                root=self.root, family=default_family, size=size, weight="bold")
            self.interface_emphasis_font = tkfont.Font(
                root=self.root, family=default_family, size=size, weight="bold")
        else:
            self.interface_font.configure(size=size, weight="bold")
            self.interface_emphasis_font.configure(size=size)
        # Tk's native menu font is a separate named font on X11; on
        # macOS the native menu bar may use the system's own font policy.
        try:
            tkfont.nametofont("TkMenuFont", root=self.root).configure(size=size, weight="bold")
        except tk.TclError:
            pass
        style = ttk.Style(self.root)
        style.configure("Zefm.TNotebook.Tab",
                        font=self.interface_font, padding=(14, 7))
        style.configure("Zefm.Status.TFrame", background="#dce6f2")
        style.configure("Zefm.Status.TLabel", font=self.interface_font,
                        background="#dce6f2", foreground="#15263a")
        style.configure("Zefm.Save.TLabel", font=self.interface_emphasis_font,
                        background="#dce6f2", foreground="#15263a")
        style.configure("Zefm.TNotebook", tabmargins=(3, 4, 3, 0))

    def choose_interface_font_size(self):
        """Accessible menu/tab/status size, stored separately from document font."""
        size = simpledialog.askinteger(
            "Interface Font Size",
            "Size for menus, tabs, and bottom status bar (10–24 points):",
            parent=self.root, initialvalue=self.interface_size,
            minvalue=10, maxvalue=24)
        if size is None:
            return
        try:
            write_interface(self.interface_settings_path, {"size": size})
        except OSError as exc:
            messagebox.showerror("Interface Font Size", str(exc), parent=self.root)
            return
        self.interface_size = size
        # Reconfigure fonts and style; existing tabs and labels update.
        self._configure_interface_fonts()
        self.status.set(f"Interface font set to {size} pt")

    def _open_startup_files(self, filenames):
        """CLI file arguments override the remembered startup document.

        Missing files open as empty named buffers and are created only on Save.
        Inaccessible files are reported without silently replacing their content.
        """
        opened = 0
        for filename in filenames:
            path = Path(filename).expanduser().resolve()
            try:
                if path.is_file():
                    from ..files import open_buffer
                    loaded = open_buffer(str(path))
                    self.new_buffer(path=loaded.path, text=loaded.text)
                elif path.exists():
                    raise OSError(f"Not a regular file: {path}")
                elif not path.parent.is_dir():
                    raise OSError(f"Parent directory does not exist: {path.parent}")
                else:
                    self.new_buffer(path=str(path), text="")
                self.working_directory.used_file(str(path))
                if path.is_file():
                    self.recent_files.record(str(path))
                opened += 1
            except (OSError, UnicodeError) as exc:
                messagebox.showerror("Open failed", str(exc), parent=self.root)
        if not opened:
            self.new_buffer()

    def _restore_startup_file(self):
        """Open the latest readable recent file without startup popups."""
        previous = last_recent_buffer(self.recent_files)
        if previous is None:
            self.new_buffer()
            return
        self.new_buffer(path=previous.path, text=previous.text)
        self.recent_files.record(previous.path)
        self.working_directory.used_file(previous.path)
        self.status.set(f"Restored recent file: {Path(previous.path).name}")

    def _remember_cursor(self, tab):
        """Persist the insertion position; do not reorder recent files."""
        if tab not in self.views:
            return
        widget, editor = self.views[tab]
        if editor.state.buffer.path:
            self.cursor_positions.record(
                editor.state.buffer.path, widget.index("insert"))

    def _restore_cursor(self, widget, path):
        """Clamp old positions when a document has become shorter."""
        if not path:
            return
        index = self.cursor_positions.get(path)
        if index is None:
            return
        widget.mark_set("insert", widget.index(index))
        # The Text widget may not yet be mapped while constructing Window.
        def reveal():
            if widget.winfo_exists():
                widget.see("insert")
                self._status(widget)
        self.root.after_idle(reveal)

    def _schedule_highlight(self, tab, delay=180):
        if tab not in self.views:
            return
        job = self._highlight_jobs.pop(tab, None)
        if job is not None:
            self.root.after_cancel(job)
        self._highlight_jobs[tab] = self.root.after(
            delay, lambda t=tab: self._refresh_highlight(t))

    def _refresh_highlight(self, tab):
        self._highlight_jobs.pop(tab, None)
        if tab not in self.views:
            return
        widget, _editor = self.views[tab]
        text = widget.get("1.0", "end-1c")
        mode = self.buffer_modes[tab].name
        # Remove only ZEFM's syntax tags. Search, selections, RTL tags and
        # the Text undo stack are never modified.
        for style in COLORS:
            widget.tag_remove("syntax_" + style, "1.0", "end")
        widget.tag_remove("syntax_match", "1.0", "end")
        widget.tag_remove("syntax_unmatched", "1.0", "end")
        if len(text) > MAX_CHARS or mode not in ("latex", "python", "java", "json", "markdown", "html", "xml"):
            return
        for a, b, style in syntax_spans(text, mode):
            widget.tag_add("syntax_" + style,
                           f"1.0 + {a} chars", f"1.0 + {b} chars")
        self._update_delimiter_match(tab, text)

    def _update_delimiter_match(self, tab, text=None):
        """Show a syntax-aware pair or unmatched delimiter beside the caret."""
        if tab not in self.views:
            return
        widget, _editor = self.views[tab]
        widget.tag_remove("syntax_match", "1.0", "end")
        widget.tag_remove("syntax_unmatched", "1.0", "end")
        mode = self.buffer_modes[tab].name
        if mode not in ("latex", "python", "json", "html", "xml"):
            return
        if text is None:
            text = widget.get("1.0", "end-1c")
        if len(text) > MAX_CHARS:
            return
        cursor = len(widget.get("1.0", "insert"))
        if mode == "latex":
            pair = (latex_environment_match(text, cursor)
                    or latex_math_match(text, cursor))
            if pair is None:
                result = latex_match(text, cursor)
                if result is not None:
                    source, partner = result
                    pair = ((source, source + 1),
                            (partner, partner + 1) if partner is not None
                            else None)
        elif mode in ("html", "xml"):
            from ..markup_tags import matching_tag
            pair = matching_tag(text, cursor, mode)
        else:
            pair = code_matching_delimiter(text, cursor, mode)
        if pair is None:
            return
        source_span, partner_span = pair
        tag = ("syntax_match" if partner_span is not None
               else "syntax_unmatched")
        for start, stop in ((source_span, partner_span)
                            if partner_span is not None else (source_span,)):
            widget.tag_add(tag, f"1.0 + {start} chars",
                           f"1.0 + {stop} chars")
        # Retain ordinary Tk selection above the matching overlay.
        widget.tag_raise("syntax_match")
        widget.tag_raise("syntax_unmatched")
        widget.tag_raise("sel")

    def _configure_syntax_tags(self, widget):
        for style, color in COLORS.items():
            widget.tag_configure("syntax_" + style, foreground=color)
        widget.tag_configure("syntax_match",
                             background="#b7efd4", foreground="#123f2d")
        widget.tag_configure("syntax_unmatched",
                             background="#ffd1cb", foreground="#8a1520")
        widget.tag_raise("sel")

    def _cursor_highlight(self, widget):
        tab = next((t for t, (w, _) in self.views.items() if w is widget), None)
        if tab:
            self._update_delimiter_match(tab)

    def new_buffer(self, path=None, text=""):
        if self._last_active_tab:
            self._remember_cursor(self._last_active_tab)
        frame=ttk.Frame(self.tabs)
        widget=tk.Text(frame, wrap="none", undo=True, maxundo=-1, font=self.editor_font)
        gutter = tk.Canvas(frame, width=47, highlightthickness=0,
                           background="#eeeeee")
        y=ttk.Scrollbar(frame, orient="vertical", command=widget.yview)
        x=ttk.Scrollbar(frame, orient="horizontal", command=widget.xview)
        def on_vertical_scroll(first, last, w=widget, canvas=gutter):
            y.set(first, last)
            self._draw_line_numbers(w, canvas)
        widget.configure(yscrollcommand=on_vertical_scroll, xscrollcommand=x.set)
        y.pack(side="right",fill="y"); x.pack(side="bottom",fill="x")
        widget.pack(side="left",fill="both",expand=True)
        gutter.bind("<Configure>", lambda event, w=widget, c=gutter:
                    self._draw_line_numbers(w, c))
        self.line_gutters[str(frame)] = (gutter, False)
        widget.insert("1.0",text);widget.edit_reset();widget.edit_modified(False)
        self._configure_syntax_tags(widget)
        editor=TPEditor(self.clipboard,Buffer(text,path))
        self.views[str(frame)] = (widget,editor)
        self.saved_messages[str(frame)] = None
        self.saved_snapshots[str(frame)] = text
        self.latex_masters[str(frame)] = (
            self.latex_master_preferences.get(path) if path else None)
        self.disk_signatures[str(frame)] = disk_signature(path) if path else None
        self.external_dismissals.reset(str(frame))
        self.buffer_modes[str(frame)] = self.mode_registry.detect(path,text)
        self.buffer_languages[str(frame)] = "system"
        self.buffer_keymaps[str(frame)] = None
        self._apply_filename_language(str(frame), path)
        self.tabs.add(frame,text=path.rsplit("/",1)[-1] if path else "Untitled")
        self.tabs.select(frame);widget.focus_set()
        self._last_active_tab = str(frame)
        self._restore_cursor(widget, path)
        widget.bind("<<Modified>>",lambda event,w=widget,e=editor:(self._changed(w,e), self.root.after_idle(lambda: self._draw_line_numbers(w))))
        widget.bind("<KeyRelease>", lambda event,w=widget:(self._status(w), self._draw_line_numbers(w), self._cursor_highlight(w)))
        widget.bind("<KeyPress>", self._vim_key)
        from ..command_registry import DICTIONARY_LOOKUP
        widget.bind("<" + DICTIONARY_LOOKUP.shortcut.replace("+", "-").replace("Space", "space") + ">",
                    self._dictionary_lookup_key)
        widget.bind("<Tab>", self._mode_tab)
        widget.bind("<ButtonRelease-1>", lambda event,w=widget:(self._status(w), self._cursor_highlight(w)))
        # Prioritize native context clicks before Tk Text class bindings.
        popup_tag = "ZefmRecentFilesPopup"
        if popup_tag not in widget.bindtags():
            widget.bindtags((popup_tag,) + widget.bindtags())
        self.root.bind_class(popup_tag, "<Button-3>", self._show_recent_files_popup)
        # Keep the widget-level binding as a fallback for alternate Tk ports.
        widget.bind("<Button-3>", self._show_recent_files_popup)
        if sys.platform == "darwin":
            self.root.bind_class(popup_tag, "<Button-2>", self._show_recent_files_popup)
            self.root.bind_class(popup_tag, "<Control-Button-1>", self._show_recent_files_popup)
        self.root.bind_class(popup_tag, "<Shift-F10>", self._show_recent_files_popup)
        self._status(widget)
        self._refresh_browser_open_paths()
        self._schedule_highlight(str(frame), delay=10)
        return widget

    def _refresh_browser_open_paths(self):
        # A snapshot published on Tk's main thread. HTTP workers may read it
        # without accessing Tk widgets themselves.
        self._browser_open_paths = frozenset(
            Path(editor.state.buffer.path).expanduser().resolve()
            for widget, editor in self.views.values()
            if editor.state.buffer.path
        )

    def _browser_file_in_use(self, path):
        return Path(path).resolve() in self._browser_open_paths

    def current(self):
        key=self.tabs.select()
        return self.views[key] if key else (None,None)

    def _status(self, widget):
        if widget is self.current()[0]:
            line,col=widget.index("insert").split(".")
            mode=self.buffer_modes.get(self.tabs.select())
            label=f"Line {line}, column {int(col)+1}  [{mode.name if mode else 'text'}]"
            if mode and mode.name=='json':
                source=widget.get('1.0','end-1c')
                cursor=len(widget.get('1.0','insert'))
                # Avoid reparsing every nested path on large JSON streams
                # merely because the insertion cursor moved.
                if len(source) > 250_000:
                    try:
                        records = self._record_bounds(widget, source)
                        current_record = record_index(records, cursor)
                        if current_record is not None:
                            label += f"  record {current_record+1}/{len(records)}"
                    except ValueError:
                        label += "  [invalid JSON stream]"
                else:
                    path=paths_at(source,cursor)
                    record=record_at(source,cursor)
                    if path is not None:
                        context=(f"  record {record[0]+1}/{record[1]}"
                                 if record and record[1]>1 else "")
                        label+=f"  jq: {path}{context}"
            label += "  |  Lang: " + LANGUAGES[self.buffer_languages.get(self.tabs.select(), "system")]
            active_keymap=self.buffer_keymaps.get(self.tabs.select())
            label += "  |  Keys: " + (active_keymap + " (Alt)" if active_keymap else "System")
            label += "  |  NORMAL (Esc to edit)" if self.vim_normal else "  |  INSERT (Esc for commands)"
            saved=self.saved_messages.get(self.tabs.select())
            modified=self.current()[1].state.buffer.modified
            if saved and not modified:
                label += f"  |  {saved}"
            self.status.set(label)
            # Keep this visible even when the detailed status becomes long.
            if modified:
                self.save_indicator.set("● Unsaved changes")
            elif saved:
                self.save_indicator.set("✓ " + saved)
            else:
                self.save_indicator.set("")

    def _hide_external_notice(self):
        if self.external_notice.winfo_manager():
            self.external_notice.pack_forget()

    def _check_external_changes(self):
        """Check the active buffer periodically, without changing its text."""
        tab = self.tabs.select()
        if not tab or tab not in self.views:
            self._hide_external_notice()
            return
        _widget, editor = self.views[tab]
        path = editor.state.buffer.path
        if not path:
            self._hide_external_notice()
            return
        try:
            current = disk_signature(path)
        except OSError as exc:
            self.external_notice_text.set(f"Cannot check {Path(path).name}: {exc}")
            self.external_reload.configure(state="disabled")
            if not self.external_notice.winfo_manager():
                self.external_notice.pack(side="bottom", fill="x", before=self.tabs)
            return
        baseline = self.disk_signatures.get(tab)
        pending = self.external_dismissals.pending(tab, baseline, current)
        self._set_external_changed(tab, pending)
        if not pending:
            self._hide_external_notice()
            return
        self.noticed_signature = current
        if current is None:
            message = f"{Path(path).name} was removed from disk. Your editor buffer is unchanged."
        else:
            message = f"{Path(path).name} changed on disk. Reload or keep your current buffer."
        self.external_notice_text.set(message)
        self.external_reload.configure(state="normal" if current is not None else "disabled")
        if not self.external_notice.winfo_manager():
            self.external_notice.pack(side="bottom", fill="x", before=self.tabs)

    def _tab_changed(self, event=None):
        current_tab = self.tabs.select()
        previous = self._last_active_tab
        if previous and previous != current_tab:
            self._remember_cursor(previous)
        self._last_active_tab = current_tab
        widget, _editor = self.current()
        if widget is not None:
            self._status(widget)
            self._cursor_highlight(widget)
        self._check_external_changes()

    def _disk_monitor_tick(self):
        self.disk_poll_id = None
        self._check_external_changes()
        self.disk_poll_id = self.root.after(3000, self._disk_monitor_tick)

    def _dismiss_external(self):
        tab = self.tabs.select()
        if tab:
            self.external_dismissals.dismiss(tab, self.noticed_signature)
        self._check_external_changes()

    def _reload_external(self):
        """Revert with the existing unsaved-edits confirmation."""
        self.revert_buffer()
        self._check_external_changes()

    def _changed(self, widget, editor):
        if widget.edit_modified():
            for tab, (w, _e) in self.views.items():
                if w is widget and (
                        self.buffer_languages.get(tab) == "yi" or
                        self.buffer_keymaps.get(tab) == "Yiddish"):
                    self._apply_rtl_alignment(tab)
                    break
            content = widget.get("1.0", "end-1c")
            editor.state.buffer.text = content
            for tab, (w, e) in self.views.items():
                if w is widget:
                    editor.state.buffer.modified = (
                        content != self.saved_snapshots.get(tab, content))
                    if editor.state.buffer.modified:
                        self.saved_messages[tab] = None
                    break
            widget.edit_modified(False)
            for tab, (w, _e) in self.views.items():
                if w is widget:
                    self._schedule_highlight(tab)
                    break
            self._update_title(widget,editor)
            self._status(widget)

    def _set_external_changed(self, tab, pending):
        """Mark a tab needing disk review, independently of unsaved edits."""
        old = tab in self.external_changed_tabs
        if old == pending:
            return
        if pending:
            self.external_changed_tabs.add(tab)
        else:
            self.external_changed_tabs.discard(tab)
        if tab in self.views:
            self._update_title(*self.views[tab])

    def _update_title(self,widget,editor):
        for tab,(w,e) in self.views.items():
            if w is widget:
                name=Path(editor.state.buffer.path).name if editor.state.buffer.path else "Untitled"
                prefix = ("* " if editor.state.buffer.modified else "")
                prefix += ("↻ " if tab in self.external_changed_tabs else "")
                self.tabs.tab(tab,text=prefix+name)
                break

    def _mode_tab(self,event):
        if self.vim_normal:return "break"
        widget=event.widget
        if widget is not self.current()[0]:return
        if widget.tag_ranges("sel"):return
        widget.insert("insert",indentation(self.buffer_modes[self.tabs.select()]))
        return "break"

    def _json_path(self):
        widget,_=self.current()
        if not widget or self.buffer_modes[self.tabs.select()].name!="json":
            self.status.set("JSON path requires a JSON buffer");return None
        text=widget.get("1.0","end-1c")
        offset=len(widget.get("1.0","insert"))
        path=paths_at(text,offset)
        if path is None:
            valid, diagnostic, _offset = validate_json_details(text)
            self.status.set(
                "Cannot determine jq path: " + diagnostic if not valid
                else "No jq path at cursor; position it inside a JSON key or value")
        else:
            record=record_at(text,offset)
            context=(f" (record {record[0]+1}/{record[1]})"
                     if record and record[1]>1 else "")
            self.status.set(f"jq path: {path}{context}")
        return path

    def show_json_path(self):
        """Display an explicit, copyable path even when the status bar is busy."""
        path = self._json_path()
        if path is not None:
            widget, _editor = self.current()
            source=widget.get("1.0","end-1c")
            record=record_at(source,len(widget.get("1.0","insert")))
            context=(f"Record {record[0]+1} of {record[1]}\n"
                     if record and record[1]>1 else "")
            messagebox.showinfo(
                "jq Path at Cursor",
                f"{context}{path}\n\nThe jq path is relative to this record.",
                parent=self.root)


    def go_to_line(self, number=None):
        """Move to a 1-based line, retaining the current column when possible."""
        widget, _editor = self.current()
        if widget is None:
            return
        if number is None:
            number = simpledialog.askinteger(
                "Go to Line", "Line number:", parent=self.root,
                minvalue=1, initialvalue=int(widget.index("insert").split(".")[0]))
        if number is None:
            return
        last = int(widget.index("end-1c").split(".")[0])
        number = min(max(1, int(number)), last)
        column = int(widget.index("insert").split(".")[1])
        widget.mark_set("insert", f"{number}.{column}")
        widget.see("insert")
        widget.focus_set()
        self._cursor_highlight(widget)
        self.status.set(f"Line {number} of {last}")

    def _record_bounds(self, widget, source=None):
        """Cache offsets until Text content changes; keep only the active version."""
        if source is None:
            source = widget.get("1.0", "end-1c")
        key = str(widget)
        previous = self._json_record_cache.get(key)
        if previous is not None and previous[0] == source:
            return previous[1]
        bounds = record_bounds(source)
        self._json_record_cache[key] = (source, bounds)
        return bounds


    def show_json_record_outline(self):
        """Browse top-level JSON/JSONL records without expanding nested paths."""
        widget, _editor = self.current()
        if widget is None:
            return
        source_tab = self.tabs.select()
        if self.buffer_modes[source_tab].name != "json":
            self.status.set("JSON Record Outline requires a JSON or JSONL buffer")
            return

        dialog = tk.Toplevel(self.root)
        dialog.title("JSON Record Outline")
        dialog.transient(self.root)
        dialog.geometry("800x480")
        ttk.Label(dialog, text=(
            "Top-level records in this buffer. Filter by record number, line, "
            "or preview; double-click to jump. Refresh after editing."),
            padding=(10, 8), wraplength=760).pack(fill="x")
        top = ttk.Frame(dialog, padding=(10, 0, 10, 6))
        top.pack(fill="x")
        ttk.Label(top, text="Filter:").pack(side="left", padx=(0, 6))
        query = tk.StringVar()
        entry = ttk.Entry(top, textvariable=query)
        entry.pack(side="left", fill="x", expand=True)
        frame = ttk.Frame(dialog, padding=(10, 0, 10, 0))
        frame.pack(fill="both", expand=True)
        listing = tk.Listbox(frame, exportselection=False, font=self.editor_font)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=listing.yview)
        listing.configure(yscrollcommand=scroll.set)
        listing.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        counter = tk.StringVar()
        ttk.Label(dialog, textvariable=counter, padding=(10, 4)).pack(anchor="w")

        snapshot = ""
        rows = []
        visible = []

        def filtered(*_unused):
            visible.clear()
            listing.delete(0, "end")
            wanted = query.get().strip().casefold()
            for number, line, preview, offset in rows:
                label = f"{number:>7}  line {line:>7}  {preview}"
                if wanted and wanted not in label.casefold():
                    continue
                visible.append((number, line, preview, offset))
                listing.insert("end", label)
            counter.set(f"{len(visible)} of {len(rows)} records")
            if visible:
                listing.selection_set(0)
                listing.activate(0)

        def refresh():
            nonlocal snapshot, rows
            if source_tab not in self.views:
                dialog.destroy()
                return
            snapshot = widget.get("1.0", "end-1c")
            try:
                rows = outline_rows(snapshot, self._record_bounds(widget, snapshot))
            except ValueError as exc:
                rows = []
                self.status.set(f"JSON Record Outline: {exc}")
                messagebox.showerror("JSON Record Outline", str(exc), parent=dialog)
            filtered()

        def jump(event=None):
            if source_tab not in self.views:
                dialog.destroy()
                return
            selected = listing.curselection()
            if not selected:
                return
            if widget.get("1.0", "end-1c") != snapshot:
                messagebox.showinfo(
                    "JSON Record Outline",
                    "The buffer changed. Choose Refresh to update record positions.",
                    parent=dialog)
                return
            number, line, _preview, offset = visible[selected[0]]
            self.tabs.select(source_tab)
            widget.mark_set("insert", f"1.0 + {offset} chars")
            widget.see("insert")
            widget.focus_set()
            self._cursor_highlight(widget)
            self.status.set(f"JSON record {number}/{len(rows)} at line {line}")

        query.trace_add("write", filtered)
        listing.bind("<Double-Button-1>", jump)
        listing.bind("<Return>", jump)
        controls = ttk.Frame(dialog, padding=10)
        controls.pack(fill="x")
        ttk.Button(controls, text="Go To", command=jump).pack(side="left")
        ttk.Button(controls, text="Refresh", command=refresh).pack(side="left", padx=(8, 0))
        ttk.Button(controls, text="Close", command=dialog.destroy).pack(side="right")
        refresh()
        entry.focus_set()

    def go_to_record(self, number=None):
        """Jump to the beginning of one top-level JSON or JSONL record."""
        widget, _editor = self.current()
        if widget is None:
            return
        if self.buffer_modes[self.tabs.select()].name != "json":
            self.status.set("Record navigation requires JSON or JSONL mode")
            return
        source = widget.get("1.0", "end-1c")
        try:
            records = self._record_bounds(widget, source)
        except ValueError as exc:
            self.status.set(f"Cannot index JSON records: {exc}")
            return
        if number is None:
            position = len(widget.get("1.0", "insert"))
            active_index = record_index(records, position)
            number = simpledialog.askinteger(
                "Go to JSON Record", f"Record number (1–{len(records)}):",
                parent=self.root, minvalue=1, maxvalue=len(records),
                initialvalue=active_index + 1 if active_index is not None else 1)
        if number is None:
            return
        if not 1 <= int(number) <= len(records):
            self.status.set(f"Record must be between 1 and {len(records)}")
            return
        offset = records[int(number) - 1][0]
        widget.mark_set("insert", f"1.0 + {offset} chars")
        widget.see("insert")
        widget.focus_set()
        self._cursor_highlight(widget)
        self.status.set(f"JSON record {number}/{len(records)}")

    def navigate_json(self,direction):
        widget,_=self.current()
        if not widget or self.buffer_modes[self.tabs.select()].name!='json':
            self.status.set('JSON navigation requires JSON mode');return
        text=widget.get('1.0','end-1c')
        if direction in ("next_record", "previous_record"):
            try:
                records = self._record_bounds(widget, text)
            except ValueError as exc:
                self.status.set(f"Cannot index JSON records: {exc}")
                return
            cursor = len(widget.get("1.0", "insert"))
            target = adjacent_record(
                records, cursor, 1 if direction == "next_record" else -1)
            if target is None:
                self.status.set("No further JSON record in this direction")
                return
            widget.mark_set("insert", f"1.0 + {target} chars")
            widget.see("insert")
            widget.focus_set()
            self.status.set(
                f"JSON record {record_index(records, target) + 1}/{len(records)}")
            return
        result=navigate(text,len(widget.get('1.0','insert')),direction)
        if result is None:
            valid, diagnostic, _offset = validate_json_details(text)
            self.status.set(
                "JSON navigation: " + diagnostic if not valid
                else "JSON navigation: no destination in this direction")
            return
        offset, path = result
        widget.mark_set("insert", f"1.0 + {offset} chars")
        widget.see("insert")
        widget.focus_set()
        self._cursor_highlight(widget)
        record=record_at(text,offset)
        if direction in ("next_record", "previous_record") and record:
            self.status.set(
                f"JSON record {record[0]+1}/{record[1]} — root path {path}")
        else:
            self.status.set(f"JSON {direction}: {path}")

    def jump_json_path(self):
        widget,_=self.current()
        if not widget or self.buffer_modes[self.tabs.select()].name!='json':
            self.status.set('Jump to JSON path requires JSON mode');return
        expression=simpledialog.askstring('Jump to JSON Path','Simple jq path:',
                            initialvalue=self._json_path() or '.',parent=self.root)
        if expression is None:return
        try:
            parts=parse_simple_path(expression)
            source=widget.get('1.0','end-1c')
            cursor=len(widget.get('1.0','insert'))
            offset=locate_path(source,parts,cursor=cursor)
        except ValueError as exc:
            messagebox.showerror('JSON path',str(exc),parent=self.root);return
        if offset is None:
            valid, diagnostic, _offset = validate_json_details(
                widget.get("1.0", "end-1c"))
            self.status.set(
                "Jump to JSON path: " + diagnostic if not valid
                else f"JSON path not found: {expression}")
            return
        widget.mark_set("insert", f"1.0 + {offset} chars")
        widget.see("insert")
        widget.focus_set()
        self._cursor_highlight(widget)
        self.status.set(f"JSON path: {expression}")

    def copy_json_path(self):
        path=self._json_path()
        if path is not None:
            self.root.clipboard_clear()
            self.root.clipboard_append(path)
            self.status.set(f"Copied jq path: {path}")

    def validate_buffer(self):
        widget,_=self.current()
        if not widget:return
        if self.buffer_modes[self.tabs.select()].name!="json":
            self.status.set("Validation currently supports JSON mode");return
        valid, diagnostic, error_offset = validate_json_details(
            widget.get("1.0", "end-1c"))
        if not valid and error_offset is not None:
            target = f"1.0 + {error_offset} chars"
            widget.mark_set("insert", target)
            widget.see(target)
            widget.focus_set()
            self._cursor_highlight(widget)
        self.status.set(diagnostic)

    def json_value_at_path(self):
        widget,_=self.current()
        if not widget or self.buffer_modes[self.tabs.select()].name!="json":return
        source = widget.get("1.0", "end-1c")
        valid, diagnostic, _offset = validate_json_details(source)
        if not valid:
            self.status.set("JSON value at path: " + diagnostic)
            return
        expression=simpledialog.askstring("JSON value","Simple path:",
                            initialvalue=self._json_path() or ".",parent=self.root)
        if expression is None:return
        try:
            record=record_at(source,len(widget.get("1.0","insert")))
            if record is None:
                self.status.set("JSON value: put the cursor inside a record")
                return
            value=value_at_path(source,parse_simple_path(expression),
                                record_index=record[0])
            import json
            output=json.dumps(value,ensure_ascii=False,indent=2)
        except (ValueError,KeyError,IndexError,TypeError) as exc:
            messagebox.showerror("JSON path",str(exc),parent=self.root);return
        self.new_buffer(text=output+"\n")
        # The extracted value is valid JSON, even though the new tab
        # has no filename from which to infer a mode.
        output_tab = self.tabs.select()
        self.buffer_modes[output_tab] = self.mode_registry.modes["json"]
        self._schedule_highlight(output_tab, delay=1)
        self.status.set(f"JSON value at {expression} opened in new JSON buffer")

    def format_json_buffer(self):
        widget,_=self.current()
        if not widget or self.buffer_modes[self.tabs.select()].name!="json":return
        try:formatted=format_json(widget.get("1.0","end-1c"))
        except ValueError as exc:
            messagebox.showerror("JSON",str(exc),parent=self.root);return
        widget.delete("1.0","end");widget.insert("1.0",formatted)


    def set_latex_master(self):
        """Choose a project master for the active .tex buffer (session only)."""
        widget, editor = self.current()
        if widget is None or not editor.state.buffer.path:
            messagebox.showinfo("LaTeX Master", "Open a saved .tex file first.",
                                parent=self.root)
            return
        source = Path(editor.state.buffer.path).expanduser().resolve()
        if source.suffix.lower() != ".tex":
            messagebox.showinfo("LaTeX Master", "Select a .tex buffer first.",
                                parent=self.root)
            return
        chosen = filedialog.askopenfilename(
            parent=self.root, title="Select LaTeX master document",
            initialdir=str(source.parent),
            filetypes=[("LaTeX documents", "*.tex"), ("All files", "*")])
        if not chosen:
            return
        try:
            master = resolve_latex_master(source, "", chosen)
        except ValueError as exc:
            messagebox.showerror("LaTeX Master", str(exc), parent=self.root)
            return
        try:
            master = self.latex_master_preferences.set(source, master)
        except (OSError, ValueError) as exc:
            messagebox.showerror("LaTeX Master", f"Could not save master selection: {exc}",
                                 parent=self.root)
            return
        self.latex_masters[self.tabs.select()] = master
        self.status.set(f"LaTeX master for {source.name}: {master} (remembered)")

    def clear_latex_master(self):
        """Return to the source file or its % !TEX root directive."""
        tab = self.tabs.select()
        if tab:
            _widget, editor = self.current()
            source = editor.state.buffer.path
            if source:
                try:
                    self.latex_master_preferences.clear(source)
                except OSError as exc:
                    messagebox.showerror("LaTeX Master",
                                         f"Could not clear saved selection: {exc}",
                                         parent=self.root)
                    return
            self.latex_masters[tab] = None
            self.status.set("Explicit LaTeX master cleared")
    def open_latex_error(self, diagnostic, master):
        """Visit a compiler-reported source line without replacing edits."""
        target = diagnostic.path
        # TeX diagnostics can contain paths originating in untrusted source.
        # Do not open arbitrary files from a compiler message.
        if (not target.is_relative_to(master.parent)
                or target.suffix.lower() != ".tex"
                or target.is_symlink() or not target.is_file()):
            messagebox.showwarning(
                "LaTeX diagnostics",
                f"Source is outside this project, missing, or unsafe: {target}",
                parent=self.root)
            return
        self._open_path(target)
        widget, editor = self.current()
        if widget is None or not editor.state.buffer.path:
            return
        if Path(editor.state.buffer.path).expanduser().resolve() != target:
            return
        # Clamp a stale compiler line number if the file changed since build.
        last_line = int(widget.index("end-1c").split(".")[0])
        line = max(1, min(diagnostic.line, last_line))
        position = f"{line}.0"
        widget.mark_set("insert", position)
        widget.tag_remove("sel", "1.0", "end")
        widget.tag_add("sel", position, f"{line}.end")
        widget.see(position)
        widget.focus_set()
        self.status.set(f"LaTeX: {target.name}:{line}: {diagnostic.message}")

    def next_latex_error(self):
        """Visit the next diagnostic from the last compilation log."""
        tab = self.tabs.select()
        if tab not in self.latex_error_lists:
            tab = self.last_latex_log_tab
        if tab is None or tab not in self.latex_error_lists:
            self.status.set("No LaTeX source-line errors in the last build")
            return
        items, number, master = self.latex_error_lists[tab]
        if not items:
            self.status.set("No LaTeX source-line errors in the last build")
            return
        diagnostic = items[number % len(items)]
        self.latex_error_lists[tab] = (items, number + 1, master)
        self.open_latex_error(diagnostic, master)

    def _current_latex_master(self):
        """Select the compiled master from a log or the active TeX buffer."""
        tab = self.tabs.select()
        if tab in self.latex_error_lists:
            return self.latex_error_lists[tab][2]
        _widget, editor = self.current()
        if editor is not None and editor.state.buffer.path:
            path = Path(editor.state.buffer.path).expanduser().resolve()
            if path.suffix.lower() == ".tex":
                master = self.latex_masters.get(tab)
                if master is not None:
                    return Path(master).expanduser().resolve()
                return path
        return self.last_latex_log_source

    def return_to_latex_source(self):
        """Re-select the TeX master, retaining its existing unsaved buffer."""
        source = self._current_latex_master()
        if source is None or not source.is_file() or source.is_symlink():
            self.status.set("No available LaTeX source to return to")
            return
        self._open_path(source)
        self.status.set(f"LaTeX source: {source.name}")

    def view_last_latex_pdf(self):
        """Open a successful PDF preview again without running TeX."""
        source = self._current_latex_master()
        pdf = self.latest_latex_pdfs.get(source)
        if pdf is None:
            self.status.set("No successful PDF build for this LaTeX source")
            return
        if not pdf.is_file() or pdf.is_symlink():
            self.status.set("Previous PDF preview is missing; compile with F4")
            return
        try:
            if self.pdf_viewer.viewer == "okular":
                launch_okular(pdf)
            else:
                open_browser(pdf.as_uri())
        except (OSError, ValueError) as exc:
            messagebox.showerror("LaTeX PDF", str(exc), parent=self.root)
            return
        self.status.set(f"PDF preview: {pdf.name}")

    def view_last_latex_log(self):
        """Reopen the latest compiler log without recompiling."""
        _widget, editor = self.current()
        source = None
        if editor is not None and editor.state.buffer.path:
            path = Path(editor.state.buffer.path).expanduser().resolve()
            if path.suffix.lower() == ".tex":
                master = self.latex_masters.get(self.tabs.select())
                source = master if master in self.recent_latex_logs else path
        if source not in self.recent_latex_logs:
            source = self.last_latex_log_source
        if source not in self.recent_latex_logs:
            self.status.set("No LaTeX build log yet; compile a .tex file with F4")
            return
        # An older log tab must not masquerade as the latest after a
        # newer tab has been closed.
        tab = self.latest_latex_log_tabs.get(source)
        if tab in self.views:
            self.tabs.select(tab)
            self.status.set(f"Build log: {source.name}")
            return
        self._show_latex_log(source, self.recent_latex_logs[source])
        self.status.set(f"Build log: {source.name}")

    def _show_latex_log(self, source, result):
        """Preserve compiler output and link recognized error lines."""
        source = Path(source).expanduser().resolve()
        log = result.get("log", "")[-100000:]
        self.recent_latex_logs[source] = {"ok": bool(result["ok"]), "log": log}
        self.last_latex_log_source = source
        summary = "SUCCESS" if result["ok"] else "FAILED"
        widget = self.new_buffer(
            text=f"LaTeX build {summary}: {source.name}\n\n{log}\n")
        tab = self.tabs.select()
        items = parse_latex_errors(log, source)
        self.latex_error_lists[tab] = (items, 0, source)
        self.last_latex_log_tab = tab
        self.latest_latex_log_tabs[source] = tab
        if items:
            widget.tag_configure("latex_error", foreground="#b03030",
                                 underline=True)
            for diagnostic in items:
                # The log begins after a title and an empty line.
                line = diagnostic.log_line + 2
                widget.tag_add("latex_error", f"{line}.0", f"{line}.end")
            widget.tag_bind("latex_error", "<Double-Button-1>",
                            lambda event: self._open_clicked_latex_error(event, tab))
            self.status.set(
                f"{len(items)} LaTeX source-line error(s); double-click or Run → Next LaTeX Error")
        return widget

    def _open_clicked_latex_error(self, event, tab):
        entry = self.latex_error_lists.get(tab)
        if not entry:
            return "break"
        items, _number, master = entry
        log_line = int(event.widget.index(f"@{event.x},{event.y}").split(".")[0]) - 2
        for index, diagnostic in enumerate(items):
            if diagnostic.log_line == log_line:
                self.latex_error_lists[tab] = (items, index + 1, master)
                self.open_latex_error(diagnostic, master)
                break
        return "break"

    def select_pdf_viewer(self):
        """Choose browser (portable default) or installed Okular."""
        choice = simpledialog.askstring(
            "PDF viewer", "Choose browser or okular:",
            initialvalue=self.pdf_viewer.viewer, parent=self.root)
        if choice is None:
            return
        try:
            self.pdf_viewer.set(choice.strip().lower())
        except (OSError, ValueError) as exc:
            messagebox.showerror("PDF viewer", str(exc), parent=self.root)
            return
        self.status.set(f"PDF viewer: {self.pdf_viewer.viewer}")
        if self.pdf_viewer.viewer == "okular":
            self._start_inverse_synctex()

    def forward_synctex(self):
        """Open the PDF page corresponding to the cursor's saved TeX line."""
        from threading import Thread
        widget, editor = self.current()
        if widget is None or not editor.state.buffer.path:
            self.status.set("Open and compile a saved .tex file first")
            return
        source = Path(editor.state.buffer.path).expanduser().resolve()
        if source.suffix.lower() != ".tex":
            self.status.set("Forward SyncTeX requires a .tex file")
            return
        content = widget.get("1.0", "end-1c")
        if content != self.saved_snapshots.get(self.tabs.select(), ""):
            messagebox.showwarning("Forward SyncTeX",
                "Save this buffer and compile before forward search.",
                parent=self.root)
            return
        try:
            if changed_on_disk(source, self.disk_signatures.get(self.tabs.select())):
                raise ValueError("Source changed on disk; save or reload and compile")
            master = resolve_latex_master(
                source, content, self.latex_masters.get(self.tabs.select()))
        except (OSError, ValueError) as exc:
            messagebox.showerror("Forward SyncTeX", str(exc), parent=self.root)
            return
        preview = self.latest_synctex_pdfs.get(master)
        if preview is None:
            messagebox.showinfo("Forward SyncTeX",
                "Compile this master in the current editor session first.\n"
                "The compiler must produce a matching SyncTeX index.",
                parent=self.root)
            return
        if self._synctex_busy:
            self.status.set("A SyncTeX lookup is already running")
            return
        line, column = map(int, widget.index("insert").split("."))
        if self.pdf_viewer.viewer == "okular":
            try:
                launch_okular(preview, source=source, line=line)
            except ValueError as exc:
                messagebox.showerror("Forward SyncTeX", str(exc), parent=self.root)
            else:
                self.status.set(f"Okular SyncTeX: {source.name}:{line}")
            return
        self._synctex_busy = True
        self.status.set(f"SyncTeX lookup: {source.name}:{line}")
        def worker():
            try:
                page = synctex_page(source, line, preview, column=column + 1)
                result = (preview, page, None)
            except (OSError, ValueError) as exc:
                result = (preview, None, str(exc))
            self._synctex_results.put(result)
        Thread(target=worker, daemon=True, name="zefm-synctex").start()
        self._synctex_poll_id = self.root.after(120, self._poll_synctex)

    def _poll_synctex(self):
        self._synctex_poll_id = None
        try:
            preview, page, error = self._synctex_results.get_nowait()
        except Empty:
            self._synctex_poll_id = self.root.after(120, self._poll_synctex)
            return
        self._synctex_busy = False
        if error is not None:
            self.status.set(f"SyncTeX: {error}")
            messagebox.showerror("Forward SyncTeX", error, parent=self.root)
            return
        try:
            open_browser(pdf_page_uri(preview, page))
        except ValueError as exc:
            messagebox.showerror("Forward SyncTeX", str(exc), parent=self.root)
            return
        self.status.set(f"SyncTeX: PDF page {page}")

    def _start_inverse_synctex(self):
        if self.inverse_synctex.server is not None:
            return True
        try:
            self.inverse_synctex.start()
            self._inverse_synctex_poll_id = self.root.after(
                150, self._drain_inverse_synctex)
            return True
        except OSError as exc:
            self.status.set(f"Inverse SyncTeX unavailable: {exc}")
            messagebox.showerror("Inverse SyncTeX", str(exc), parent=self.root)
            return False

    def show_okular_inverse_command(self):
        """Show the exact command for Okular's Custom Text Editor field."""
        import shlex
        if not self._start_inverse_synctex():
            return
        script = Path(__file__).resolve().parents[1] / "inverse_synctex.py"
        # Quote paths (including spaces) without introducing shell execution
        # inside ZEFM. Okular invokes its custom editor command itself.
        command = (shlex.quote(sys.executable) + " " + shlex.quote(str(script))
                   + ' "%f" %l %c')
        dialog = tk.Toplevel(self.root)
        dialog.title("Okular inverse SyncTeX setup")
        dialog.transient(self.root)
        ttk.Label(dialog, text=(
            "In Okular: Settings → Configure Okular → Editor → "
            "Custom Text Editor. Paste this command.\n"
            "Shift-click the PDF in Browse mode to open the source in ZEFM."),
            wraplength=610, padding=12).pack(fill="x")
        entry = ttk.Entry(dialog, width=95)
        entry.pack(fill="x", padx=12, pady=6)
        entry.insert(0, command)
        entry.select_range(0, "end")
        ttk.Button(dialog, text="Copy Command",
                   command=lambda: (self.root.clipboard_clear(),
                                    self.root.clipboard_append(command),
                                    self.status.set("Okular editor command copied"))).pack(
                                        side="left", padx=12, pady=10)
        ttk.Button(dialog, text="Close", command=dialog.destroy).pack(
            side="right", padx=12, pady=10)

    def _drain_inverse_synctex(self):
        """Only Tk's main thread opens files or moves the insertion cursor."""
        self._inverse_synctex_poll_id = None
        try:
            while True:
                path, line, column = self.inverse_synctex.requests.get_nowait()
                self._open_path(path)
                widget, editor = self.current()
                if widget is None or editor.state.buffer.path is None:
                    continue
                if Path(editor.state.buffer.path).expanduser().resolve() != Path(path):
                    continue
                end_line = int(widget.index("end-1c").split(".")[0])
                row = max(1, min(line, end_line))
                end_column = int(widget.index(f"{row}.end").split(".")[1])
                col = max(0, min(column - 1, end_column))
                position = f"{row}.{col}"
                widget.mark_set("insert", position)
                widget.see(position)
                widget.focus_set()
                self.root.lift()
                self.status.set(f"Okular → {Path(path).name}:{row}:{col + 1}")
        except Empty:
            pass
        if self.inverse_synctex.server is not None:
            self._inverse_synctex_poll_id = self.root.after(
                150, self._drain_inverse_synctex)

    def set_latex_engine(self):
        """Select a persistent desktop LaTeX engine; default is LuaLaTeX."""
        current = self.latex_engine_preference.engine
        choice = simpledialog.askstring(
            "LaTeX engine",
            "Engine: lualatex, pdflatex, xelatex, or latexmk\n"
            "latexmk uses LuaLaTeX and automatically runs required passes.\n"
            "LuaLaTeX remains the default for browser builds.",
            initialvalue=current, parent=self.root)
        if choice is None:
            return
        try:
            self.latex_engine_preference.set(choice.strip().lower())
        except (OSError, ValueError) as exc:
            messagebox.showerror("LaTeX engine", str(exc), parent=self.root)
            return
        self.status.set(f"Desktop LaTeX engine: {self.latex_engine_preference.engine}")

    def compile_latex(self):
        """F4: save the active .tex buffer, then compile using the PDF builder.

        Run the external engine in a worker so that Tk stays responsive. The
        worker never touches Tk widgets. On completion, the main thread opens
        diagnostics as a new buffer and the newly built PDF in the browser.
        """
        from threading import Thread
        from ...server.document_build import build_pdf
        from ...server.file_manager import LocalFiles

        widget, editor = self.current()
        if widget is None:
            return
        path = editor.state.buffer.path
        if not path or Path(path).suffix.lower() != ".tex":
            messagebox.showinfo("Compile LaTeX",
                "Open or save a .tex document before using F4 Compile.",
                parent=self.root)
            return
        if self._compile_running:
            self.status.set("A LaTeX build is already running")
            return
        # Run → Compile and F4 share this action. Save before compiling and
        # abort if the save was cancelled, blocked by external changes, or failed.
        if self.save_file() is not True:
            return
        content = widget.get("1.0", "end-1c")
        current_source = Path(path).expanduser().resolve()
        try:
            if not current_source.is_file():
                raise OSError("LaTeX source is missing")
            if changed_on_disk(current_source, self.disk_signatures.get(self.tabs.select())):
                raise OSError("Source changed on disk; reload or save before compiling")
            source = resolve_latex_master(
                current_source, content, self.latex_masters.get(self.tabs.select()))
            # A master opened elsewhere in the editor must be saved before
            # starting an external compile; never use an older disk version.
            for tab, (other_widget, other_editor) in self.views.items():
                other_path = other_editor.state.buffer.path
                if other_path and Path(other_path).expanduser().resolve() == source:
                    current_text = other_widget.get("1.0", "end-1c")
                    if current_text != self.saved_snapshots.get(tab, current_text):
                        raise ValueError("Save the LaTeX master buffer before compiling")
                    if changed_on_disk(source, self.disk_signatures.get(tab)):
                        raise ValueError("LaTeX master changed on disk; reload or save it")
                    break
        except (OSError, ValueError) as exc:
            messagebox.showerror("Compile LaTeX", str(exc), parent=self.root)
            return

        self._compile_running = True
        self.latest_synctex_pdfs.pop(source, None)
        engine = self.latex_engine_preference.engine
        self.status.set(f"Compiling {source.name} with {engine} (F4)")
        # Preserve the source tab and leave the original buffer untouched.
        def worker():
            try:
                files = LocalFiles(source.parent)
                result = build_pdf(files, source.name, publish_adjacent=True,
                                   latex_engine=engine)
                payload = (source, result, None)
            except Exception as exc:
                payload = (source, None, str(exc))
            self._compile_results.put(payload)

        Thread(target=worker, name="zefm-lualatex", daemon=True).start()
        self._compile_poll_id = self.root.after(120, self._poll_latex_build)

    def _poll_latex_build(self):
        """Consume compilation results on Tk's main thread only."""
        self._compile_poll_id = None
        try:
            source, result, error = self._compile_results.get_nowait()
        except Empty:
            self._compile_poll_id = self.root.after(120, self._poll_latex_build)
            return
        self._compile_running = False
        if error is not None:
            self.status.set(f"LaTeX build failed: {error}")
            messagebox.showerror("Compile LaTeX", error, parent=self.root)
            return
        self._show_latex_log(source, result)
        self.latest_synctex_pdfs.pop(source, None)
        if result["ok"]:
            from ...server.file_manager import LocalFiles
            pdf = LocalFiles(source.parent).resolve(result["pdf"])
            self.latest_latex_pdfs[source] = pdf
            if result.get("synctex"):
                self.latest_synctex_pdfs[source] = pdf
            self.status.set(f"LaTeX PDF updated: {result.get('output_pdf', pdf.name)}")
            if self.pdf_viewer.viewer == "okular":
                try:
                    launch_okular(pdf)
                except ValueError as exc:
                    self.status.set(f"Okular unavailable: {exc}; opening browser")
                    try:
                        open_browser(pdf.as_uri())
                    except ValueError as browser_exc:
                        messagebox.showerror("PDF Browser", str(browser_exc), parent=self.root)
            else:
                try:
                    open_browser(pdf.as_uri())
                except ValueError as exc:
                    messagebox.showerror("PDF Browser", str(exc), parent=self.root)
        else:
            self.status.set(f"LaTeX failed (exit {result.get('returncode', '?')}); see build log")

    def open_shell_terminal(self):
        """Open an interactive xterm / Terminal.app at the active directory."""
        widget, editor = self.current()
        if widget is None:
            return
        path = editor.state.buffer.path
        cwd = (Path(self.working_directory.initial_directory())
               if self.working_directory.pinned or not path else
               Path(path).expanduser().resolve().parent)
        try:
            open_terminal(cwd)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Open Shell", str(exc), parent=self.root)
            return
        self.status.set(f"Interactive terminal opened in {cwd}")

    def run_shell_once(self):
        """Legacy Shell menu: run one explicit argv command without a shell."""
        from threading import Thread
        if self._run_busy:
            self.status.set("An external command is already executing")
            return
        widget, editor = self.current()
        if widget is None:
            return
        answer = simpledialog.askstring(
            "Run Shell Command",
            "Enter a command and arguments, e.g. ls -lah or python3 --version.\n"
            "Quoted arguments are supported. Pipes and redirection are not.\n"
            "Commands run with your user permissions; timeout: 30 seconds.",
            parent=self.root)
        if answer is None:
            return
        try:
            argv = parse_shell_command(answer)
            filename = editor.state.buffer.path
            cwd = (Path(self.working_directory.initial_directory())
                   if self.working_directory.pinned or not filename else
                   Path(filename).expanduser().resolve().parent)
            if not cwd.is_dir():
                raise ValueError("Working directory does not exist")
        except (OSError, ValueError) as exc:
            messagebox.showerror("Shell command", str(exc), parent=self.root)
            return
        self._run_busy = True
        self.status.set(f"Running: {argv[0]}")
        def worker():
            try:
                result = run_shell_command(argv, cwd)
            except Exception as exc:
                result = {"ok": False, "returncode": None, "log": str(exc)}
            # Same queue as configured Run: one command at a time.
            self._run_results.put((Path(argv[0]), result))
        Thread(target=worker, name="zefm-shell-command", daemon=True).start()
        self._run_poll_id = self.root.after(120, self._poll_run_command)

    def configure_run_command(self):
        """Configure an argv array for this buffer mode, never a shell line."""
        import json
        widget, editor = self.current()
        if widget is None:
            return
        mode = self.buffer_modes[self.tabs.select()].name
        current = (self.run_commands.get(mode)
                   or self.run_commands.script_command(mode))
        answer = simpledialog.askstring(
            "Run command for " + mode,
            "Enter a JSON argument array. {file}, {name}, {dir} are allowed.\n"
            'Example: ["python3", "{file}"]\n'
            "This runs an external program with your user permissions.",
            initialvalue=json.dumps(current if current is not None else
                                    ["python3", "{file}"], ensure_ascii=False),
            parent=self.root)
        if answer is None:
            return
        try:
            parsed = json.loads(answer)
            self.run_commands.set(mode, parsed)
        except (ValueError, TypeError, OSError) as exc:
            messagebox.showerror("Run command", str(exc), parent=self.root)
            return
        self.status.set(f"Saved Run command for {mode}")

    def clear_run_command(self):
        widget, _editor = self.current()
        if widget is None:
            return
        mode = self.buffer_modes[self.tabs.select()].name
        try:
            self.run_commands.clear(mode)
        except OSError as exc:
            messagebox.showerror("Run command", str(exc), parent=self.root)
            return
        self.status.set(f"Cleared Run command for {mode}")

    def run_script(self):
        """Run a saved Python or Perl script using the common Run worker."""
        self.run_configured_command(script=True)

    def run_configured_command(self, *, script=False):
        """Run a saved file; script mode also allows built-in interpreters."""
        from threading import Thread
        widget, editor = self.current()
        if widget is None:
            return
        mode = self.buffer_modes[self.tabs.select()].name
        argv = (self.run_commands.script_command(mode) if script
                else self.run_commands.get(mode))
        if script and argv is None:
            self.status.set("Run Script requires Python or Perl mode")
            return
        if argv is None:
            messagebox.showinfo(
                "Run command", f"No Run command is configured for {mode}.\n"
                "Choose Run → Configure Run Command... first.",
                parent=self.root)
            return
        source_name = editor.state.buffer.path
        if not source_name or widget.get("1.0", "end-1c") != (
                self.saved_snapshots.get(self.tabs.select(), "")):
            messagebox.showwarning("Run command",
                                   "Save this buffer before running its command.",
                                   parent=self.root)
            return
        source = Path(source_name).expanduser().resolve()
        try:
            if not source.is_file() or changed_on_disk(
                    source, self.disk_signatures.get(self.tabs.select())):
                raise OSError("Source changed on disk; reload or save before Run")
        except OSError as exc:
            messagebox.showerror("Run command", str(exc), parent=self.root)
            return
        if self._run_busy:
            self.status.set("A configured Run command is already executing")
            return
        self._run_busy = True
        self.status.set(f"Running {mode} command on {source.name}")
        def worker():
            try:
                result = execute_command(argv, source)
            except Exception as exc:
                result = {"ok": False, "returncode": None, "log": str(exc)}
            self._run_results.put((source, result))
        Thread(target=worker, name="zefm-run-command", daemon=True).start()
        self._run_poll_id = self.root.after(120, self._poll_run_command)

    def _poll_run_command(self):
        self._run_poll_id = None
        try:
            source, result = self._run_results.get_nowait()
        except Empty:
            self._run_poll_id = self.root.after(120, self._poll_run_command)
            return
        self._run_busy = False
        outcome = "SUCCESS" if result["ok"] else "FAILED"
        self.new_buffer(
            text=f"Run {outcome}: {source.name}\n"
                 f"Exit code: {result.get('returncode')}\n\n"
                 + result.get("log", "") + "\n")
        self.status.set(f"Run {outcome.lower()} for {source.name}; see output tab")

    def debug_python(self):
        """Launch pdb in a terminal for a saved Python file; never run via shell."""
        import subprocess,shutil
        widget,editor=self.current()
        if not widget:return
        if self.buffer_modes[self.tabs.select()].name!="python":
            self.status.set("Debug Python requires Python mode");return
        path=editor.state.buffer.path
        if not path or editor.state.buffer.modified:
            messagebox.showinfo("Debug Python","Save the Python buffer before debugging.",parent=self.root)
            return
        terminal=shutil.which("xterm")
        if not terminal:
            messagebox.showerror("Debug Python","Install xterm for interactive pdb (apk add xterm).",parent=self.root)
            return
        try:subprocess.Popen([terminal,"-e",sys.executable,"-m","pdb",path],
                             cwd=str(Path(path).resolve().parent))
        except OSError as exc:messagebox.showerror("Debug Python",str(exc),parent=self.root)

    def run_jq(self):
        """Execute jq on the unsaved buffer, never through a shell."""
        import subprocess
        widget,_=self.current()
        if not widget or self.buffer_modes[self.tabs.select()].name!="json":
            self.status.set("jq requires JSON mode");return
        source=widget.get("1.0","end-1c")
        valid,diagnostic=validate_json(source)
        if not valid:self.status.set(diagnostic);return
        expression=simpledialog.askstring("jq", "Filter (current unsaved buffer):",
            initialvalue=self._json_path() or ".",parent=self.root)
        if expression is None:return
        try:
            result=subprocess.run(["jq",expression],input=source,text=True,
                                  capture_output=True,timeout=10,check=False)
        except (OSError,subprocess.TimeoutExpired) as exc:
            messagebox.showerror("jq",str(exc),parent=self.root);return
        if result.returncode:
            messagebox.showerror("jq",result.stderr[:3000],parent=self.root);return
        self.new_buffer(text=result.stdout)
        self.status.set("jq output opened in new buffer (source unchanged)")

    def go_to_matching_delimiter(self):
        """Jump to a paired delimiter or tag without edits."""
        widget, _editor = self.current()
        if widget is None:
            return False
        mode = self.buffer_modes[self.tabs.select()].name
        if mode not in ("latex", "python", "json", "html", "xml"):
            self.status.set("Go to matching delimiter supports LaTeX, Python, JSON, HTML and XML")
            return False
        source_text = widget.get("1.0", "end-1c")
        if len(source_text) > MAX_CHARS:
            self.status.set("Matching delimiter: buffer exceeds size limit")
            return False
        cursor = len(widget.get("1.0", "insert"))
        if mode in ("html", "xml"):
            from ..markup_tags import matching_tag
            matched = matching_tag(source_text, cursor, mode)
        else:
            matched = (latex_matching_delimiter(source_text, cursor)
                       if mode == "latex"
                       else code_matching_delimiter(source_text, cursor, mode))
        if matched is None:
            self.status.set("Matching delimiter: place the cursor on or after a delimiter")
            return False
        source, partner = matched
        if partner is None:
            self._cursor_highlight(widget)
            at = widget.index(f"1.0 + {source[0]} chars")
            self.status.set(f"Matching delimiter: unmatched delimiter at {at}")
            return False
        # Land immediately after the matching token, allowing the same
        # action to jump back. Quotes and simple brackets are one char;
        # multi-character TeX commands continue to work unchanged.
        target = f"1.0 + {partner[1]} chars"
        widget.mark_set("insert", target)
        widget.see(target)
        widget.focus_set()
        self._cursor_highlight(widget)
        line, column = widget.index(
            f"1.0 + {partner[0]} chars").split(".")
        self.status.set(
            f"{mode.upper()} matching delimiter: line {line}, column {int(column)+1}")
        return True

    def go_to_matching_latex_delimiter(self):
        """Compatibility entry point for the original LaTeX-only command."""
        if self.buffer_modes[self.tabs.select()].name != "latex":
            self.status.set("Go to matching delimiter is for LaTeX buffers")
            return False
        return self.go_to_matching_delimiter()


    def show_python_outline(self):
        """Searchable Python structure, reusing LaTeX outline navigation conventions."""
        widget, _editor = self.current()
        if widget is None:
            return
        source_tab = self.tabs.select()
        if self.buffer_modes[source_tab].name != "python":
            self.status.set("Python Outline requires a Python buffer")
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Python Outline")
        dialog.transient(self.root)
        dialog.geometry("780x470")
        ttk.Label(dialog,
                  text="Functions, methods and classes. Filter by name; "
                       "double-click to jump. Refresh after editing.",
                  padding=(10, 8), wraplength=740).pack(fill="x")
        filter_row = ttk.Frame(dialog, padding=(10, 0, 10, 6))
        filter_row.pack(fill="x")
        ttk.Label(filter_row, text="Filter:").pack(side="left")
        query = tk.StringVar()
        field = ttk.Entry(filter_row, textvariable=query)
        field.pack(side="left", fill="x", expand=True, padx=6)
        container = ttk.Frame(dialog, padding=(10, 0, 10, 0))
        container.pack(fill="both", expand=True)
        listing = tk.Listbox(container, exportselection=False)
        scroll = ttk.Scrollbar(container, command=listing.yview)
        listing.configure(yscrollcommand=scroll.set)
        listing.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        count = tk.StringVar()
        ttk.Label(dialog, textvariable=count, padding=(10, 4)).pack(anchor="w")
        snapshot = ""
        headings = []
        visible = []

        def update(*_):
            visible.clear()
            listing.delete(0, "end")
            term = query.get().strip().casefold()
            for item in headings:
                label = (f"{item.line:>5}  " + "  " * item.level
                         + f"{item.kind} {item.title}")
                if term and term not in label.casefold():
                    continue
                visible.append(item)
                listing.insert("end", label)
            count.set(f"{len(visible)} of {len(headings)} definitions")
            if visible:
                listing.selection_set(0)
                listing.activate(0)

        def refresh():
            nonlocal snapshot, headings
            if source_tab not in self.views:
                dialog.destroy()
                return
            snapshot = widget.get("1.0", "end-1c")
            try:
                headings = python_outline(snapshot)
            except (SyntaxError, ValueError, RecursionError) as exc:
                headings = []
                self.status.set(f"Python Outline parse error: {exc}")
                messagebox.showwarning("Python Outline", str(exc), parent=dialog)
            update()

        def jump(event=None):
            if source_tab not in self.views:
                dialog.destroy()
                return
            selection = listing.curselection()
            if not selection:
                return
            if widget.get("1.0", "end-1c") != snapshot:
                messagebox.showinfo(
                    "Python Outline", "Buffer changed. Choose Refresh first.",
                    parent=dialog)
                return
            item = visible[selection[0]]
            self.tabs.select(source_tab)
            # Python AST columns count UTF-8 bytes; Tk Text counts characters.
            line_text = widget.get(f"{item.line}.0", f"{item.line}.end")
            column = len(line_text.encode("utf-8")[:item.column].decode(
                "utf-8", errors="ignore"))
            target = f"{item.line}.{column}"
            widget.mark_set("insert", target)
            widget.see(target)
            widget.focus_set()
            self._cursor_highlight(widget)
            self.status.set(f"Python Outline: {item.kind} {item.title} at line {item.line}")

        query.trace_add("write", update)
        listing.bind("<Double-Button-1>", jump)
        listing.bind("<Return>", jump)
        controls = ttk.Frame(dialog, padding=10)
        controls.pack(fill="x")
        ttk.Button(controls, text="Go To", command=jump).pack(side="left")
        ttk.Button(controls, text="Refresh", command=refresh).pack(
            side="left", padx=(8, 0))
        ttk.Button(controls, text="Close", command=dialog.destroy).pack(side="right")
        refresh()
        field.focus_set()

    def show_latex_outline(self):
        self._show_document_outline("latex")

    def show_markdown_outline(self):
        self._show_document_outline("markdown")

    def show_html_outline(self):
        self._show_document_outline("html")

    def show_markup_outline(self):
        if self.buffer_modes[self.tabs.select()].name == "html":
            self.show_html_outline()
        else:
            self.show_markdown_outline()

    def _show_document_outline(self, mode):
        """Navigate live document headings using a shared outline dialog."""
        from ..markdown_outline import markdown_outline
        from ..html_outline import html_outline
        name = {"latex": "LaTeX", "markdown": "Markdown", "html": "HTML"}[mode]
        outline = {"latex": latex_outline, "markdown": markdown_outline, "html": html_outline}[mode]
        dialog_title = name + " Document Outline"
        widget, _editor = self.current()
        if widget is None:
            return
        source_tab = self.tabs.select()
        if self.buffer_modes[source_tab].name != mode:
            self.status.set(f"{dialog_title} requires a {name} buffer")
            return
        if len(widget.get("1.0", "end-1c")) > MAX_CHARS:
            self.status.set(f"{dialog_title}: buffer exceeds size limit")
            return

        dialog = tk.Toplevel(self.root)
        dialog.title(dialog_title)
        dialog.transient(self.root)
        dialog.geometry("780x470")
        ttk.Label(
            dialog,
            text="Chapters and sections in this buffer. Filter by title; "
                 "double-click to jump. Refresh after editing.",
            padding=(10, 8), wraplength=740).pack(anchor="w", fill="x")
        filter_row = ttk.Frame(dialog, padding=(10, 0, 10, 6))
        filter_row.pack(fill="x")
        ttk.Label(filter_row, text="Filter:").pack(side="left", padx=(0, 6))
        filter_value = tk.StringVar()
        filter_entry = ttk.Entry(filter_row, textvariable=filter_value)
        filter_entry.pack(side="left", fill="x", expand=True)

        frame = ttk.Frame(dialog, padding=(10, 0, 10, 0))
        frame.pack(fill="both", expand=True)
        listing = tk.Listbox(frame, exportselection=False)
        scrollbar = ttk.Scrollbar(frame, orient="vertical",
                                  command=listing.yview)
        listing.configure(yscrollcommand=scrollbar.set)
        listing.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        counter = tk.StringVar(value="")
        ttk.Label(dialog, textvariable=counter,
                  padding=(10, 4)).pack(anchor="w")

        snapshot = ""
        headings = []
        visible = []

        def update_listing(*_unused):
            visible.clear()
            listing.delete(0, "end")
            query = filter_value.get().strip().casefold()
            indent_base = min((item.level for item in headings), default=0)
            for item in headings:
                if query and query not in (
                        item.kind + " " + item.title).casefold():
                    continue
                visible.append(item)
                line = widget.index(f"1.0 + {item.offset} chars").split(".")[0]
                indented = "  " * (item.level - indent_base)
                star = "*" if item.starred else ""
                title = item.title if len(item.title) < 160 else item.title[:157] + "..."
                listing.insert(
                    "end", f"{int(line):>5}  {indented}{item.kind}{star}: {title}")
            counter.set(f"{len(visible)} of {len(headings)} headings")
            if visible:
                listing.selection_set(0)
                listing.activate(0)

        def refresh():
            nonlocal snapshot, headings
            if source_tab not in self.views:
                dialog.destroy()
                return
            snapshot = widget.get("1.0", "end-1c")
            if len(snapshot) > MAX_CHARS:
                self.status.set(f"{dialog_title}: buffer exceeds size limit")
                dialog.destroy()
                return
            headings = outline(snapshot)
            update_listing()

        def go_to(event=None):
            if source_tab not in self.views:
                dialog.destroy()
                return
            selected = listing.curselection()
            if not selected:
                return
            # An outline position must never be applied to text that changed
            # after the listing was built, even if the headings look the same.
            if widget.get("1.0", "end-1c") != snapshot:
                messagebox.showinfo(
                    dialog_title,
                    "The buffer changed. Choose Refresh to update the outline.",
                    parent=dialog)
                return
            item = visible[selected[0]]
            self.tabs.select(source_tab)
            target = f"1.0 + {item.offset} chars"
            widget.mark_set("insert", target)
            widget.see(target)
            widget.focus_set()
            line, column = widget.index(target).split(".")
            self._cursor_highlight(widget)
            self.status.set(
                f"{name} outline: {item.kind} at line {line}, "
                f"column {int(column)+1} — {item.title}")

        filter_value.trace_add("write", update_listing)
        listing.bind("<Double-Button-1>", go_to)
        listing.bind("<Return>", go_to)
        controls = ttk.Frame(dialog, padding=10)
        controls.pack(fill="x")
        ttk.Button(controls, text="Go To", command=go_to).pack(side="left")
        ttk.Button(controls, text="Refresh", command=refresh).pack(
            side="left", padx=(8, 0))
        ttk.Button(controls, text="Close",
                   command=dialog.destroy).pack(side="right")
        refresh()
        filter_entry.focus_set()

    def navigate_markdown_heading(self, direction):
        from ..markdown_outline import adjacent_heading
        widget, _editor = self.current()
        if widget is None:
            return
        mode = self.buffer_modes[self.tabs.select()].name
        if mode not in ("markdown", "html"):
            self.status.set("Heading navigation requires Markdown or HTML mode")
            return
        text = widget.get("1.0", "end-1c")
        if len(text) > MAX_CHARS:
            self.status.set("Markdown heading navigation: buffer exceeds size limit")
            return
        cursor = len(widget.get("1.0", "insert"))
        if mode == "html":
            from ..html_outline import html_outline
            headings = html_outline(text)
            heading = (next((h for h in headings if h.offset > cursor), None)
                       if direction == "next" else
                       next((h for h in reversed(headings) if h.offset < cursor), None))
        else:
            heading = adjacent_heading(text, cursor, direction)
        if heading is None:
            self.status.set("No " + direction + " heading")
            return
        target = f"1.0 + {heading.offset} chars"
        widget.mark_set("insert", target)
        widget.see(target)
        widget.focus_set()
        self._status(widget)
        self.status.set(f"{heading.kind}: {heading.title}")

    def _current_latex_issues(self):
        """Return (widget, issues), or None if a scan is inappropriate."""
        widget, _editor = self.current()
        if widget is None:
            return None
        if self.buffer_modes[self.tabs.select()].name != "latex":
            self.status.set("LaTeX delimiter check applies to LaTeX buffers")
            return None
        contents = widget.get("1.0", "end-1c")
        if len(contents) > MAX_CHARS:
            self.status.set("LaTeX delimiter check: buffer exceeds size limit")
            return None
        return widget, latex_issues(contents)

    def _jump_latex_issue(self, widget, problems, index):
        """Move only the caret and viewport, preserving Undo and file data."""
        offset, length, description = problems[index]
        # Single unmatched braces highlight red when the caret follows them.
        target = f"1.0 + {offset + (1 if length == 1 else 0)} chars"
        widget.mark_set("insert", target)
        widget.see(target)
        widget.focus_set()
        self._cursor_highlight(widget)
        line, column = widget.index(f"1.0 + {offset} chars").split(".")
        self.status.set(
            f"LaTeX issue {index + 1}/{len(problems)} "
            f"at line {line}, column {int(column) + 1}: {description}")

    def _navigate_latex_issue(self, direction):
        current = self._current_latex_issues()
        if current is None:
            return
        widget, problems = current
        if not problems:
            self.status.set(
                "LaTeX delimiter check: no unmatched braces, environments or math delimiters")
            return
        cursor = len(widget.get("1.0", "insert"))
        # Include the location of an issue whose brace ends at the cursor:
        # repeat navigation should move on to the next/previous problem.
        if direction > 0:
            selected = next((i for i, (pos, length, _reason) in enumerate(problems)
                             if pos + (length == 1) > cursor), 0)
        else:
            selected = next(
                (i for i in range(len(problems) - 1, -1, -1)
                 if problems[i][0] + (problems[i][1] == 1) < cursor),
                len(problems) - 1)
        self._jump_latex_issue(widget, problems, selected)

    def next_latex_issue(self):
        """Move to the next structural LaTeX issue, wrapping at EOF."""
        self._navigate_latex_issue(1)

    def previous_latex_issue(self):
        """Move to the previous structural LaTeX issue, wrapping at BOF."""
        self._navigate_latex_issue(-1)

    def list_latex_issues(self):
        """Show a navigable issue index for the current live LaTeX buffer."""
        current = self._current_latex_issues()
        if current is None:
            return
        widget, problems = current
        if not problems:
            self.status.set(
                "LaTeX delimiter check: no unmatched braces, environments or math delimiters")
            return
        source_tab = self.tabs.select()
        dialog = tk.Toplevel(self.root)
        dialog.title(f"LaTeX Delimiter Issues ({len(problems)})")
        dialog.transient(self.root)
        dialog.geometry("720x380")
        ttk.Label(
            dialog, text="Double-click an issue or select it and choose Go To.",
            padding=(10, 8)).pack(anchor="w")
        frame = ttk.Frame(dialog, padding=(10, 0, 10, 0))
        frame.pack(fill="both", expand=True)
        listing = tk.Listbox(frame, exportselection=False)
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=listing.yview)
        listing.configure(yscrollcommand=scrollbar.set)
        listing.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        for pos, _length, description in problems:
            line, column = widget.index(f"1.0 + {pos} chars").split(".")
            listing.insert("end", f"{int(line):5d}:{int(column) + 1:<4d}  {description}")
        listing.selection_set(0)

        def go_to(event=None):
            # The tab may have been closed while the nonmodal list is open.
            if source_tab not in self.views:
                dialog.destroy()
                return
            selected = listing.curselection()
            if not selected:
                return
            # Recompute from live text to avoid jumping to a stale position
            # after an edit. Do not act on an index that changed meaning.
            current_text = widget.get("1.0", "end-1c")
            if latex_issues(current_text) != problems:
                messagebox.showinfo(
                    "LaTeX Delimiter Issues",
                    "The buffer changed. Reopen the list for updated positions.",
                    parent=dialog)
                return
            self.tabs.select(source_tab)
            self._jump_latex_issue(widget, problems, selected[0])

        listing.bind("<Double-Button-1>", go_to)
        listing.bind("<Return>", go_to)
        controls = ttk.Frame(dialog, padding=10)
        controls.pack(fill="x")
        ttk.Button(controls, text="Go To", command=go_to).pack(side="left")
        ttk.Button(controls, text="Close", command=dialog.destroy).pack(side="right")
        listing.focus_set()

    def select_buffer_mode(self):
        widget,_=self.current()
        if not widget:return
        current=self.buffer_modes[self.tabs.select()].name
        choice=simpledialog.askstring('Buffer Mode',
            'Choose mode ('+', '.join(sorted(self.mode_registry.modes))+'):',
            initialvalue=current,parent=self.root)
        if choice is None:return
        try:mode=self.mode_registry.detect(override=choice.strip())
        except ValueError as exc:
            messagebox.showerror('Buffer Mode',str(exc),parent=self.root);return
        self.buffer_modes[self.tabs.select()]=mode
        self._schedule_highlight(self.tabs.select(), delay=1)
        self._status(widget)

    def _sync_selection(self, widget, editor):
        state=editor.state
        state.buffer.text=widget.get("1.0","end-1c")
        state.point=len(widget.get("1.0","insert"))
        state.mark=None
        try:
            a=widget.index("sel.first");b=widget.index("sel.last")
            start=len(widget.get("1.0",a));end=len(widget.get("1.0",b))
            state.mark=end if state.point==start else start
            if state.point not in (start,end): state.point=end
        except tk.TclError: pass

    def _draw_line_numbers(self, widget, canvas=None):
        """Render numbers in a separate gutter, without changing the buffer."""
        tab = next((key for key, (w, _editor) in self.views.items()
                    if w is widget), None)
        record = self.line_gutters.get(tab)
        if record is None or not record[1]:
            return
        canvas = canvas or record[0]
        canvas.delete("all")
        try:
            index = widget.index("@0,0")
            while True:
                details = widget.dlineinfo(index)
                if details is None:
                    break
                line = int(index.split(".")[0])
                canvas.create_text(40, details[1] + details[3] / 2,
                                   anchor="e", text=str(line),
                                   font=self.editor_font, fill="#555555")
                next_index = widget.index(f"{line + 1}.0")
                if next_index == index or int(next_index.split(".")[0]) <= line:
                    break
                index = next_index
        except tk.TclError:
            pass

    def toggle_line_numbers(self):
        """Original Ctrl+F2 menu toggle; no additions to the saved text."""
        tab = self.tabs.select()
        if tab not in self.line_gutters:
            return
        canvas, enabled = self.line_gutters[tab]
        enabled = not enabled
        self.line_gutters[tab] = (canvas, enabled)
        if enabled:
            canvas.pack(side="left", before=self.views[tab][0], fill="y")
            self._draw_line_numbers(self.views[tab][0], canvas)
        else:
            canvas.pack_forget()
            canvas.delete("all")
        self.status.set("Line numbers " + ("on" if enabled else "off"))

    def refresh_buffer(self):
        """F7: refresh Tk's presentation, never its underlying document.

        Unlike Revert Buffer this operation does not read or write disk,
        reset Undo, move the cursor, or discard unsaved text.
        """
        widget, editor = self.current()
        if widget is None:
            return
        # Recompute the live modified state rather than relying on a delayed
        # <<Modified>> event. This preserves Undo across Save operations.
        tab = self.tabs.select()
        live = widget.get("1.0", "end-1c")
        editor.state.buffer.modified = (
            live != self.saved_snapshots.get(tab, live))
        self._update_title(widget, editor)
        self._status(widget)
        self._draw_line_numbers(widget)
        self._schedule_highlight(tab, delay=1)
        self._check_external_changes()
        self.status.set(
            f"Refreshed buffer display: {Path(editor.state.buffer.path).name if editor.state.buffer.path else 'Untitled'}"
        )
        widget.focus_set()

    def print_buffer(self):
        """Ctrl+P: print the live contents through the browser print dialog.

        Do not auto-save, change editor text, or trigger any printer job.
        The private temporary print previews live until the editor quits.
        """
        widget, editor = self.current()
        if widget is None:
            return
        text = widget.get("1.0", "end-1c")
        title = (Path(editor.state.buffer.path).name
                 if editor.state.buffer.path else "Untitled buffer")
        try:
            if self.print_preview_directory is None:
                self.print_preview_directory = tempfile.TemporaryDirectory(
                    prefix="zefm-print-")
            preview_path = (Path(self.print_preview_directory.name)
                            / ("print-" + uuid4().hex + ".html"))
            write_print_preview(text, title, preview_path)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Print Buffer", str(exc), parent=self.root)
            return
        # Never silently assume that open_browser() succeeded. On some
        # Linux desktops it reports success but opens no visible tab.
        self._show_print_preview_dialog(preview_path, title)

    def _show_print_preview_dialog(self, preview_path, title):
        """Expose a concrete URL and an explicit browser-opening action."""
        dialog = tk.Toplevel(self.root)
        dialog.title(f"Print Buffer — {title}")
        dialog.transient(self.root)
        dialog.geometry("720x210")
        ttk.Label(dialog, text=(
            "Print preview created from the current buffer (including unsaved edits).\n"
            "Choose Open in Browser, then use the browser's Print command "
            "(Ctrl+P) or Save as PDF."),
            padding=12, wraplength=675).pack(anchor="w", fill="x")
        url = preview_path.as_uri()
        address = ttk.Entry(dialog, width=100)
        address.insert(0, url)
        address.pack(fill="x", padx=12, pady=4)
        address.select_range(0, "end")
        def open_preview():
            try:
                opened = open_browser(url)
            except (OSError, ValueError) as exc:
                opened = False
                self.status.set(f"Browser launch failed: {exc}")
            if not opened:
                messagebox.showwarning(
                    "Print Preview",
                    "The browser did not confirm opening the preview. "
                    "Copy the URL below and paste it into your browser's address bar.",
                    parent=dialog)
            else:
                self.status.set(f"Opened print preview for {title}")
        def copy_url():
            self.root.clipboard_clear()
            self.root.clipboard_append(url)
            self.status.set("Print preview URL copied")
        controls = ttk.Frame(dialog)
        controls.pack(fill="x", padx=12, pady=12)
        ttk.Button(controls, text="Open in Browser",
                   command=open_preview).pack(side="left", padx=(0, 8))
        ttk.Button(controls, text="Copy URL",
                   command=copy_url).pack(side="left")
        ttk.Button(controls, text="Close",
                   command=dialog.destroy).pack(side="right")
        self.status.set(f"Print preview ready: {preview_path}")
        dialog.lift()
        dialog.focus_set()

    def _render_clickpad(self):
        """Replace palette buttons, never the current editor contents."""
        for child in self.clickpad_buttons.winfo_children():
            child.destroy()
        name = self.clickpad_palette.get()
        for index, symbol in enumerate(PALETTES.get(name, PALETTES["Math"])):
            ttk.Button(
                self.clickpad_buttons, text=symbol,
                width=max(2, min(10, len(symbol) + 1)),
                command=lambda value=symbol: self._insert_clickpad(value)
            ).grid(row=index // 10, column=index % 10, padx=1, pady=1)

    def _insert_clickpad(self, value):
        """Insert at the active cursor via Tk's Undo-aware Text widget."""
        widget, editor = self.current()
        if widget is None:
            return
        widget.insert("insert", value)
        widget.focus_set()
        self._status(widget)

    def toggle_clickpad(self):
        """Ctrl+F shows or hides a small Unicode/LaTeX character palette."""
        if self.clickpad_frame.winfo_manager():
            self.clickpad_frame.pack_forget()
            self.status.set("ClickPad hidden")
            return
        widget, editor = self.current()
        if editor is not None:
            mode = self.buffer_modes.get(self.tabs.select())
            self.clickpad_palette.set(palette_for(mode.name if mode else "text"))
        self._render_clickpad()
        self.clickpad_frame.pack(side="top", fill="x", before=self.tabs)
        self.status.set("ClickPad shown; choose symbols to insert at cursor")

    def insert_markdown_markup(self, kind):
        self._insert_markup("markdown", kind)

    def insert_latex_markup(self, kind, name=None):
        """Insert a source template or wrap selected text, as one undo step."""
        from ..latex_insert import latex_environment, latex_definition
        widget, _ = self.current()
        if widget is None:
            return
        tab = self.tabs.select()
        if self.buffer_modes[tab].name != "latex":
            self.status.set("Insertion requires LaTeX mode")
            return
        ranges = widget.tag_ranges("sel")
        start, end = (str(ranges[0]), str(ranges[1])) if ranges else (
            widget.index("insert"), widget.index("insert"))
        selected = widget.get(start, end)
        custom = name is None
        if custom:
            name = simpledialog.askstring(
                "LaTeX insertion",
                "Macro name (e.g. RR):" if kind.endswith("command") else "Environment name:",
                parent=self.root)
            if name is None:
                return
            name = name.strip()
        try:
            if kind == "environment":
                argument = ""
                if custom or name in ("tabular", "array", "figure", "table"):
                    argument = simpledialog.askstring(
                        "Environment argument", "Optional arguments (e.g. {cc} or [htbp]):",
                        initialvalue="{cc}" if name in ("tabular", "array") else "",
                        parent=self.root)
                    if argument is None:
                        return
                value, cursor = latex_environment(name, selected, argument)
            else:
                nargs = 0
                title = ""
                if kind == "newtheorem":
                    title = simpledialog.askstring("Theorem title", "Printed title:",
                                                   initialvalue=name.capitalize(), parent=self.root)
                    if title is None:
                        return
                    # A theorem declaration does not have a selected body.
                    if selected:
                        self.status.set("Clear selection before inserting a theorem declaration")
                        return
                else:
                    nargs = simpledialog.askinteger("LaTeX arguments", "Number of arguments (0–9):",
                                                     initialvalue=0, minvalue=0, maxvalue=9,
                                                     parent=self.root)
                    if nargs is None:
                        return
                value, cursor = latex_definition(kind, name, nargs, selected, title)
        except ValueError as exc:
            self.status.set(str(exc))
            return
        widget.edit_separator()
        widget.replace(start, end, value)
        widget.edit_separator()
        widget.tag_remove("sel", "1.0", "end")
        widget.mark_set("insert", f"{start} + {cursor} chars")
        widget.see("insert")
        widget.focus_set()
        self._status(widget)
        if kind != "environment":
            self.status.set("LaTeX definition inserted at cursor; check preamble placement")

    def insert_html_markup(self, kind):
        self._insert_markup("html", kind)

    def _insert_markup(self, mode, kind):
        """Insert a starter or wrap selection as one undo step."""
        widget, _editor = self.current()
        if widget is None:
            return
        if self.buffer_modes[self.tabs.select()].name != mode:
            self.status.set(f"Insertion requires {mode} mode")
            return
        ranges = widget.tag_ranges("sel")
        start, end = (str(ranges[0]), str(ranges[1])) if ranges else (
            widget.index("insert"), widget.index("insert"))
        selected = widget.get(start, end)
        from ..markdown_insert import markdown_markup
        from ..markup_tags import html_markup
        try:
            value, cursor = (markdown_markup if mode == "markdown" else html_markup)(kind, selected)
        except ValueError as exc:
            self.status.set(str(exc))
            return
        widget.edit_separator()
        widget.replace(start, end, value)
        widget.edit_separator()
        widget.tag_remove("sel", "1.0", "end")
        widget.mark_set("insert", f"{start} + {cursor} chars")
        widget.see("insert")
        widget.focus_set()
        self._status(widget)

    def export_markdown_pdf(self):
        """Build saved Markdown or HTML and export a PDF without overwriting."""
        from threading import Thread
        from ...server.document_build import build_pdf
        from ...server.file_manager import LocalFiles
        import shutil
        widget, editor = self.current()
        if widget is None:
            return
        mode = self.buffer_modes[self.tabs.select()].name
        if mode not in ("markdown", "html"):
            self.status.set("Export Document PDF requires Markdown or HTML mode")
            return
        if self._compile_running:
            self.status.set("A document build is already running")
            return
        if self.save_file() is not True:
            return
        source = Path(editor.state.buffer.path).expanduser().resolve()
        if source.suffix.lower() not in (".md", ".markdown", ".html", ".htm"):
            self.status.set("Save with a Markdown or HTML extension first")
            return
        label = "HTML" if source.suffix.lower() in (".html", ".htm") else "Markdown"
        selected = filedialog.asksaveasfilename(
            parent=self.root, title=f"Export {label} PDF",
            initialdir=str(source.parent), initialfile=source.name + ".pdf",
            defaultextension=".pdf", filetypes=[("PDF", "*.pdf")])
        if not selected:
            return
        destination = Path(selected).expanduser()
        if destination.exists() or destination.is_symlink():
            messagebox.showwarning(f"Export {label} PDF",
                "Choose a new PDF filename; existing files will not be overwritten.",
                parent=self.root)
            return
        self._compile_running = True
        results = Queue()
        def worker():
            log = ""
            returncode = None
            try:
                files = LocalFiles(source.parent)
                result = build_pdf(files, source.name, allow_html=True)
                log = result.get("log", "")
                returncode = result.get("returncode")
                if not result["ok"]:
                    results.put((False, "PDF build failed", returncode, log))
                    return
                pdf = files.resolve(result["pdf"])
                # Exclusive creation also protects against a concurrent writer.
                with pdf.open("rb") as incoming:
                    with destination.open("xb") as outgoing:
                        try:
                            shutil.copyfileobj(incoming, outgoing)
                        except Exception:
                            outgoing.close()
                            destination.unlink()
                            raise
                results.put((True, str(destination), returncode, log))
            except Exception as exc:
                results.put((False, str(exc), returncode, log))

        def poll():
            self._compile_poll_id = None
            try:
                ok, detail, returncode, log = results.get_nowait()
            except Empty:
                self._compile_poll_id = self.root.after(120, poll)
                return
            self._compile_running = False
            outcome = "SUCCESS" if ok else "FAILED"
            self.new_buffer(text=(
                f"{label} PDF export {outcome}: {source.name}\n"
                f"Exit code: {returncode}\n"
                f"{detail}\n\n{log}\n"))
            if not ok:
                self.status.set(f"{label} PDF export failed; see log tab")
                return
            self.status.set(f"{label} PDF exported: " + detail)
            try:
                open_browser(destination.resolve().as_uri())
            except ValueError as exc:
                messagebox.showwarning("PDF saved", detail + "\n" + str(exc),
                                       parent=self.root)
        self.status.set(f"Exporting {label} PDF...")
        Thread(target=worker, name="zefm-markdown-pdf", daemon=True).start()
        self._compile_poll_id = self.root.after(120, poll)

    def preview_document(self):
        """Preview a saved document through the local file manager."""
        widget, editor = self.current()
        if widget is None:
            return
        mode = self.buffer_modes[self.tabs.select()].name
        if mode not in ("markdown", "html"):
            self.status.set("Preview Document requires Markdown or HTML mode")
            return
        path = editor.state.buffer.path
        clean = widget.get("1.0", "end-1c") == self.saved_snapshots.get(self.tabs.select())
        if mode == "markdown" and (not path or not clean):
            self.preview_markdown()
            return
        if mode == "html" and (not path or not clean):
            if not messagebox.askyesno("Preview HTML", "Save this HTML document before previewing?",
                                       parent=self.root):
                return
            if self.save_file() is not True:
                return
            path = editor.state.buffer.path
        try:
            source = Path(path).expanduser().resolve()
            if not source.is_file():
                raise ValueError("Save the document before previewing")
            if self.local_browser is not None and source.is_relative_to(self.local_browser.files.root):
                url = self.local_browser.start()
            else:
                url = self.open_local_file_manager(directory=source.parent, open_browser=False)
            if url:
                relative = self.local_browser.files.relative(source)
                open_browser(url + "view?" + urlencode({"path": relative}))
                self.status.set("Document preview opened")
        except (OSError, ValueError) as exc:
            self.status.set(str(exc))

    def preview_markdown(self):
        """Open a rendered snapshot of the current Markdown buffer."""
        from ...server.document_build import render_markdown_text
        from threading import Thread
        widget, editor = self.current()
        if widget is None:
            return
        if self.buffer_modes[self.tabs.select()].name != "markdown":
            self.status.set("Preview Markdown requires Markdown mode")
            return
        # Take the snapshot on the Tk thread; the renderer runs off-thread.
        text = widget.get("1.0", "end-1c")
        path = editor.state.buffer.path
        if self.print_preview_directory is None:
            try:
                self.print_preview_directory = tempfile.TemporaryDirectory(
                    prefix="zefm-preview-")
            except OSError as exc:
                self.status.set(str(exc))
                return
        directory = Path(self.print_preview_directory.name)
        preview = directory / ("markdown-" + uuid4().hex + ".html")
        source_dir = (Path(path).expanduser().resolve().parent if path
                      else Path(self.working_directory.initial_directory()).resolve())
        source = source_dir / (Path(path).name if path else "Untitled.md")
        # Keep an existing browser root when it already contains the source.
        if (self.local_browser is not None
                and source_dir.is_relative_to(self.local_browser.files.root)):
            url = self.local_browser.start()
        else:
            url = self.open_local_file_manager(directory=source_dir, open_browser=False)
        if not url:
            return
        listing_url = url + "listing?" + urlencode(
            {"path": self.local_browser.files.relative(source_dir)})
        from ...server.navigation import preview_navigation
        # Browser launch and file writes do not touch Tk from the worker.
        def worker():
            try:
                markup = render_markdown_text(text, source).decode("utf-8")
                markup = preview_navigation(markup, listing_url)
                preview.write_text(markup, encoding="utf-8")
                open_browser(preview.as_uri())
                result = "Markdown preview opened"
            except (OSError, ValueError) as exc:
                result = f"Markdown preview failed: {exc}"
            results.put(result)

        results = Queue()
        def poll():
            try:
                result = results.get_nowait()
            except Empty:
                self.root.after(120, poll)
                return
            self.status.set(result)
        self.status.set("Rendering Markdown preview...")
        Thread(target=worker, name="zefm-markdown-preview", daemon=True).start()
        self.root.after(120, poll)

    def insert_file_template(self):
        """Initialize an empty buffer without replacing existing text."""
        from ..file_templates import TEMPLATES, file_template
        widget, _editor = self.current()
        if widget is None:
            return
        source = widget.get("1.0", "end-1c")
        if source:
            self.status.set("Insert File Template requires an empty buffer")
            return
        tab = self.tabs.select()
        mode = self.buffer_modes[tab].name
        if mode not in TEMPLATES:
            choice = simpledialog.askstring(
                "Insert File Template", "Choose latex, python, perl, markdown, or html:",
                initialvalue="latex", parent=self.root)
            if choice is None:
                return
            mode = choice.strip().lower()
        try:
            template = file_template(mode, source)
            spec = self.mode_registry.detect(override=mode)
        except ValueError as exc:
            self.status.set(str(exc))
            return
        widget.edit_separator()
        widget.insert("1.0", template.text)
        widget.edit_separator()
        self.buffer_modes[tab] = spec
        widget.mark_set("insert", template.cursor)
        widget.see("insert")
        widget.focus_set()
        self._schedule_highlight(tab, delay=1)
        self._status(widget)

    def action(self, name):
        widget,editor=self.current()
        if not widget:return
        if name in ("Copy","Cut","Paste"):
            # Native Text operations preserve Tk's undo history, selection,
            # OS clipboard and text tags; do not reconstruct the whole buffer.
            event = {"Copy":"<<Copy>>","Cut":"<<Cut>>","Paste":"<<Paste>>"}[name]
            widget.event_generate(event)
            widget.focus_set()
        elif name=="Undo":
            try:widget.edit_undo()
            except tk.TclError:pass
        elif name=="Redo":
            try:widget.edit_redo()
            except tk.TclError:pass
        elif name=="Find":self.find_text()
        elif name=="Replace":self.query_replace()
        elif name=="Continue Find or Replace":self.find_next()
        elif name=="Open":self.open_file()
        elif name=="Insert File Template":self.insert_file_template()
        elif name=="Save":self.save_file()
        elif name=="Save As":self.save_file(as_new=True)
        elif name=="Quit":self.quit()
        elif name=="Debug Python":self.debug_python()
        elif name=="Compile":self.compile_latex()
        elif name=="Run Script":self.run_script()
        elif name in ("Preview Markdown", "Preview Document"):self.preview_document()
        elif name in ("Export Markdown PDF", "Export Document PDF"):self.export_markdown_pdf()
        elif name in ("Markdown Document Outline", "Markup Document Outline"):self.show_markup_outline()
        elif name in ("Next Markdown Heading", "Next Markup Heading"):self.navigate_markdown_heading("next")
        elif name in ("Previous Markdown Heading", "Previous Markup Heading"):self.navigate_markdown_heading("previous")
        elif name=="Shell":self.open_shell_terminal()
        elif name=="Revert Buffer":self.revert_buffer()
        elif name=="Refresh Buffer":self.refresh_buffer()
        elif name=="Print":self.print_buffer()
        elif name=="Toggle ClickPad":self.toggle_clickpad()
        elif name=="Line Numbers":self.toggle_line_numbers()
        elif name=="Go to Line":self.go_to_line()
        elif name=="Go to Record":self.go_to_record()
        elif name=="Next Record":self.navigate_json("next_record")
        elif name=="Previous Record":self.navigate_json("previous_record")
        elif name in ("Go to Matching LaTeX Delimiter", "Go to Matching Delimiter"):self.go_to_matching_delimiter()
        elif name=="LaTeX Document Outline":self.show_latex_outline()
        elif name=="Clear":
            if messagebox.askyesno("Clear buffer","Delete all text in this buffer?",parent=self.root):
                widget.delete("1.0","end")
        else:messagebox.showinfo("Not yet ported",name,parent=self.root)

    def describe_unicode_at_cursor(self):
        from ..unicode_tools import character_description
        widget,_=self.current()
        if widget is None:return
        try:
            start=widget.index('sel.first')
            character=widget.get(start,f'{start} + 1 chars')
        except tk.TclError:
            character=widget.get('insert','insert + 1 chars')
        if not character:
            self.status.set('No Unicode character at cursor')
            return
        self.status.set(character_description(character))

    def describe_unicode_sequence_at_cursor(self):
        from ..unicode_tools import character_context_description
        widget,_=self.current()
        if widget is None:return
        content=widget.get('1.0','end-1c')
        try:position=len(widget.get('1.0','sel.first'))
        except tk.TclError:position=len(widget.get('1.0','insert'))
        if position>=len(content):
            self.status.set('No Unicode character at cursor');return
        try:sequence,descriptions=character_context_description(content,position)
        except ValueError as exc:
            self.status.set(str(exc));return
        messagebox.showinfo('Unicode character sequence',
            f'Sequence: {sequence}\n\n'+ '\n'.join(descriptions),parent=self.root)

    def insert_unicode_codepoint(self):
        from ..unicode_tools import parse_codepoint
        answer=simpledialog.askstring("Unicode", "Code point (e.g. U+05D0, 03BB):",parent=self.root)
        if answer is None:return
        try:char=parse_codepoint(answer)
        except ValueError as exc:
            messagebox.showerror("Invalid Unicode character",str(exc),parent=self.root);return
        widget,_=self.current()
        if widget:
            widget.insert("insert",char)
            widget.focus_set()

    def browse_unicode_range(self, initial=None):
        from ..unicode_tools import unicode_range
        answer=initial if initial is not None else simpledialog.askstring("Unicode range", "Hex start and end (e.g. 0590-05FF):",parent=self.root)
        if answer is None:return
        try:
            points=unicode_range(answer)
        except ValueError as exc:
            messagebox.showerror("Invalid range",str(exc),parent=self.root);return
        dialog=tk.Toplevel(self.root);dialog.title("Unicode characters")
        frame=ttk.Frame(dialog);frame.pack(fill="both",expand=True)
        listing=tk.Listbox(frame,width=56,height=22,font=self.editor_font)
        scroll=ttk.Scrollbar(frame,command=listing.yview)
        listing.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y");listing.pack(side="left",fill="both",expand=True)
        for cp,name in points:listing.insert("end",f"U+{cp:04X}  {chr(cp)}  {name}")
        def insert_selected(event=None):
            selection=listing.curselection()
            if not selection:return
            cp=points[selection[0]][0]
            widget,_=self.current()
            if widget:widget.insert("insert",chr(cp));widget.focus_set()
        listing.bind("<Double-Button-1>",insert_selected)
        listing.bind("<Return>",insert_selected)
        ttk.Button(dialog,text="Insert selected",command=insert_selected).pack(pady=4)

    def search_unicode_characters(self):
        from ..unicode_tools import search_unicode_names
        answer=simpledialog.askstring("Unicode name search",
            "Search Unicode names (e.g. HEBREW LETTER, GREEK SMALL LAMBDA):",
            parent=self.root)
        if answer is None:return
        try:points=search_unicode_names(answer)
        except ValueError as exc:
            messagebox.showerror("Invalid search",str(exc),parent=self.root);return
        dialog=tk.Toplevel(self.root);dialog.title("Unicode name search")
        ttk.Label(dialog,text=f"{len(points)} matching characters (first 200 maximum)").pack()
        frame=ttk.Frame(dialog);frame.pack(fill="both",expand=True)
        listing=tk.Listbox(frame,width=65,height=22,font=self.editor_font,exportselection=False)
        scroll=ttk.Scrollbar(frame,command=listing.yview)
        listing.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y");listing.pack(side="left",fill="both",expand=True)
        for cp,name in points:listing.insert("end",f"U+{cp:04X}  {chr(cp)}  {name}")
        def insert_selected(event=None):
            selection=listing.curselection()
            if not selection:return
            widget,_=self.current()
            if widget:
                widget.insert("insert",chr(points[selection[0]][0]))
                widget.focus_set()
        listing.bind("<Double-Button-1>",insert_selected)
        listing.bind("<Return>",insert_selected)
        ttk.Button(dialog,text="Insert selected",command=insert_selected).pack(pady=4)

    def unicode_quick_characters(self):
        """Convenient recurring mathematical and typographic characters."""
        symbols=[("Greek", "αβγδεθλμπσφωΓΔΠΣΩ"),
                 ("Math", "±×÷≤≥≠≈∞∑∏∫√∂∇∈∉⊂⊆∪∩→↔⇒"),
                 ("Typography", "–—…‘’“”«»°§¶•")]
        dialog=tk.Toplevel(self.root);dialog.title("Insert common Unicode symbols")
        for title,chars in symbols:
            frame=ttk.LabelFrame(dialog,text=title);frame.pack(fill="x",padx=8,pady=5)
            for i,char in enumerate(chars):
                ttk.Button(frame,text=char,width=3,
                    command=lambda c=char:self._insert_unicode_symbol(c)).grid(row=i//12,column=i%12,padx=1,pady=2)

    def _insert_unicode_symbol(self, char):
        widget,_=self.current()
        if widget:
            widget.insert("insert",char)
            widget.focus_set()

    def _save_font_preferences(self):
        settings={key:self.editor_font.actual(key) for key in ("family","size","weight","slant")}
        settings["size"]=abs(int(settings["size"]))
        try:
            write_font(self.font_settings_path,settings)
        except OSError as exc:
            self.status.set(f"Font preference not saved: {exc}")

    def _set_font_style(self, **style):
        self.editor_font.configure(**style)
        self._save_font_preferences()

    def choose_font_family(self):
        """Filter installed fonts and preview scripts before applying."""
        available=sorted(set(tkfont.families(root=self.root)),key=str.casefold)
        dialog=tk.Toplevel(self.root);dialog.title("Editor font chooser")
        dialog.geometry("720x540")
        dialog.transient(self.root)
        filter_text=tk.StringVar()
        row=ttk.Frame(dialog);row.pack(fill="x",padx=8,pady=8)
        ttk.Label(row,text="Filter fonts:").pack(side="left")
        entry=ttk.Entry(row,textvariable=filter_text)
        entry.pack(side="left",fill="x",expand=True,padx=8)
        listing=tk.Listbox(dialog,height=12,exportselection=False)
        listing.pack(fill="both",expand=True,padx=8)
        current=self.editor_font.actual("family")
        preview_font=tkfont.Font(root=self.root,family=current,
            size=abs(self.editor_font.actual("size")),
            weight=self.editor_font.actual("weight"),slant=self.editor_font.actual("slant"))
        preview_options=ttk.Frame(dialog)
        preview_options.pack(fill="x",padx=8)
        ttk.Label(preview_options,text="Size:").pack(side="left")
        size_value=tk.IntVar(value=abs(self.editor_font.actual("size")))
        ttk.Spinbox(preview_options,from_=6,to=72,width=5,textvariable=size_value).pack(side="left",padx=(4,12))
        bold_value=tk.BooleanVar(value=self.editor_font.actual("weight")=="bold")
        italic_value=tk.BooleanVar(value=self.editor_font.actual("slant")=="italic")
        ttk.Checkbutton(preview_options,text="Bold",variable=bold_value).pack(side="left",padx=5)
        ttk.Checkbutton(preview_options,text="Italic",variable=italic_value).pack(side="left",padx=5)
        preview=tk.Text(dialog,height=6,wrap="word",font=preview_font)
        preview.pack(fill="x",padx=8,pady=8)
        preview.insert("1.0","Latin: café cœur naïve\nGreek: α β γ λ π Ω\nMath: ∑ ∫ ∞ √ ≠ ≤ ≥\nHebrew / Yiddish: שלום ייִדיש אַ בֿ אָ פֿ ײַ")
        preview.configure(state="disabled")
        shown=[]
        def refresh(*_):
            shown[:]=[family for family in available if filter_text.get().casefold() in family.casefold()]
            listing.delete(0,"end")
            for family in shown:listing.insert("end",family)
            if shown:
                index=shown.index(current) if current in shown else 0
                listing.selection_set(index);listing.see(index)
                preview_font.configure(family=shown[index])
        def selected(event=None):
            indices=listing.curselection()
            if indices:preview_font.configure(family=shown[indices[0]])
        def preview_style(*_):
            try:
                point_size=int(size_value.get())
                if not 6 <= point_size <= 72:return
                preview_font.configure(size=point_size,
                    weight="bold" if bold_value.get() else "normal",
                    slant="italic" if italic_value.get() else "roman")
            except (ValueError,tk.TclError):
                return
        size_value.trace_add("write",preview_style)
        bold_value.trace_add("write",preview_style)
        italic_value.trace_add("write",preview_style)
        def apply(event=None):
            indices=listing.curselection()
            if indices:
                try:
                    point_size=int(size_value.get())
                    if not 6 <= point_size <= 72:raise ValueError()
                except (ValueError,tk.TclError):
                    messagebox.showerror("Font size","Choose a font size from 6 to 72.",parent=dialog)
                    return
                self._set_font_style(family=shown[indices[0]],size=point_size,
                    weight="bold" if bold_value.get() else "normal",
                    slant="italic" if italic_value.get() else "roman")
                dialog.destroy()
        listing.bind("<<ListboxSelect>>",selected)
        listing.bind("<Double-Button-1>",apply)
        filter_text.trace_add("write",refresh)
        controls=ttk.Frame(dialog);controls.pack(fill="x",padx=8,pady=8)
        ttk.Button(controls,text="Apply font",command=apply).pack(side="right")
        ttk.Button(controls,text="Cancel",command=dialog.destroy).pack(side="right",padx=8)
        refresh();entry.focus_set()

    def choose_font_size(self):
        size=simpledialog.askinteger("Editor font size","Size in points:",parent=self.root,
            initialvalue=abs(self.editor_font.actual("size")),minvalue=6,maxvalue=72)
        if size is not None:self._set_font_style(size=size)

    def _apply_filename_language(self, tab, path):
        """Use original Yiddish defaults for .yid buffers only."""
        if path and Path(path).suffix.casefold() == ".yid":
            self.buffer_languages[tab] = "yi"
            self.buffer_keymaps[tab] = ("Yiddish" if "Yiddish" in self.available_keymaps
                                        else None)
            self._apply_rtl_alignment(tab)

    def _apply_rtl_alignment(self, tab):
        """Align Yiddish paragraphs on the right without altering stored text.

        Tk 8.6/X11 does NOT implement full Unicode BiDi editing. For correct
        mixed-script ordering and cursor movement use the RTL browser editor.
        """
        if tab not in self.views:
            return
        widget, _editor = self.views[tab]
        tag = "zefm-rtl-alignment"
        widget.tag_configure(tag, justify="right")
        if self.buffer_languages.get(tab) == "yi" or self.buffer_keymaps.get(tab) == "Yiddish":
            widget.tag_add(tag, "1.0", "end")
        else:
            widget.tag_remove(tag, "1.0", "end")

    def choose_language(self, language):
        if language not in LANGUAGES:return
        tab=self.tabs.select()
        if not tab:return
        self.buffer_languages[tab]=language
        self._apply_rtl_alignment(tab)
        widget,_=self.current()
        if widget:self._status(widget)

    def choose_keymap(self,name):
        tab=self.tabs.select()
        if not tab:return
        if name is not None and name not in self.available_keymaps:return
        self.buffer_keymaps[tab]=name
        self._apply_rtl_alignment(tab)
        widget,_=self.current()
        if widget:widget.focus_set();self._status(widget)

    def _keymap_input(self,event):
        if self.vim_normal:return None
        name=self.buffer_keymaps.get(self.tabs.select())
        if not name:return None
        # Tk X11 Alt/Mod1 is bit 0x8; Control bit 0x4 is left to commands.
        # On macOS, Option may produce a compose sequence; custom mappings
        # are opt-in and only consume actual Alt/Option modified key events.
        if not (event.state & 0x0008) or (event.state & 0x0004):return None
        if name not in self._keymap_cache:
            try:self._keymap_cache[name]=read_keymap(self.available_keymaps[name])
            except (OSError,ValueError) as exc:
                self.status.set(f"Keymap error: {exc}");return None
        char=translation(self._keymap_cache[name],event.keysym,
                         shift=bool(event.state & 0x0001),alt=True)
        if char is None:return None
        event.widget.insert('insert',char)
        return 'break'

    def show_keymap(self):
        """Display and optionally activate/insert from the original Alt keymaps."""
        names=sorted(name for name in self.available_keymaps if name!='English')
        if not names:
            messagebox.showinfo("Keymaps","No keymap files were found.",parent=self.root)
            return
        dialog=tk.Toplevel(self.root)
        dialog.title("ZEFM keymap reference")
        dialog.geometry("790x530")
        dialog.transient(self.root)
        top=ttk.Frame(dialog);top.pack(fill='x',padx=8,pady=8)
        ttk.Label(top,text="Layout:").pack(side='left')
        active=self.buffer_keymaps.get(self.tabs.select())
        chosen=tk.StringVar(value=active if active in names else ('Yiddish' if 'Yiddish' in names else names[0]))
        selector=ttk.Combobox(top,state='readonly',textvariable=chosen,values=names,width=20)
        selector.pack(side='left',padx=6)
        filter_value=tk.StringVar()
        ttk.Label(top,text="Find:").pack(side='left',padx=(16,4))
        search=ttk.Entry(top,textvariable=filter_value)
        search.pack(side='left',fill='x',expand=True)
        ttk.Label(dialog,text="Key combination     Output      Unicode name(s).  Double-click to insert.",
                  anchor='w').pack(fill='x',padx=8)
        frame=ttk.Frame(dialog);frame.pack(fill='both',expand=True,padx=8,pady=5)
        listing=tk.Listbox(frame,font=self.editor_font,exportselection=False)
        scroll=ttk.Scrollbar(frame,command=listing.yview)
        listing.configure(yscrollcommand=scroll.set)
        listing.pack(side='left',fill='both',expand=True)
        scroll.pack(side='right',fill='y')
        shown=[]
        def get_mapping():
            name=chosen.get()
            if name not in self._keymap_cache:
                self._keymap_cache[name]=read_keymap(self.available_keymaps[name])
            return self._keymap_cache[name]
        def refresh(*unused):
            nonlocal shown
            try:rows=mapping_rows(get_mapping())
            except (OSError,ValueError) as exc:
                messagebox.showerror('Keymaps',str(exc),parent=dialog);return
            term=filter_value.get().casefold().strip()
            shown=[row for row in rows if term in ' '.join(row).casefold()]
            listing.delete(0,'end')
            for chord,chars,description in shown:
                listing.insert('end',f'{chord:17} {chars:8} {description}')
        def insert_selected(event=None):
            selected=listing.curselection()
            if not selected:return
            widget,_=self.current()
            if widget:
                widget.insert('insert',shown[selected[0]][1]);widget.focus_set()
        def copy_reference():
            try:data=mapping_text(get_mapping(),chosen.get())
            except (OSError,ValueError) as exc:
                messagebox.showerror('Keymaps',str(exc),parent=dialog);return
            dialog.clipboard_clear();dialog.clipboard_append(data)
            self.status.set(f'Copied {chosen.get()} keymap to clipboard')
        def activate():
            self.choose_keymap(chosen.get());dialog.destroy()
        selector.bind('<<ComboboxSelected>>',refresh)
        filter_value.trace_add('write',refresh)
        listing.bind('<Double-Button-1>',insert_selected)
        listing.bind('<Return>',insert_selected)
        controls=ttk.Frame(dialog);controls.pack(fill='x',padx=8,pady=8)
        ttk.Button(controls,text='Use this keymap',command=activate).pack(side='left')
        ttk.Button(controls,text='Insert selected',command=insert_selected).pack(side='left',padx=5)
        ttk.Button(controls,text='Copy reference',command=copy_reference).pack(side='left')
        ttk.Button(controls,text='Close',command=dialog.destroy).pack(side='right')
        refresh()
        search.focus_set()

    def search_french_dictionary(self, initial=""):
        """Search the local French-English lexicon without modifying a document."""
        try:
            entries = language_entries(default_lexicon_dir(), "fr")
        except (OSError, UnicodeError, ValueError) as exc:
            messagebox.showerror("French dictionary", str(exc), parent=self.root)
            return
        if not entries:
            messagebox.showinfo("French dictionary",
                "Install fr.jsonl with the dictionary importer first. "
                "See DICTIONARY_MIGRATION.md.", parent=self.root)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("French–English dictionary")
        dialog.transient(self.root)
        dialog.geometry("720x480")
        controls = ttk.Frame(dialog, padding=8)
        controls.pack(fill="x")
        query = tk.StringVar(value=initial)
        entry = ttk.Entry(controls, textvariable=query)
        entry.pack(side="left", fill="x", expand=True)
        direction = tk.StringVar(value="French → English")
        combo = ttk.Combobox(controls, textvariable=direction, state="readonly",
                             values=("French → English", "English → French"), width=19)
        combo.pack(side="left", padx=5)
        prefix = tk.BooleanVar(value=False)
        ttk.Checkbutton(dialog, text="Include words beginning with search term",
                        variable=prefix).pack(anchor="w", padx=8)
        status = tk.StringVar(value=f"{len(entries):,} dictionary entries")
        ttk.Label(dialog, textvariable=status).pack(anchor="w", padx=8, pady=4)
        area = ttk.Frame(dialog, padding=8)
        area.pack(fill="both", expand=True)
        results = tk.Text(area, wrap="word", font=self.editor_font, state="disabled")
        bar = ttk.Scrollbar(area, command=results.yview)
        results.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        results.pack(side="left", fill="both", expand=True)
        results.tag_configure("headword", foreground="#245a9e")
        def search(event=None):
            from ...storage.lexical_morphology import suggest_french
            reverse = direction.get() == "English → French"
            matches = search_french(entries, query.get(),
                reverse=reverse, prefix=prefix.get())
            identities = {(row["word"], row["data"]) for row in matches}
            suggestions = [(row, reason) for row, reason in
                           suggest_french(entries, query.get())
                           if (row["word"], row["data"]) not in identities] if not reverse and not prefix.get() else []
            results.configure(state="normal")
            results.delete("1.0", "end")
            for row in matches:
                results.insert("end", row["word"], "headword")
                results.insert("end", " — " + row["data"] + "\n\n")
            if suggestions:
                results.insert("end", "Possible dictionary headwords (not confirmed translations)\n\n")
                for row, reason in suggestions:
                    results.insert("end", row["word"], "headword")
                    results.insert("end", " — " + row["data"] + " (" + reason + ")\n\n")
            results.configure(state="disabled")
            status.set(f"{len(matches)} results; {len(suggestions)} suggestions" +
                       (" (first 100 matches)" if len(matches) == 100 else ""))
            return "break"
        ttk.Button(controls, text="Search", command=search).pack(side="right")
        ttk.Button(dialog, text="Close", command=dialog.destroy).pack(pady=6)
        entry.bind("<Return>", search)
        combo.bind("<<ComboboxSelected>>", search)
        dialog.bind("<Escape>", lambda event: dialog.destroy())
        entry.focus_set()
        if initial:
            search()

    def _dictionary_lookup_key(self, event):
        # Only intercept Shift+Space in a language-enabled document.
        # Widget binding runs before Tk's normal space insertion.
        if self.buffer_languages.get(self.tabs.select(), "system") == "system":
            return self._vim_key(event)
        self.lookup_lexical_word()
        return "break"

    def lookup_lexical_word(self):
        """Look up a selected/nearby word in the migrated legacy dictionary."""
        tab=self.tabs.select()
        if not tab:return
        language=self.buffer_languages.get(tab,'system')
        if language == 'system':
            self.status.set('Select French or Yiddish under Language to look up a word')
            return
        widget,_=self.current()
        content=widget.get('1.0','end-1c')
        from ...storage.word_notes import word_at
        try:
            selected=(len(widget.get('1.0','sel.first')),
                      len(widget.get('1.0','sel.last')))
        except tk.TclError:selected=None
        term=word_at(content,len(widget.get('1.0','insert')),selection=selected)
        if not term:
            self.status.set('Select a word or position the cursor within one')
            return
        if language == "fr":
            return self.search_french_dictionary(term)
        try:definitions=lookup_lexicon(default_lexicon_dir(),language,term)
        except (OSError,UnicodeError,ValueError) as exc:
            messagebox.showerror('Dictionary',str(exc),parent=self.root)
            return
        dialog=tk.Toplevel(self.root);dialog.title(f'{LANGUAGES[language]}: {term}')
        dialog.geometry('610x320')
        ttk.Label(dialog,text=f'{LANGUAGES[language]} dictionary — {term}',
                  font=self.editor_font).pack(anchor='w',padx=10,pady=9)
        display=tk.Text(dialog,wrap='word',font=self.editor_font,height=12)
        display.pack(fill='both',expand=True,padx=10,pady=4)
        if definitions:
            display.insert('1.0','\n\n'.join(definitions))
        else:
            display.insert('1.0','No entry found. To migrate your original dictionary,\n'
                          'use python3 -m zefm.storage.import_legacy_dictionaries\n'
                          'on a validated JSONL export of the old SQL table.')
        display.configure(state='disabled')
        ttk.Button(dialog,text='Close',command=dialog.destroy).pack(pady=8)

    def expand_dictionary_shortcut(self):
        """Explicit expansion only; does not intercept typing or input methods."""
        tab=self.tabs.select()
        if not tab:return
        language=self.buffer_languages.get(tab,"system")
        widget,_=self.current()
        if language=="system":
            self.status.set("Select French or Yiddish under Language first")
            return
        try:
            entries=language_dictionary(self.dictionary_dir,language)
            content=widget.get("1.0","end-1c")
            cursor=len(widget.get("1.0","insert"))
            match=expand_suffix(content,cursor,entries)
        except (OSError,ValueError) as exc:
            messagebox.showerror("Dictionary",str(exc),parent=self.root)
            return
        if match is None:
            self.status.set("No dictionary shortcut immediately before cursor")
            return
        start,end,replacement=match
        widget.delete(f"1.0 + {start} chars",f"1.0 + {end} chars")
        widget.insert(f"1.0 + {start} chars",replacement)
        widget.focus_set()

    def _get_word_notes(self):
        # Always reload notes from disk: the browser may have edited them since
        # this editor last opened the Notes dialog.
        try:
            self.word_notes = WordNotes()
        except (OSError, ValueError) as exc:
            messagebox.showerror("Notes storage", str(exc), parent=self.root)
            return None
        return self.word_notes

    def _note_document(self):
        widget,editor=self.current()
        if widget is None:return None
        filename=editor.state.buffer.path
        if not filename:
            messagebox.showinfo("Notes","Save the file before attaching a note to a word.",parent=self.root)
            return None
        return str(Path(filename).expanduser().resolve())

    def annotate_word(self):
        """Edit a note for selected text or the Unicode word at the insertion point."""
        filename=self._note_document()
        if filename is None:return
        widget,_=self.current()
        text=widget.get("1.0","end-1c")
        position=len(widget.get("1.0","insert"))
        try:
            selection=(len(widget.get("1.0","sel.first")),
                       len(widget.get("1.0","sel.last")))
        except tk.TclError:
            selection=None
        word=word_at(text,position,selection=selection)
        if not word:
            messagebox.showinfo("Notes","Select a word or place the cursor inside one.",parent=self.root)
            return
        self._edit_word_note(filename,word)

    def _edit_word_note(self,filename,word):
        from html import escape
        store=self._get_word_notes()
        if store is None:return
        old=store.get(filename,word)
        dialog=tk.Toplevel(self.root)
        dialog.title(f"Note: {word[:48]}")
        dialog.transient(self.root)
        dialog.geometry("700x410")
        dialog.minsize(420,210)
        # Pack the Save toolbar FIRST so neither long filenames, words nor
        # large editor fonts can push it below the visible popup.
        buttons=ttk.Frame(dialog)
        buttons.pack(side="top",fill="x",padx=10,pady=(8,5))
        ttk.Label(dialog,text=f"File: {filename}",wraplength=660).pack(anchor="w",padx=10,pady=(2,2))
        ttk.Label(dialog,text=f"Word: {word}",wraplength=660).pack(anchor="w",padx=10,pady=(0,6))
        content=tk.Text(dialog,wrap="word",undo=True,font=self.editor_font,height=10)
        content.pack(side="top",fill="both",expand=True,padx=10,pady=(0,10))
        original=old["data"] if old else ""
        if original:content.insert("1.0",original)
        def current_text():
            return content.get("1.0","end-1c")
        def save(event=None):
            try:
                # Read the live store: a browser Notes change may have happened
                # while the dialog was open. Refuse to overwrite it silently.
                current_store=WordNotes(store.path)
                current_record=current_store.get(filename,word)
                if current_record != old:
                    messagebox.showerror("Save note failed",
                        "This note changed elsewhere. Reopen it before saving.",parent=dialog)
                    return "break"
                current_store.put(filename,word,current_text(),
                                  link=old["link"] if old else escape(word,quote=True))
            except (OSError,ValueError) as exc:
                messagebox.showerror("Save note failed",str(exc),parent=dialog)
                return "break"
            self.status.set(f"Saved note: {word} [{Path(filename).name}]")
            dialog.destroy()
            return "break"
        def delete():
            if not messagebox.askyesno("Delete note",f"Delete note for {word!r}?",parent=dialog):return
            try:
                current_store=WordNotes(store.path)
                if current_store.get(filename,word)!=old:
                    messagebox.showerror("Delete note failed",
                        "This note changed elsewhere. Reopen it before deleting.",parent=dialog)
                    return
                current_store.delete(filename,word)
            except (OSError,ValueError) as exc:
                messagebox.showerror("Delete note failed",str(exc),parent=dialog)
                return
            self.status.set(f"Deleted note: {word} [{Path(filename).name}]")
            dialog.destroy()
        def close():
            if current_text()!=original and not messagebox.askyesno(
                    "Discard note edits?","Close without saving this note?",parent=dialog):
                return
            dialog.destroy()
        ttk.Button(buttons,text="Save Note",command=save).pack(side="left",padx=4)
        ttk.Button(buttons,text="Delete Note",command=delete,
                   state="normal" if old else "disabled").pack(side="left",padx=4)
        ttk.Button(buttons,text="Close",command=close).pack(side="right",padx=4)
        dialog.bind("<Control-s>",save)
        dialog.bind("<Command-s>",save)
        dialog.protocol("WM_DELETE_WINDOW",close)
        content.focus_set()

    def list_word_notes(self):
        filename=self._note_document()
        if filename is None:return
        store=self._get_word_notes()
        if store is None:return
        records=store.for_file(filename)
        dialog=tk.Toplevel(self.root);dialog.title(f"Notes: {Path(filename).name}")
        dialog.transient(self.root)
        dialog.geometry("620x340")
        ttk.Label(dialog,text=f"{len(records)} notes for {filename}",wraplength=590).pack(anchor="w",padx=10,pady=8)
        listing=tk.Listbox(dialog,exportselection=False)
        listing.pack(fill="both",expand=True,padx=10,pady=5)
        for r in records:listing.insert("end",f"{r['word']}  —  {r['data'][:100].replace(chr(10),' ')}")
        def open_note(event=None):
            selection=listing.curselection()
            if not selection:return
            word=records[selection[0]]["word"]
            dialog.destroy()
            self._edit_word_note(filename,word)
        listing.bind("<Double-Button-1>",open_note)
        listing.bind("<Return>",open_note)
        buttons=ttk.Frame(dialog);buttons.pack(pady=5)
        ttk.Button(buttons,text="Open Note",command=open_note).pack(side="left",padx=4)
        ttk.Button(buttons,text="Close",command=dialog.destroy).pack(side="left",padx=4)

    def _make_menus(self):
        from ..command_registry import grouped_editor_menus
        bar=tk.Menu(self.root)
        for group,items in grouped_editor_menus(self.menus).items():
            menu=tk.Menu(bar,tearoff=False)
            if group=="File":
                menu.add_command(label="New Buffer",command=self.new_buffer,accelerator="Ctrl+N")
                menu.add_command(label="Close Buffer",command=self.close_buffer,accelerator="Ctrl+Shift+W")
                menu.add_command(label="Set Working Directory...",command=self.set_working_directory)
                menu.add_command(label="Follow Last File Directory",
                                 command=self.reset_working_directory)
                menu.add_command(label="Open Local File Manager in Browser...",command=self.open_local_file_manager)
                menu.add_command(label="Quick Edit Current File in Browser...",command=self.edit_current_file_in_browser)
                menu.add_command(label="Edit Current File RTL in Browser...",command=self.edit_current_file_rtl)
                menu.add_command(label="Open Local Email Archive in Browser...",command=self.open_local_email_archive)
                self.recent_menu=tk.Menu(menu,tearoff=False,postcommand=self._populate_recent_files)
                menu.add_cascade(label="Recent Files",menu=self.recent_menu)
                menu.add_separator()
            for item in items:
                shortcut=item.shortcut
                shown=shortcut.replace("Ctrl","Cmd") if sys.platform=="darwin" and shortcut else shortcut
                if sys.platform=="darwin" and item.label=="Compile":
                    shown = "F4 / Cmd+Shift+B"
                # Keep the legacy registry key/configuration stable while
                # advertising the expanded Python/JSON behavior in menus.
                visible_label = ("Go to Matching Delimiter"
                                 if item.label == "Go to Matching LaTeX Delimiter"
                                 else item.label)
                if item.label == "Compile":
                    visible_label = "Compile LaTeX"
                menu.add_command(label=visible_label,accelerator=shown or "",
                                 command=lambda name=item.label:self.action(name))
                if shortcut and install_editor_shortcut(item.label,sys.platform):
                    parts=shortcut.split("+")
                    rawkey=parts[-1]
                    shifted="Shift" in parts[:-1]
                    key=(rawkey.upper() if shifted else rawkey.lower()) if len(rawkey)==1 else rawkey
                    modifiers=[{"Ctrl":"Control","Shift":"Shift"}.get(m,m) for m in parts[:-1]]
                    sequence="<"+"-".join(modifiers+[key])+">"
                    self.root.bind_all(sequence,lambda event,name=item.label:self._key(event,name))
                    if sys.platform=="darwin" and shortcut.startswith("Ctrl+"):
                        mac="<"+"-".join(["Command"]+modifiers[1:]+[key])+">"
                        self.root.bind_all(mac,lambda event,name=item.label:self._key(event,name))
            if group == "LaTeX":
                menu.add_separator()
                self._add_latex_insert_menu(menu)
                menu.add_separator()
                menu.add_command(label="Set LaTeX Master...",
                                 command=self.set_latex_master)
                menu.add_command(label="Clear LaTeX Master",
                                 command=self.clear_latex_master)
                menu.add_command(label="Select LaTeX Engine...",
                                 command=self.set_latex_engine)
                menu.add_command(label="Return to LaTeX Source",
                                 command=self.return_to_latex_source)
                menu.add_command(label="View Last LaTeX Build Log",
                                 command=self.view_last_latex_log)
                menu.add_command(label="View Last LaTeX PDF",
                                 command=self.view_last_latex_pdf)
                menu.add_command(label="Next LaTeX Error",
                                 command=self.next_latex_error)
                menu.add_command(label="Forward SyncTeX to PDF",
                                 command=self.forward_synctex)
                menu.add_command(label="Select PDF Viewer...",
                                 command=self.select_pdf_viewer)
                menu.add_command(label="Okular Inverse Search Setup...",
                                 command=self.show_okular_inverse_command)
                menu.add_separator()
                menu.add_command(label="Next LaTeX Delimiter Issue",
                                 command=self.next_latex_issue)
                menu.add_command(label="Previous LaTeX Delimiter Issue",
                                 command=self.previous_latex_issue)
                menu.add_command(label="List LaTeX Delimiter Issues...",
                                 command=self.list_latex_issues)
            if group == "Run":
                menu.add_separator()
                menu.add_command(label="Run One-Off Command (Capture Output)...",
                                 command=self.run_shell_once)
                menu.add_command(label="Configure Run Command...",
                                 command=self.configure_run_command)
                menu.add_command(label="Run Configured Command",
                                 command=self.run_configured_command)
                menu.add_command(label="Clear Run Command",
                                 command=self.clear_run_command)
            if group == "Edit":
                menu.add_separator()
                menu.add_command(label="Select Buffer Mode...",command=self.select_buffer_mode)
            if group == "Python":
                menu.add_separator()
                menu.add_command(label="Python Outline...",command=self.show_python_outline)
            if group == "JSON":
                menu.add_separator()
                menu.add_command(label="JSON Record Outline...",command=self.show_json_record_outline)
                menu.add_command(label="Validate JSON",command=self.validate_buffer)
                menu.add_command(label="Format JSON",command=self.format_json_buffer)
                menu.add_separator()
                menu.add_command(label="Show jq Path at Cursor",command=self.show_json_path)
                menu.add_command(label="Copy jq Path",command=self.copy_json_path)
                menu.add_command(label="JSON Parent",command=lambda:self.navigate_json('parent'))
                menu.add_command(label="JSON First Child",command=lambda:self.navigate_json('child'))
                menu.add_command(label="Jump to JSON Path...",command=self.jump_json_path)
                menu.add_command(label="JSON Next Sibling",command=lambda:self.navigate_json('next'))
                menu.add_command(label="JSON Previous Sibling",command=lambda:self.navigate_json('previous'))
                menu.add_command(label="Get JSON Value at Path...",command=self.json_value_at_path)
                menu.add_command(label="Run jq on Buffer... (external)",command=self.run_jq)
            if group == "Markdown":
                menu.add_separator()
                self._add_markdown_insert_menu(menu)
            bar.add_cascade(label=group,menu=menu)
        unicode_menu=tk.Menu(bar,tearoff=False)
        unicode_menu.add_command(label="Insert Unicode Character (U+...)...",command=self.insert_unicode_codepoint)
        unicode_menu.add_command(label="Describe Character at Cursor",command=self.describe_unicode_at_cursor)
        unicode_menu.add_command(label="Describe Character Sequence at Cursor...",command=self.describe_unicode_sequence_at_cursor)
        unicode_menu.add_command(label="Browse Unicode Range...",command=self.browse_unicode_range)
        blocks=tk.Menu(unicode_menu,tearoff=False)
        for label,spec in (("Hebrew / Yiddish (0590–05FF)","0590-05FF"),
                           ("Greek and Coptic (0370–03FF)","0370-03FF"),
                           ("Mathematical Operators (2200–22FF)","2200-22FF"),
                           ("Arrows (2190–21FF)","2190-21FF"),
                           ("Latin-1 Supplement (00A0–00FF)","00A0-00FF")):
            blocks.add_command(label=label,command=lambda x=spec:self.browse_unicode_range(x))
        unicode_menu.add_cascade(label="Browse Common Blocks",menu=blocks)
        unicode_menu.add_command(label="Search Unicode Names...",command=self.search_unicode_characters)
        unicode_menu.add_command(label="Common Symbols...",command=self.unicode_quick_characters)
        language_menu=tk.Menu(bar,tearoff=False)
        for code,label in LANGUAGES.items():
            language_menu.add_command(label=label,command=lambda lang=code:self.choose_language(lang))
        language_menu.add_separator()
        language_menu.add_command(label="Expand Dictionary Shortcut at Cursor",command=self.expand_dictionary_shortcut)
        from ..command_registry import DICTIONARY_LOOKUP
        language_menu.add_command(label=DICTIONARY_LOOKUP.label,
                                  accelerator=DICTIONARY_LOOKUP.shortcut,
                                  command=self.lookup_lexical_word)
        language_menu.add_command(label="Search French Dictionary...",command=self.search_french_dictionary)
        keymaps_menu=tk.Menu(language_menu,tearoff=False)
        keymaps_menu.add_command(label="System keyboard (off)",command=lambda:self.choose_keymap(None))
        keymaps_menu.add_separator()
        for name in sorted(self.available_keymaps):
            if name=="English":continue  # Original English file duplicates Greek; do not advertise.
            keymaps_menu.add_command(label=name,command=lambda n=name:self.choose_keymap(n))
        language_menu.add_cascade(label="Alt Keymaps (per buffer)",menu=keymaps_menu)
        language_menu.add_command(label="Show Keymap / Keyboard Reference...",command=self.show_keymap)
        language_menu.add_separator()
        language_menu.add_command(label="Edit Yiddish RTL in Browser (Alt keymap)...",
                                  command=self.edit_current_file_rtl)
        bar.add_cascade(label="Language",menu=language_menu)
        notes_menu=tk.Menu(bar,tearoff=False)
        notes_menu.add_command(label="Annotate Selected Word / Word at Cursor...",command=self.annotate_word)
        notes_menu.add_command(label="Notes for Current File...",command=self.list_word_notes)
        bar.add_cascade(label="Notes",menu=notes_menu)
        bar.add_cascade(label="Unicode",menu=unicode_menu)
        fonts=tk.Menu(bar,tearoff=False)
        fonts.add_command(label="Choose Font Family...",command=self.choose_font_family)
        fonts.add_command(label="Choose Font Size...",command=self.choose_font_size)
        fonts.add_separator()
        fonts.add_command(label="Interface Font Size...",
                          command=self.choose_interface_font_size)
        fonts.add_command(label="Toggle Bold",command=lambda:self._set_font_style(weight="normal" if self.editor_font.actual("weight")=="bold" else "bold"))
        fonts.add_command(label="Toggle Italic",command=lambda:self._set_font_style(slant="roman" if self.editor_font.actual("slant")=="italic" else "italic"))
        bar.add_cascade(label="Fonts",menu=fonts)
        self.root.configure(menu=bar)
        if sys.platform=="darwin":
            # macOS may reserve the physical F4 key for system features.
            # Always offer an ordinary Command shortcut to the same handler.
            self.root.bind_all("<Command-Shift-B>",
                               lambda event:self._key(event,"Compile"))
        self.root.bind_all("<Control-n>",lambda e:self._key(e,"New Buffer"))
        self.root.bind_all("<Control-Shift-W>",lambda e:self._key(e,"Close Buffer"))
        if sys.platform=="darwin":
            self.root.bind_all("<Command-n>",lambda e:self._key(e,"New Buffer"))
            self.root.bind_all("<Command-Shift-W>",lambda e:self._key(e,"Close Buffer"))

    def _key(self,event,name):
        if name=="New Buffer":self.new_buffer()
        elif name=="Close Buffer":self.close_buffer()
        else:self.action(name)
        return "break"

    def close_buffer(self):
        tab=self.tabs.select()
        if not tab:return
        widget,editor=self.views[tab]
        # Query live Text contents: <<Modified>> may not have run yet,
        # and Undo after Save can make a formerly clean buffer dirty.
        dirty = (widget.get("1.0", "end-1c")
                 != self.saved_snapshots.get(tab, ""))
        editor.state.buffer.modified = dirty
        if dirty and not messagebox.askyesno(
            "Unsaved changes","Close this buffer without saving?",parent=self.root):
            return
        self._remember_cursor(tab)
        job = self._highlight_jobs.pop(tab, None)
        if job is not None:
            self.root.after_cancel(job)
        self.tabs.forget(tab)
        self._json_record_cache.pop(str(widget), None)
        del self.views[tab]
        self.saved_messages.pop(tab,None)
        self.saved_snapshots.pop(tab,None)
        self.line_gutters.pop(tab,None)
        self.latex_masters.pop(tab,None)
        self.latex_error_lists.pop(tab,None)
        for source, active_tab in list(self.latest_latex_log_tabs.items()):
            if active_tab == tab:
                self.latest_latex_log_tabs.pop(source, None)
        if self.last_latex_log_tab == tab:
            self.last_latex_log_tab = None
        self.disk_signatures.pop(tab,None)
        self.external_dismissals.reset(tab)
        self.external_changed_tabs.discard(tab)
        self.buffer_modes.pop(tab,None)
        self.buffer_languages.pop(tab,None)
        self.buffer_keymaps.pop(tab,None)
        widget.master.destroy()
        if not self.views:self.new_buffer()
        self._refresh_browser_open_paths()

    def query_replace(self):
        """Modeless query-replace; y/n/!/q are handled in a focused prompt."""
        from ..query_replace import QueryReplace
        widget,_=self.current()
        if not widget:return
        needle=simpledialog.askstring("Query Replace","Find:",parent=self.root,
                                     initialvalue=self.search_term)
        if not needle:return
        replacement=simpledialog.askstring("Query Replace","Replace with:",parent=self.root)
        if replacement is None:return
        self.search_term=needle
        session=QueryReplace(widget.get("1.0","end-1c"),needle,replacement,
                             cursor=len(widget.get("1.0","insert")))
        if session.done:
            self.status.set("No occurrences found after cursor")
            return
        prompt=tk.Toplevel(self.root)
        prompt.title("Query Replace")
        prompt.transient(self.root)
        label=ttk.Label(prompt,padding=12)
        label.pack()
        controls=ttk.Frame(prompt,padding=8)
        controls.pack()
        def finish():
            widget.tag_remove("query_match","1.0","end")
            self.status.set(f"Replaced {session.replaced}; skipped {session.skipped}")
            prompt.destroy()
            widget.focus_set()
        def show():
            widget.tag_remove("query_match","1.0","end")
            if session.done:
                finish();return
            a=f"1.0 + {session.match} chars"
            b=f"1.0 + {session.match+len(needle)} chars"
            widget.tag_configure("query_match",background="yellow",foreground="black")
            widget.tag_add("query_match",a,b);widget.see(a)
            label.configure(text=f"Replace {needle!r} with {replacement!r}?")
        def choose(key):
            if not prompt.winfo_exists():return
            old=session.text
            pos=session.match
            session.answer(key)
            if key in ('y','!') and session.text!=old:
                if key=='y':
                    a=f"1.0 + {pos} chars";b=f"1.0 + {pos+len(needle)} chars"
                    widget.delete(a,b);widget.insert(a,replacement)
                else:
                    widget.delete("1.0","end");widget.insert("1.0",session.text)
            show()
            if prompt.winfo_exists():prompt.focus_set()
        for label_text,key in (("Yes (y)","y"),("No (n)","n"),
                               ("All (!)","!"),("Quit (q)","q")):
            ttk.Button(controls,text=label_text,
                       command=lambda k=key:choose(k)).pack(side="left",padx=4)
        def respond(event):
            key=event.char.lower()
            if event.keysym=="Escape":key="q"
            if key in ("y","n","!","q"):
                choose(key)
            return "break"
        prompt.bind("<Key>",respond)
        prompt.protocol("WM_DELETE_WINDOW",lambda:choose("q"))
        show()
        prompt.lift()
        prompt.after_idle(prompt.focus_set)

    def _vim_key(self,event):
        if event.keysym=="Escape":
            self.vim_normal=not self.vim_normal
            self._vim_pending = ""
            widget,_=self.current()
            if widget:self._status(widget)
            return "break"
        if not self.vim_normal:
            mapped=self._keymap_input(event)
            if mapped:return mapped
            return
        if event.state & 0x0c:return  # preserve existing Ctrl/Alt shortcuts
        # Function keys (F1 Save, F5 Undo, F6 Redo, etc.) are registered
        # through the same menu shortcut bindings in either editor mode.
        # Returning "break" here would swallow them before bind_all runs.
        if event.keysym.startswith("F") and event.keysym[1:].isdigit():
            return
        if event.char.isdigit() and (
                self._vim_pending.isdigit() or not self._vim_pending):
            self._vim_pending += event.char
            return "break"
        pending = self._vim_pending
        self._vim_pending = ""
        if event.char == "G":
            self.go_to_line(int(pending) if pending.isdigit() else
                            int(self.current()[0].index("end-1c").split(".")[0]))
            return "break"
        if pending == "g" and event.char == "g":
            self.go_to_line(1)
            return "break"
        if pending in ("]", "[") and event.char == "r":
            self.action("Next Record" if pending == "]" else "Previous Record")
            return "break"
        if event.char in ("g", "]", "["):
            self._vim_pending = event.char
            return "break"
        if event.char=="i":
            self.vim_normal=False
            widget,_=self.current()
            if widget:self._status(widget)
            return "break"
        if event.char in ("/","?",":"):
            self._vim_prompt(event.char);return "break"
        if event.char in ("n","N"):
            self._vim_find(self.vim_direction * (1 if event.char=="n" else -1))
            return "break"
        return "break"  # normal mode must never insert characters

    def _vim_prompt(self,prefix):
        self.command_label.configure(text=prefix)
        self.command_value.set("")
        # This bar is shown only for /, ? and : commands. The Notebook is
        # already packed with expand=True, so inserting the prompt *after*
        # it can leave the command entry unmapped and make '/' look broken.
        # Reserve space above the permanent status row and below the editor.
        self.command_bar.pack(side="bottom", fill="x", before=self.tabs)
        self.command_entry.focus_set()

    def _vim_cancel(self,event=None):
        self.command_bar.pack_forget()
        widget,_=self.current()
        if widget:widget.focus_set()
        return "break"

    def _vim_submit(self,event=None):
        prefix=self.command_label.cget("text")
        value=self.command_value.get()
        self._vim_cancel()
        if prefix in ("/","?"):
            try:re.compile(value)
            except re.error as exc:
                self.status.set(f"Regex error: {exc}");return "break"
            if value:self.search_term=value
            self.vim_direction=1 if prefix=="/" else -1
            self._vim_find(self.vim_direction)
        elif prefix==":":
            if value.strip() in ("noh", "nohlsearch"):
                widget,_=self.current()
                if widget:
                    widget.tag_remove("sel","1.0","end")
                    widget.tag_remove("query_match","1.0","end")
                self.status.set("Search highlighting cleared")
            elif value.strip().isdigit():
                self.go_to_line(int(value.strip()))
            elif re.fullmatch(r"r\s+[0-9]+", value.strip()):
                self.go_to_record(int(value.strip().split()[1]))
            else:
                self._vim_substitute(value)
        return "break"

    def _vim_find(self,direction):
        widget,_=self.current()
        if not widget or not self.search_term:return
        text=widget.get("1.0","end-1c")
        try:regex=re.compile(self.search_term)
        except re.error as exc:self.status.set(f"Regex error: {exc}");return
        pos=len(widget.get("1.0","insert"))
        if direction>0:
            match=regex.search(text,pos)
            if match is None:match=regex.search(text,0,pos)
        else:
            matches=list(regex.finditer(text,0,pos))
            if not matches:matches=list(regex.finditer(text,pos))
            match=matches[-1] if matches else None
        if match:
            widget.tag_remove("sel","1.0","end")
            a=f"1.0 + {match.start()} chars";b=f"1.0 + {match.end()} chars"
            widget.tag_add("sel",a,b)
            widget.mark_set("insert",b if direction>0 else a)
            widget.see(a)
            self.status.set(f"{'/' if direction>0 else '?'}{self.search_term}")
        else:self.status.set("Pattern not found")

    def _vim_substitute(self,command):
        from ..vim_substitute import parse_substitute, substitution_matches
        widget,_=self.current()
        if not widget:return
        try:
            spec=parse_substitute(command)
            text=widget.get("1.0","end-1c")
            if spec.whole_buffer:
                start,end=0,len(text)
            else:
                line=int(widget.index("insert").split(".")[0])
                start=len(widget.get("1.0",f"{line}.0"))
                end=len(widget.get("1.0",f"{line}.end"))
            matches=substitution_matches(text,spec,start,end)
        except (ValueError,re.error,IndexError) as exc:
            self.status.set(f"Substitute: {exc}");return
        if not matches:self.status.set("Pattern not found");return
        # Apply from right to left so original offsets stay valid.
        if not spec.confirm:
            for a,b,repl in reversed(matches):
                widget.delete(f"1.0 + {a} chars",f"1.0 + {b} chars")
                widget.insert(f"1.0 + {a} chars",repl)
            self.status.set(f"{len(matches)} substitution(s)")
            return
        dialog=tk.Toplevel(self.root);dialog.title("Confirm substitution")
        label=ttk.Label(dialog,padding=10);label.pack()
        buttons=ttk.Frame(dialog);buttons.pack(padx=8,pady=8)
        pending=list(matches)
        chosen=[]
        def finish():
            for a,b,repl in reversed(chosen):
                widget.delete(f"1.0 + {a} chars",f"1.0 + {b} chars")
                widget.insert(f"1.0 + {a} chars",repl)
            self.status.set(f"{len(chosen)} substitution(s)")
            dialog.destroy();widget.focus_set()
        def show():
            widget.tag_remove("query_match","1.0","end")
            if not pending:finish();return
            a,b,_=pending[0]
            widget.tag_configure("query_match",background="yellow",foreground="black")
            widget.tag_add("query_match",f"1.0 + {a} chars",f"1.0 + {b} chars")
            widget.see(f"1.0 + {a} chars")
            label.configure(text="Replace highlighted match? y / n / ! / q")
        def choose(key):
            if key=="q":finish();return
            if key=="!":
                chosen.extend(pending);pending.clear()
            elif pending:
                item=pending.pop(0)
                if key=="y":chosen.append(item)
            show()
            if dialog.winfo_exists():dialog.focus_set()
        for title,key in (("Yes (y)","y"),("No (n)","n"),("All (!)","!"),("Quit (q)","q")):
            ttk.Button(buttons,text=title,command=lambda k=key:choose(k)).pack(side="left")
        def keypress(event):
            key=event.char.lower()
            if event.keysym=="Escape":key="q"
            if key in ("y","n","!","q"):choose(key)
            return "break"
        dialog.bind("<Key>",keypress)
        dialog.protocol("WM_DELETE_WINDOW",lambda:choose("q"))
        show();dialog.after_idle(dialog.focus_set)

    def replace_text(self):
        widget,_=self.current()
        if not widget:return
        needle=simpledialog.askstring("Replace","Find:",parent=self.root,
                                     initialvalue=self.search_term)
        if not needle:return
        replacement=simpledialog.askstring("Replace","Replace with:",parent=self.root)
        if replacement is None:return
        self.search_term=needle
        start="1.0"
        count=0
        # Search and replace forward; never re-scan replacement text.
        while True:
            found=widget.search(needle,start,stopindex="end")
            if not found:break
            end=widget.index(f"{found} + {len(needle)} chars")
            widget.delete(found,end)
            widget.insert(found,replacement)
            start=widget.index(f"{found} + {len(replacement)} chars")
            count+=1
        self.status.set(f"Replaced {count} occurrence(s)")

    def find_text(self):
        term=simpledialog.askstring("Find","Search text:",parent=self.root,
                                   initialvalue=getattr(self,"search_term",""))
        if term:
            self.search_term=term
            self.find_next(from_start=True)

    def find_next(self,from_start=False):
        widget,_=self.current()
        term=getattr(self,"search_term","")
        if not widget or not term:return
        start="1.0" if from_start else widget.index("insert")
        found=widget.search(term,start,stopindex="end",nocase=False)
        if not found and not from_start:
            found=widget.search(term,"1.0",stopindex=start,nocase=False)
        if found:
            end=widget.index(f"{found} + {len(term)} chars")
            widget.tag_remove("sel","1.0","end")
            widget.tag_add("sel",found,end)
            widget.mark_set("insert",end)
            widget.see(found);widget.focus_set()
        else:
            self.root.bell()

    def revert_buffer(self):
        """Restore the current buffer from disk, discarding unsaved edits.

        Ctrl+F9 intentionally reverts only the active buffer. Changes made
        since the last Save are abandoned, never changes already saved.
        """
        widget, editor = self.current()
        if widget is None:
            return False
        path = editor.state.buffer.path
        if not path:
            messagebox.showinfo("Revert Buffer",
                "Save this untitled buffer before using Revert Buffer.",
                parent=self.root)
            return False
        current = widget.get("1.0", "end-1c")
        tab = self.tabs.select()
        # Check actual Tk contents rather than delayed <<Modified>> flags.
        if current != self.saved_snapshots.get(tab, current):
            if not messagebox.askyesno("Revert Buffer",
                    "Discard all unsaved changes in this buffer and reload "
                    "the last saved version from disk?\n\n"
                    "This also resets the buffer's Undo history.",
                    parent=self.root):
                self.status.set("Revert Buffer cancelled")
                return False
        try:
            from ..files import open_buffer
            loaded = open_buffer(path)
            signature = disk_signature(path)
        except (OSError, UnicodeError) as exc:
            messagebox.showerror("Revert Buffer failed", str(exc),
                                 parent=self.root)
            return False
        # Preserve live editing position, not the position at the last Save.
        # Map the visible top line as well as the caret if disk edits shifted them.
        from ..reload_position import reload_positions
        caret, top = reload_positions(current, loaded.text,
                                      (widget.index("insert"), widget.index("@0,0")))
        x_fraction = widget.xview()[0]
        # Do not modify any editor text until the disk read succeeds.
        widget.delete("1.0", "end")
        widget.insert("1.0", loaded.text)
        widget.edit_reset()
        widget.edit_modified(False)
        editor.state.buffer = loaded
        editor.state.buffer.modified = False
        self.saved_snapshots[tab] = loaded.text
        self.disk_signatures[tab] = signature
        self.external_dismissals.reset(tab)
        self.external_changed_tabs.discard(tab)
        self.saved_messages[tab] = None
        self.buffer_modes[tab] = self.mode_registry.detect(loaded.path, loaded.text)
        self._schedule_highlight(tab, delay=1)
        self.tabs.tab(tab, text=Path(loaded.path).name)
        self._update_title(widget, editor)
        self._check_external_changes()
        widget.mark_set("insert", caret)
        widget.yview(top)
        widget.xview_moveto(x_fraction)
        widget.see("insert")
        self._draw_line_numbers(widget)
        self._status(widget)
        self.status.set(f"Reloaded {Path(path).name} — line {widget.index('insert').split('.')[0]}")
        widget.focus_set()
        return True

    def set_working_directory(self):
        path = choose_folder(self.root, self.working_directory.initial_directory(),
                             title="Set ZEFM Working Directory")
        if path:
            try:self.working_directory.set_directory(path)
            except ValueError as exc:messagebox.showerror("Working Directory",str(exc),parent=self.root);return
            self.status.set(
                f"Working directory fixed: {self.working_directory.initial_directory()}")

    def reset_working_directory(self):
        """Return file dialogs and Shell to automatic last-file directory."""
        self.working_directory.use_last_file_directory()
        self.status.set(
            "Working directory now follows opened and saved files: "
            + self.working_directory.initial_directory())

    def _populate_recent_files(self):
        """Populate the File → Recent Files submenu using the shared builder."""
        if self.recent_menu is not None:
            self._fill_recent_files_menu(self.recent_menu)

    def _fill_recent_files_menu(self, menu):
        """Build a fresh, current list for either recent-files menu."""
        menu.delete(0, "end")
        if not self.recent_files.entries:
            menu.add_command(label="(No recent files)", state="disabled")
        for index, path in enumerate(self.recent_files.entries, 1):
            # Show full UTF-8 paths to distinguish same-named files.
            menu.add_command(label=f"{index}. {path}",
                             command=lambda p=path: self.open_recent_file(p))
        menu.add_separator()
        menu.add_command(label="Open File...", command=self.open_file)
        menu.add_command(label="Clear Recent Files",
                         command=self._clear_recent_files,
                         state="normal" if self.recent_files.entries else "disabled")

    def _add_latex_insert_menu(self, menu):
        from ..latex_insert import ENVIRONMENTS
        insert = tk.Menu(menu, tearoff=False)
        environments = tk.Menu(insert, tearoff=False)
        for name in ENVIRONMENTS:
            environments.add_command(label=name,
                                     command=lambda n=name: self.insert_latex_markup("environment", n))
        environments.add_separator()
        environments.add_command(label="Custom Environment...",
                                 command=lambda: self.insert_latex_markup("environment"))
        insert.add_cascade(label="Environment", menu=environments)
        insert.add_separator()
        for kind, label in (("newcommand", "New Macro (newcommand)..."),
                            ("renewcommand", "Redefine Macro (renewcommand)..."),
                            ("providecommand", "Provide Macro..."),
                            ("newenvironment", "Define Environment..."),
                            ("newtheorem", "Define Theorem...")):
            insert.add_command(label=label, command=lambda k=kind: self.insert_latex_markup(k))
        menu.add_cascade(label="Insert LaTeX", menu=insert)

    def _add_html_insert_menu(self, menu):
        from ..markup_tags import HTML_ITEMS
        insert = tk.Menu(menu, tearoff=False)
        for kind, label in HTML_ITEMS:
            insert.add_command(label=label, command=lambda k=kind: self.insert_html_markup(k))
        menu.add_cascade(label="Insert HTML", menu=insert)

    def _add_markdown_insert_menu(self, menu):
        from ..markdown_insert import MARKUP_ITEMS
        insert = tk.Menu(menu, tearoff=False)
        for kind, label in MARKUP_ITEMS:
            insert.add_command(label=label,
                               command=lambda k=kind: self.insert_markdown_markup(k))
        menu.add_cascade(label="Insert Markdown", menu=insert)

    def _populate_mode_context_menu(self):
        """Append contextual tools without displacing the Recent Files menu.

        Reuse existing editor actions rather than duplicate their behavior.
        The selected tab determines which tools appear; opening the menu
        leaves the insertion cursor exactly where it was.
        """
        tab = self.tabs.select()
        mode = self.buffer_modes.get(tab)
        name = mode.name if mode else "text"
        popup = self.recent_popup
        tools = tk.Menu(popup, tearoff=False)

        def command(label, callback):
            tools.add_command(label=label, command=callback)

        if name == "python":
            command("Python Outline...", self.show_python_outline)
            command("Debug Python (pdb)", lambda: self.action("Debug Python"))
            command("Run Configured Command", self.run_configured_command)
            command("Configure Run Command...", self.configure_run_command)
            tools.add_separator()
            command("Go to Matching Delimiter",
                    lambda: self.action("Go to Matching LaTeX Delimiter"))
        elif name == "latex":
            self._add_latex_insert_menu(tools)
            command("Compile LaTeX (F4)", lambda: self.action("Compile"))
            command("LaTeX Document Outline...",
                    lambda: self.action("LaTeX Document Outline"))
            command("Return to LaTeX Source", self.return_to_latex_source)
            command("View Last LaTeX Build Log", self.view_last_latex_log)
            command("View Last LaTeX PDF", self.view_last_latex_pdf)
            command("Next LaTeX Error", self.next_latex_error)
            command("Set LaTeX Master...", self.set_latex_master)
            tools.add_separator()
            command("Go to Matching Delimiter",
                    lambda: self.action("Go to Matching LaTeX Delimiter"))
        elif name == "json":
            command("Validate JSON", self.validate_buffer)
            command("Show jq Path at Cursor", self.show_json_path)
            command("Copy jq Path", self.copy_json_path)
            command("Jump to JSON Path...", self.jump_json_path)
            command("Get JSON Value at Path...", self.json_value_at_path)
            tools.add_separator()
            command("Next Record (]r)", lambda: self.action("Next Record"))
            command("Previous Record ([r)", lambda: self.action("Previous Record"))
            command("Go to Record...", lambda: self.action("Go to Record"))
            command("Record Outline...", self.show_json_record_outline)
            command("Run jq on Buffer...", self.run_jq)
            command("Format JSON", self.format_json_buffer)
            command("Go to Matching Delimiter",
                    lambda: self.action("Go to Matching LaTeX Delimiter"))

        if name in ("python", "perl"):
            command("Run Script", lambda: self.action("Run Script"))
        if name == "perl":
            command("Configure Run Command...", self.configure_run_command)
        if name == "markdown":
            command("Preview Document", self.preview_document)
            command("Export Markdown PDF...", self.export_markdown_pdf)
            command("Markdown Document Outline...", self.show_markdown_outline)
            command("Next Markdown Heading", lambda: self.action("Next Markdown Heading"))
            command("Previous Markdown Heading", lambda: self.action("Previous Markdown Heading"))
            tools.add_separator()
            self._add_markdown_insert_menu(tools)
        if name in ("html", "xml"):
            command("Go to Matching Tag", self.go_to_matching_delimiter)
        if name == "html":
            command("Preview Document", self.preview_document)
            command("Export HTML PDF...", self.export_markdown_pdf)
            command("HTML Document Outline...", self.show_html_outline)
            command("Next Heading", lambda: self.navigate_markdown_heading("next"))
            command("Previous Heading", lambda: self.navigate_markdown_heading("previous"))
            self._add_html_insert_menu(tools)
        if name in ("python", "latex", "perl", "markdown", "html"):
            command("Insert File Template", self.insert_file_template)
        if name in ("python", "latex", "json", "perl", "markdown", "html", "xml"):
            popup.add_separator()
            popup.add_cascade(
                label={"python": "Python Tools", "latex": "LaTeX Tools",
                       "json": "JSON / jq Tools", "perl": "Perl Tools", "markdown": "Markdown Tools", "html": "HTML Tools", "xml": "XML Tools"}[name],
                menu=tools)
        else:
            tools.destroy()
        popup.add_separator()
        popup.add_command(
            label="Go to Line... (Ctrl+G)",
            command=lambda: self.action("Go to Line"))

    def _show_recent_files_popup(self, event):
        """Right-click: mode-specific tools and the existing recent-file list."""
        self._dismiss_recent_popup()
        self._fill_recent_files_menu(self.recent_popup)
        self._populate_mode_context_menu()
        # Tk's Menu class owns the popup grab until it unposts the menu.
        # Releasing it immediately leaves the visible menu orphaned on X11.
        self.recent_popup.tk_popup(event.x_root, event.y_root)
        return "break"

    def _dismiss_recent_popup(self, event=None):
        """Use Tk's menu cleanup, including cascades and focus restoration."""
        try:
            if self.recent_popup.winfo_ismapped():
                self.root.tk.call("tk::MenuUnpost", str(self.recent_popup))
        except tk.TclError:
            # Some Tk ports do not expose the menu helper.
            self.recent_popup.unpost()
            if self.recent_popup.grab_current() == self.recent_popup:
                self.recent_popup.grab_release()

    def _check_recent_popup_focus(self, event=None):
        # Focus may temporarily move to a cascade; defer until Tk settles.
        def check():
            if not self.recent_popup.winfo_ismapped():
                return
            focus = self.root.focus_displayof()
            if focus is None or not (
                    str(focus) == str(self.recent_popup)
                    or str(focus).startswith(str(self.recent_popup) + ".")):
                self._dismiss_recent_popup()
        self.root.after_idle(check)

    def _clear_recent_files(self):
        self.recent_files.clear()
        self.status.set('Recent files cleared')

    def open_recent_file(self,path):
        if not Path(path).is_file():
            if messagebox.askyesno('File not found',
                    f'{path}\n\nRemove this missing file from Recent Files?',parent=self.root):
                self.recent_files.forget(path)
            return
        self._open_path(path)

    def _open_path(self,path):
        # Re-select an already-open buffer rather than opening duplicate tabs.
        resolved=Path(path).expanduser().resolve()
        for tab,(widget,editor) in self.views.items():
            old=editor.state.buffer.path
            if old is not None and Path(old).expanduser().resolve()==resolved:
                self.tabs.select(tab)
                widget.focus_set()
                if changed_on_disk(resolved,self.disk_signatures.get(tab)):
                    if editor.state.buffer.modified:
                        messagebox.showwarning("File changed on disk",
                            "The file changed outside ZEFM, but this buffer has unsaved edits. "
                            "Your edits are preserved. Use File → Revert to reload, or Save to confirm an overwrite.",
                            parent=self.root)
                    elif messagebox.askyesno("File changed on disk",
                            f"{resolved.name} changed outside ZEFM. Reload it from disk?",
                            parent=self.root):
                        self.revert_buffer()
                self._status(widget)
                self.recent_files.record(resolved)
                return
        try:
            from ..files import open_buffer
            b=open_buffer(str(resolved))
            self.new_buffer(path=b.path,text=b.text)
            self.working_directory.used_file(b.path)
            self.recent_files.record(b.path)
            self._auto_yiddish_browser()
        except (OSError,UnicodeError) as exc:
            messagebox.showerror('Open failed',str(exc),parent=self.root)

    def open_file(self):
        path = choose_file(self.root, self.working_directory.initial_directory())
        if path:
            self._open_path(path)

    def save_file(self,as_new=False):
        widget,editor=self.current()
        if not widget:return
        path=editor.state.buffer.path
        if as_new or not path:
            path = choose_file(self.root, self.working_directory.initial_directory(),
                               save=True, initialfile=Path(path).name if path else "")
            if not path:
                return
        # A file may have changed in the browser or another program.
        # Check BEFORE writing and leave the editor text untouched on refusal.
        current_tab=self.tabs.select()
        old_path=editor.state.buffer.path
        same_path=(old_path is not None and Path(old_path).expanduser().resolve()==Path(path).expanduser().resolve())
        if same_path:
            try:
                external_change = changed_on_disk(path, self.disk_signatures.get(current_tab))
            except OSError as exc:
                messagebox.showerror("Save blocked",
                    f"Unable to verify the disk version of {Path(path).name}: {exc}",
                    parent=self.root)
                return
        else:
            external_change = False
        if external_change:
            if not messagebox.askyesno("External file changes",
                f"{Path(path).name} has changed on disk since ZEFM opened or last saved it.\n\n"
                "Overwrite the newer disk version with the editor buffer?",
                parent=self.root):
                self.saved_messages[current_tab]=None
                self.save_indicator.set("Save cancelled")
                self.status.set("Save cancelled: file changed outside ZEFM")
                return
        editor.state.buffer.text=widget.get("1.0","end-1c")
        try:
            from ..files import save_buffer
            save_buffer(editor.state.buffer,path)
            self.disk_signatures[current_tab]=disk_signature(path)
            self.external_dismissals.reset(current_tab)
            self._check_external_changes()
            self.working_directory.used_file(path)
            self._refresh_browser_open_paths()
            self.recent_files.record(path)
            self._remember_cursor(current_tab)
            self.tabs.tab(self.tabs.select(),text=path.rsplit("/",1)[-1])
            widget.edit_modified(False)
            editor.state.buffer.modified=False
            self._update_title(widget,editor)
            self.saved_snapshots[current_tab] = editor.state.buffer.text
            if not same_path:
                # Save As changes the source identity. Reload only a preference
                # associated with the new path, not the previous file's master.
                self.latex_masters[current_tab] = self.latex_master_preferences.get(path)
                if not old_path or Path(old_path).suffix.casefold() != Path(path).suffix.casefold():
                    self._apply_filename_language(current_tab, path)
            self.saved_messages[current_tab]=f"Saved: {Path(path).name}"
            self._status(widget)
            return True
        except (OSError,UnicodeError) as exc:
            self.saved_messages[current_tab]=None
            self.save_indicator.set("Save failed")
            messagebox.showerror("Save failed",str(exc),parent=self.root)

    def _drain_browser_requests(self):
        """Process HTTP-originated requests exclusively on the Tk main thread."""
        self.browser_poll_id = None
        try:
            while True:
                path = self.browser_open_requests.get_nowait()
                self._open_path(path)
                self.root.lift()
        except Empty:
            pass
        # Browser Quick Edit saves send path notifications through a Queue.
        # Check only the selected buffer immediately. Inactive buffers are
        # checked when their tabs are selected; no user edits are replaced.
        saved_paths = set()
        try:
            while True:
                saved_paths.add(Path(self.browser_saved_requests.get_nowait()).resolve())
        except Empty:
            pass
        if saved_paths:
            active = self.tabs.select()
            # Notify all matching tabs now, even if they are not selected.
            # Hash only saved paths, not every open file on each timer tick.
            signatures = {}
            for tab, (_widget, editor) in self.views.items():
                path = editor.state.buffer.path
                if not path:
                    continue
                canonical = Path(path).expanduser().resolve()
                if canonical not in saved_paths:
                    continue
                if tab == active:
                    self._check_external_changes()
                    continue
                try:
                    if canonical not in signatures:
                        signatures[canonical] = disk_signature(canonical)
                    pending = self.external_dismissals.pending(
                        tab, self.disk_signatures.get(tab), signatures[canonical])
                except OSError:
                    continue
                self._set_external_changed(tab, pending)
        self._refresh_browser_open_paths()
        if self.local_browser is not None:
            self.browser_poll_id = self.root.after(150, self._drain_browser_requests)

    def edit_current_file_in_browser(self, direction="ltr"):
        """Open the saved buffer in browser Quick Edit, preserving Tk edits.

        Equivalent in purpose to the old Java runQ QuickEditor path. Use an
        existing root-confined browser when possible; the browser never reads
        unsaved Text-widget content. HTTP saves notify the editor via its queue.
        """
        if direction not in ("ltr", "rtl"):
            raise ValueError("Browser editing direction must be ltr or rtl")
        widget, editor = self.current()
        if widget is None:
            return
        path = editor.state.buffer.path
        label = "RTL editing" if direction == "rtl" else "Browser Quick Edit"
        if not path:
            messagebox.showinfo(
                label, "Save the file before editing it in the browser.",
                parent=self.root)
            return
        # The model text follows edits via <<Modified>>, so it is not a
        # trustworthy saved version. Compare to the last disk-saved snapshot.
        tab = self.tabs.select()
        live_text = widget.get("1.0", "end-1c")
        if live_text != self.saved_snapshots.get(tab, ""):
            editor.state.buffer.modified = True
            self._update_title(widget, editor)
            self._status(widget)
            messagebox.showwarning(
                "Unsaved changes",
                "Please save this buffer before editing it in the browser. "
                "ZEFM will not discard unsaved changes.", parent=self.root)
            return
        # Even a clean Tk buffer may be stale if an external editor has
        # modified the disk file before the next periodic poll.
        try:
            stale = changed_on_disk(path, self.disk_signatures.get(tab))
        except OSError as exc:
            messagebox.showerror(label, f"Cannot verify disk file: {exc}",
                                 parent=self.root)
            return
        if stale:
            self._check_external_changes()
            messagebox.showwarning(
                "File changed on disk",
                "The disk file differs from this buffer. Review the external "
                "change notice or reload before opening Browser Quick Edit.",
                parent=self.root)
            return
        try:
            from ...server.http import BrowserServer
            from ...server.file_manager import MAX_EDIT_BYTES
            resolved = Path(path).expanduser().resolve()
            if not resolved.is_file():
                raise OSError(f"File does not exist: {resolved}")
            # Quick Edit is a bounded UTF-8 editor, not a binary file viewer.
            if resolved.stat().st_size > MAX_EDIT_BYTES:
                raise OSError("File is too large for browser Quick Edit (1 MiB maximum).")
            resolved.read_bytes().decode("utf-8")
            if (self.local_browser is not None and
                    not resolved.is_relative_to(self.local_browser.files.root)):
                self.local_browser.close()
                self.local_browser = None
            if self.local_browser is None:
                self.local_browser = BrowserServer(
                    str(resolved.parent),
                    open_in_editor=self.browser_open_requests.put,
                    file_in_use=self._browser_file_in_use,
                    file_saved=self.browser_saved_requests.put)
            url = self.local_browser.start()
            if self.browser_poll_id is None:
                self.browser_poll_id = self.root.after(150, self._drain_browser_requests)
            relative = self.local_browser.files.relative(resolved)
            open_browser(url + "edit?" + urlencode({"path": relative, "dir": direction}))
            self.status.set("Browser Quick Edit opened; Save there, then review the disk-change notice in TPEditor.")
        except (OSError, UnicodeError, ValueError) as exc:
            messagebox.showerror(label, str(exc), parent=self.root)

    def _auto_yiddish_browser(self):
        """Open saved .yid in native BiDi, without replacing a live server."""
        widget, editor = self.current()
        if widget is None:
            return
        path = editor.state.buffer.path
        if not path or Path(path).suffix.casefold() != ".yid" or not Path(path).is_file():
            return
        # An automatically opened document must not invalidate other browser
        # tabs by closing a server rooted elsewhere. The explicit RTL button
        # remains available for that case.
        if (self.local_browser is not None and
                not Path(path).resolve().is_relative_to(self.local_browser.files.root)):
            self.status.set("Yiddish keymap active; use RTL Browser to open this file outside the current browser root.")
            return
        self.edit_current_file_rtl()

    def edit_current_file_rtl(self):
        """Open the current saved file in native browser RTL editing."""
        return self.edit_current_file_in_browser(direction="rtl")

    def open_local_file_manager(self, directory=None, port=0, open_browser=True):
        """Start or reuse the loopback file manager.

        The File menu calls this with no arguments.  The unified launcher can
        explicitly select the directory/port and whether to open a browser.
        Both modes share one server and the same Tk-safe editor callbacks.
        """
        from ...server.http import BrowserServer
        from ...server.browser_location import browser_location
        from urllib.parse import urlencode
        browse_root, start = browser_location(
            self.working_directory.home,
            self.working_directory.initial_directory(),
            explicit_root=directory)
        root = str(browse_root)
        try:
            if (self.local_browser is not None
                    and (self.local_browser.files.root != Path(root)
                         or (port and self.local_browser.server.server_address[1] != port))):
                self.local_browser.close()
                self.local_browser = None
            if self.local_browser is None:
                self.local_browser = BrowserServer(
                    root, port=port, open_in_editor=self.browser_open_requests.put,
                    file_in_use=self._browser_file_in_use,
                    file_saved=self.browser_saved_requests.put)
            url = self.local_browser.start()
            if self.browser_poll_id is None:
                self.browser_poll_id = self.root.after(150, self._drain_browser_requests)
            listing_url = url + "listing?" + urlencode({"path": start})
            if open_browser:
                from ..browser_launcher import open_browser as launch_browser
                launch_browser(listing_url)
            self.status.set(f"ZEFM file listing: {listing_url} (root: {root})")
            return url
        except (OSError, ValueError) as exc:
            messagebox.showerror("Local file manager", str(exc), parent=self.root)
            return None

    def open_local_email_archive(self):
        """Open existing local Maildir accounts without fetching or sending mail."""
        from ...server.mail_archive import discover_maildirs
        from ...server.mail_http import MailBrowser
        try:
            accounts = discover_maildirs()
            if not accounts:
                selected = choose_folder(
                    self.root, Path.home(),
                    title="Select a Maildir folder (contains cur/ and new/)")
                if not selected:
                    return
                accounts = {"Local": selected}
            if self.mail_browser is None or self.mail_browser.archive.accounts != {
                    label: Path(directory).expanduser().resolve()
                    for label, directory in accounts.items()}:
                if self.mail_browser is not None:
                    self.mail_browser.close()
                self.mail_browser = MailBrowser(accounts)
            url = self.mail_browser.start()
            open_browser(url)
            self.status.set(f"Local Maildir browser: {url} ({', '.join(accounts)})")
        except (OSError, ValueError) as exc:
            messagebox.showerror("Local email archive", str(exc), parent=self.root)

    def quit(self):
        # The model text may already equal unsaved Tk content after a
        # <<Modified>> callback. Compare to each tab's last saved snapshot.
        dirty_tabs = [
            tab for tab, (widget, _editor) in self.views.items()
            if widget.get("1.0", "end-1c")
               != self.saved_snapshots.get(tab, "")
        ]
        if dirty_tabs:
            if not messagebox.askyesno("Unsaved changes","Quit with unsaved buffers?",parent=self.root):
                return
        # Save all tab positions only after quit has been confirmed.
        for tab in list(self.views):
            self._remember_cursor(tab)
        if self._inverse_synctex_poll_id is not None:
            self.root.after_cancel(self._inverse_synctex_poll_id)
            self._inverse_synctex_poll_id = None
        self.inverse_synctex.close()
        if self.print_preview_directory is not None:
            self.print_preview_directory.cleanup()
            self.print_preview_directory = None
        if self._run_poll_id is not None:
            self.root.after_cancel(self._run_poll_id)
            self._run_poll_id = None
        if self._compile_poll_id is not None:
            self.root.after_cancel(self._compile_poll_id)
            self._compile_poll_id = None
        for job in self._highlight_jobs.values():
            self.root.after_cancel(job)
        self._highlight_jobs.clear()
        if self.disk_poll_id is not None:
            self.root.after_cancel(self.disk_poll_id)
            self.disk_poll_id = None
        if self.browser_poll_id is not None:
            self.root.after_cancel(self.browser_poll_id)
            self.browser_poll_id = None
        if self.local_browser is not None:
            self.local_browser.close()
            self.local_browser=None
        if self.mail_browser is not None:
            self.mail_browser.close()
            self.mail_browser = None
        self.root.destroy()

def main():
    window=Window()
    window.root.protocol("WM_DELETE_WINDOW",window.quit)
    window.root.mainloop()

if __name__=="__main__":main()
