"""Mouse-wheel-friendly file chooser for the Tk ZEFM editor.

Unlike some Tk native file dialog builds, a Treeview gives predictable
Linux/X11 Button-4/5 and Windows/macOS MouseWheel behavior. The wheel
scrolls the visible list without changing the selected filename.
No filesystem writes happen in this dialog.
"""
from __future__ import annotations

from pathlib import Path
import tkinter as tk
from tkinter import ttk, messagebox


def wheel_steps(event):
    """Number of visible rows to move; positive means down the file list."""
    number = getattr(event, "num", None)
    if number == 4:
        return -1
    if number == 5:
        return 1
    delta = getattr(event, "delta", 0)
    if not delta:
        return 0
    # X11/macOS and Windows report different units and possibly smooth deltas.
    if abs(delta) >= 120:
        return -int(delta / 120)
    return -1 if delta > 0 else 1


def next_row(items, selected, step):
    """Select a bounded row offset, even with no current selection."""
    if not items:
        return None
    current = selected if selected in items else items[0]
    return items[max(0, min(len(items) - 1, items.index(current) + step))]


# File filters affect only the Open dialog, never Save As. The complete set
# remains available even after selecting a particular extension.
OPEN_FILTERS = {
    "All files": None,
    "LaTeX (*.tex)": frozenset({".tex"}),
    "Python (*.py)": frozenset({".py"}),
    "JSON (*.json)": frozenset({".json"}),
    "JSONL (*.jsonl, *.ndjson)": frozenset({".jsonl", ".ndjson"}),
    "Markdown (*.md, *.markdown)": frozenset({".md", ".markdown"}),
    "All four types": frozenset({".tex", ".py", ".json", ".jsonl", ".ndjson", ".md", ".markdown"}),
}


def directory_entries(folder, extensions=None, *,
                      show_hidden=False, name_query=""):
    """Return sorted entries for extension and filename filters.

    When an extension or a filename search is active, show only matching
    files, never directories. The name query is a case-insensitive substring
    search, not a glob or regular expression. All files with no search keeps
    the historical folder-and-file listing.
    """
    query = name_query.strip().casefold()
    entries = [p for p in Path(folder).iterdir()
               if not p.is_symlink()
               and (show_hidden or not p.name.startswith("."))
               and ((p.is_dir() or p.is_file()) if extensions is None
                    else (p.is_file() and p.suffix.lower() in extensions))
               and (not query or (p.is_file() and query in p.name.casefold()))]
    return sorted(entries, key=lambda p: (not p.is_dir(), p.name.casefold(), p.name))


class FileChooser(tk.Toplevel):
    # Preserve the chosen Open filter when opening another file during this
    # editor session. Save As always lists every file.
    last_open_filter = "All files"

    def __init__(self, parent, initialdir, *, save=False, initialfile=""):
        super().__init__(parent)
        self.withdraw()
        self.parent = parent
        self.save_mode = save
        self.folder = Path(initialdir).expanduser().resolve()
        if not self.folder.is_dir():
            self.folder = Path.home()
        self.result = None
        self.title("ZEFM — " + ("Save As" if save else "Open File"))
        self.geometry("780x530")
        self.minsize(460, 320)
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", self.cancel)

        header = ttk.Frame(self, padding=(10, 8))
        header.pack(fill="x")
        ttk.Button(header, text="Up", command=self.go_up).pack(side="left")
        if not save:
            ttk.Button(header, text="Change Folder...",
                       command=self.change_folder).pack(side="left", padx=(8, 0))
        self.location = tk.StringVar()
        ttk.Label(header, textvariable=self.location, anchor="w").pack(
            side="left", fill="x", expand=True, padx=(10, 0))
        if not save:
            filters = ttk.Frame(self, padding=(10, 0, 10, 8))
            filters.pack(fill="x")
            ttk.Label(filters, text="Show files:").pack(
                side="left", padx=(0, 8))
            self.file_filter = tk.StringVar(value=FileChooser.last_open_filter)
            self.filter_combo = ttk.Combobox(
                filters, state="readonly", width=30,
                textvariable=self.file_filter, values=tuple(OPEN_FILTERS))
            self.filter_combo.pack(side="left")
            self.filter_combo.bind("<<ComboboxSelected>>", self.filter_changed)
            self.show_hidden = tk.BooleanVar(value=False)
            ttk.Checkbutton(
                filters, text="Show hidden files",
                variable=self.show_hidden, command=self.filter_changed,
            ).pack(side="left", padx=(16, 0))
            search_row = ttk.Frame(self, padding=(10, 0, 10, 8))
            search_row.pack(fill="x")
            ttk.Label(search_row, text="Find filename:").pack(
                side="left", padx=(0, 8))
            self.filename_query = tk.StringVar()
            self.search_entry = ttk.Entry(
                search_row, textvariable=self.filename_query)
            self.search_entry.pack(side="left", fill="x", expand=True)
            # Enter opens the highlighted matching file; no match is a no-op.
            self.search_entry.bind(
                "<Return>", lambda event: self.accept() or "break")
            ttk.Button(
                search_row, text="Clear",
                command=lambda: self.filename_query.set("")).pack(
                side="left", padx=(8, 0))
            self.match_count = tk.StringVar()
            ttk.Label(search_row, textvariable=self.match_count,
                      width=12, anchor="e").pack(side="right", padx=(8, 0))
            self.filename_query.trace_add("write", self.search_changed)
            self.bind("<Control-f>", self.focus_search)
        area = ttk.Frame(self, padding=(10, 0))
        area.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(area, columns=("size", "type"), show="tree headings",
                                 selectmode="browse")
        self.tree.heading("#0", text="Name")
        self.tree.heading("size", text="Size")
        self.tree.heading("type", text="Type")
        self.tree.column("#0", minwidth=180, width=450, stretch=True)
        self.tree.column("size", minwidth=65, width=95, anchor="e", stretch=False)
        self.tree.column("type", minwidth=70, width=95, stretch=False)
        bar = ttk.Scrollbar(area, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")

        # Bind on the list, not bind_all: no interference with the editor
        # or other dialogs. Linux wheel buttons and Windows/macOS MouseWheel.
        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.tree.bind(event, self.on_wheel)
            bar.bind(event, self.on_wheel)
            # On X11 an event may hit the blank area surrounding the list.
            area.bind(event, self.on_wheel)
        self.tree.bind("<Double-1>", self.activate)
        self.tree.bind("<Return>", self.activate)
        self.tree.bind("<BackSpace>", lambda event: self.go_up() or "break")

        bottom = ttk.Frame(self, padding=(10, 8))
        bottom.pack(fill="x")
        ttk.Label(bottom, text="File name:").pack(side="left")
        self.name = tk.StringVar(value=initialfile)
        self.name_entry = ttk.Entry(bottom, textvariable=self.name)
        self.name_entry.pack(side="left", fill="x", expand=True, padx=8)
        self.name_entry.bind("<Return>", lambda event: self.accept() or "break")
        ttk.Button(bottom, text="Cancel", command=self.cancel).pack(side="right")
        ttk.Button(bottom, text="Save" if save else "Open",
                   command=self.accept).pack(side="right", padx=(0, 6))
        self.tree.bind("<<TreeviewSelect>>", self.selection_changed)
        self.populate()
        self.deiconify()
        self.grab_set()
        self.tree.focus_set()

    def filter_changed(self, event=None):
        """Refresh the file listing without changing the working directory."""
        if self.save_mode:
            return
        FileChooser.last_open_filter = self.file_filter.get()
        self.name.set("")
        self.populate()

    def focus_search(self, event=None):
        """Focus the chooser's filename search with Ctrl+F."""
        if self.save_mode:
            return
        self.search_entry.focus_set()
        self.search_entry.selection_range(0, "end")
        return "break"

    def search_changed(self, *_unused):
        """Live search is distinct from the exact path/filename field."""
        if self.save_mode:
            return
        # Never leave a stale selected filename when the view is narrowed.
        self.name.set("")
        self.populate()

    def populate(self):
        self.location.set(str(self.folder))
        self.tree.delete(*self.tree.get_children())
        try:
            extensions = (None if self.save_mode else
                          OPEN_FILTERS.get(self.file_filter.get()))
            entries = directory_entries(
                self.folder, extensions=extensions,
                show_hidden=self.save_mode or self.show_hidden.get(),
                name_query="" if self.save_mode else self.filename_query.get())
        except OSError as exc:
            messagebox.showerror("Cannot list directory", str(exc), parent=self)
            entries = []
        self.paths = {}
        for index, path in enumerate(entries):
            try:
                is_dir = path.is_dir()
                size = "" if is_dir else str(path.stat().st_size)
            except OSError:
                continue
            item = str(index)
            self.paths[item] = path
            self.tree.insert("", "end", iid=item, text=path.name,
                             values=(size, "Folder" if is_dir else "File"))
        children = self.tree.get_children()
        if not self.save_mode:
            count = sum(path.is_file() for path in self.paths.values())
            self.match_count.set(f"{count} file{'s' if count != 1 else ''}")
        if children:
            self.tree.selection_set(children[0])
            self.tree.focus(children[0])
            self.tree.see(children[0])

    def on_wheel(self, event):
        """Scroll the viewport, not the selection or filename entry."""
        step = wheel_steps(event)
        if step:
            # Conventional wheel notches move three rows; small trackpad
            # deltas retain finer control. No directory scan or focus change.
            if getattr(event, "num", None) in (4, 5) or abs(getattr(event, "delta", 0) or 0) >= 120:
                step *= 3
            self.tree.yview_scroll(step, "units")
        return "break"

    def selection_changed(self, event=None):
        selected = self.tree.selection()
        if not selected:
            return
        path = self.paths.get(selected[0])
        if path is not None:
            self.name.set(path.name if path.is_file() else "")

    def go_up(self):
        if self.folder.parent != self.folder:
            self.folder = self.folder.parent
            self.name.set("")
            self.populate()

    def change_folder(self):
        """Choose a directory separately from the extension-filtered file list."""
        selected = choose_folder(self, self.folder)
        if selected:
            self.folder = Path(selected).expanduser().resolve()
            self.name.set("")
            self.populate()

    def activate(self, event=None):
        selected = self.tree.selection()
        if selected:
            path = self.paths.get(selected[0])
            if path is not None and path.is_dir():
                self.folder = path
                self.name.set("")
                self.populate()
                return "break"
        self.accept()
        return "break"

    def accept(self):
        name = self.name.get().strip()
        if not name:
            selected = self.tree.selection()
            path = self.paths.get(selected[0]) if selected else None
        else:
            path = Path(name).expanduser()
            if not path.is_absolute():
                path = self.folder / path
        if path is None:
            return
        try:
            path = path.resolve()
            if path.is_dir():
                self.folder = path
                self.name.set("")
                self.populate()
                return
            if not self.save_mode and not path.is_file():
                messagebox.showwarning("File not found", str(path), parent=self)
                return
            if self.save_mode and path.exists():
                if not messagebox.askyesno("Overwrite file?",
                        f"{path.name} already exists. Choose this filename?",
                        parent=self):
                    return
        except OSError as exc:
            messagebox.showerror("File error", str(exc), parent=self)
            return
        self.result = str(path)
        self.cancel()

    def cancel(self):
        self.grab_release()
        self.destroy()


class FolderChooser(tk.Toplevel):
    """Small directory-only chooser with explicit Tk wheel handling."""

    def __init__(self, parent, initialdir, *, title="Choose Folder"):
        super().__init__(parent)
        self.withdraw()
        self.parent = parent
        self.folder = Path(initialdir).expanduser().resolve()
        if not self.folder.is_dir():
            self.folder = Path.home()
        self.result = None
        self.previous_grab = parent.grab_current()
        self.previous_focus = parent.focus_get()
        self.title(title)
        self.geometry("640x440")
        self.minsize(360, 240)
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.bind("<Escape>", lambda event: self.cancel() or "break")

        header = ttk.Frame(self, padding=8)
        header.pack(fill="x")
        ttk.Button(header, text="Up", command=self.go_up).pack(side="left")
        ttk.Button(header, text="Home", command=lambda: self.navigate(Path.home())).pack(side="left", padx=5)
        self.location = tk.StringVar(value=str(self.folder))
        entry = ttk.Entry(header, textvariable=self.location)
        entry.pack(side="left", fill="x", expand=True, padx=5)
        entry.bind("<Return>", lambda event: self.go_to_path() or "break")
        ttk.Button(header, text="Go", command=self.go_to_path).pack(side="left")
        self.show_hidden = tk.BooleanVar(value=False)
        ttk.Checkbutton(self, text="Show hidden folders", variable=self.show_hidden,
                        command=self.populate).pack(anchor="w", padx=10)
        area = ttk.Frame(self, padding=(8, 4))
        area.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(area, show="tree", selectmode="browse")
        self.tree.column("#0", stretch=True, width=500)
        bar = ttk.Scrollbar(area, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        for widget in (self.tree, bar, area):
            for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                widget.bind(event, self.on_wheel)
        self.tree.bind("<Double-1>", self.open_selected)
        self.tree.bind("<Return>", self.open_selected)
        self.tree.bind("<BackSpace>", lambda event: self.go_up() or "break")

        bottom = ttk.Frame(self, padding=8)
        bottom.pack(fill="x")
        ttk.Button(bottom, text="Cancel", command=self.cancel).pack(side="right")
        ttk.Button(bottom, text="Choose Folder", command=self.accept).pack(side="right", padx=6)
        self.populate()
        self.deiconify()
        self.wait_visibility()
        self.grab_set()
        self.tree.focus_set()

    def on_wheel(self, event):
        return FileChooser.on_wheel(self, event)

    def populate(self):
        self.location.set(str(self.folder))
        self.tree.delete(*self.tree.get_children())
        self.paths = {}
        try:
            entries = sorted(
                (p for p in self.folder.iterdir() if p.is_dir()
                 and (self.show_hidden.get() or not p.name.startswith("."))),
                key=lambda p: (p.name.casefold(), p.name))
        except OSError as exc:
            messagebox.showerror("Cannot list folder", str(exc), parent=self)
            return
        for index, path in enumerate(entries):
            item = str(index)
            self.paths[item] = path
            self.tree.insert("", "end", iid=item, text=path.name)
        self.tree.yview_moveto(0)

    def navigate(self, path):
        try:
            path = Path(path).expanduser()
            if not path.is_absolute():
                path = self.folder / path
            path = path.resolve()
            if not path.is_dir():
                raise ValueError("Not an existing folder")
        except (OSError, RuntimeError, ValueError) as exc:
            messagebox.showwarning("Cannot open folder", str(exc), parent=self)
            return
        self.folder = path
        self.populate()

    def go_to_path(self):
        self.navigate(self.location.get().strip())

    def go_up(self):
        self.navigate(self.folder.parent)

    def selected_path(self):
        selected = self.tree.selection()
        return self.paths.get(selected[0]) if selected else None

    def open_selected(self, event=None):
        path = self.selected_path()
        if path is not None:
            self.navigate(path)
        return "break"

    def accept(self):
        # A manually entered path takes precedence; otherwise choose the
        # highlighted directory or the directory currently being browsed.
        typed = self.location.get().strip()
        path = (Path(typed).expanduser() if typed != str(self.folder)
                else self.selected_path() or self.folder)
        try:
            if not path.is_absolute():
                path = self.folder / path
            path = path.resolve()
            if not path.is_dir():
                raise ValueError("Not an existing folder")
        except (OSError, RuntimeError, ValueError) as exc:
            messagebox.showwarning("Cannot choose folder", str(exc), parent=self)
            return
        self.result = str(path)
        self.cancel()

    def cancel(self):
        self.grab_release()
        self.destroy()
        if self.previous_grab is not None and self.previous_grab.winfo_exists():
            self.previous_grab.grab_set()
        if self.previous_focus is not None and self.previous_focus.winfo_exists():
            self.previous_focus.focus_set()


def choose_folder(parent, initialdir, *, title="Choose Folder"):
    dialog = FolderChooser(parent, initialdir, title=title)
    parent.wait_window(dialog)
    return dialog.result


def choose_file(parent, initialdir, *, save=False, initialfile=""):
    dialog = FileChooser(parent, initialdir, save=save, initialfile=initialfile)
    parent.wait_window(dialog)
    return dialog.result
