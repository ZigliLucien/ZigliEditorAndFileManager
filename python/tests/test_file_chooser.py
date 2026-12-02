"""Wheel selection and filesystem ordering for the v60 Tk file chooser."""
from pathlib import Path
import tkinter as tk
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from zefm.editor.gui.file_chooser import (
    wheel_steps, directory_entries, OPEN_FILTERS, FileChooser, FolderChooser)


class WheelTests(unittest.TestCase):
    def test_x11_linux_button_scrolling(self):
        self.assertEqual(wheel_steps(SimpleNamespace(num=4, delta=0)), -1)
        self.assertEqual(wheel_steps(SimpleNamespace(num=5, delta=0)), 1)

    def test_windows_macos_wheel(self):
        self.assertEqual(wheel_steps(SimpleNamespace(num=None, delta=120)), -1)
        self.assertEqual(wheel_steps(SimpleNamespace(num=None, delta=-120)), 1)
        self.assertEqual(wheel_steps(SimpleNamespace(num=None, delta=240)), -2)
        self.assertEqual(wheel_steps(SimpleNamespace(num=None, delta=-240)), 2)
        self.assertEqual(wheel_steps(SimpleNamespace(num=None, delta=1)), -1)
        self.assertEqual(wheel_steps(SimpleNamespace(num=None, delta=-1)), 1)
        self.assertEqual(wheel_steps(SimpleNamespace(num=None, delta=0)), 0)

    def test_wheel_scrolls_viewport_without_selecting_files(self):
        tree = Mock()
        chooser = SimpleNamespace(tree=tree)
        for event, steps in (
                (SimpleNamespace(num=4, delta=0), -3),
                (SimpleNamespace(num=5, delta=0), 3),
                (SimpleNamespace(num=None, delta=-240), 6),
                (SimpleNamespace(num=None, delta=1), -1)):
            tree.reset_mock()
            self.assertEqual(FileChooser.on_wheel(chooser, event), "break")
            tree.yview_scroll.assert_called_once_with(steps, "units")
            tree.selection_set.assert_not_called()
            tree.focus.assert_not_called()
            tree.see.assert_not_called()
        tree.reset_mock()
        self.assertEqual(FileChooser.on_wheel(
            chooser, SimpleNamespace(num=None, delta=0)), "break")
        tree.yview_scroll.assert_not_called()

    def test_directory_sorting(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ("z.txt", "A.txt", "b.txt"):
                (root / name).write_text(name)
            for name in ("subDir", "Another"):
                (root / name).mkdir()
            self.assertEqual([p.name for p in directory_entries(root)],
                             ["Another", "subDir", "A.txt", "b.txt", "z.txt"])

    def test_nonexistent_directory(self):
        with TemporaryDirectory() as temp:
            with self.assertRaises(OSError):
                directory_entries(Path(temp) / "not-there")


class ExtensionFilterTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        for name in ("A.TEX", "b.tex", "program.py", "data.JSON",
                     "notes.md", "readme.markdown", "image.png", "plain.txt",
                      "records.jsonl", "events.NDJSON"):
            (self.folder / name).write_text(name, encoding="utf-8")
        (self.folder / "subfolder").mkdir()
        (self.folder / "subfolder" / "nested.tex").write_text("nested")
        (self.folder / ".zefm").mkdir()
        (self.folder / ".config").mkdir()
        (self.folder / ".private.json").write_text('{"secret": 1}')
        (self.folder / ".bashrc").write_text("config")

    def names(self, extensions):
        return [path.name for path in directory_entries(self.folder, extensions)]

    def test_dotfiles_hidden_by_default_under_json_filter(self):
        json_files = self.names(OPEN_FILTERS["JSON (*.json)"])
        self.assertEqual(json_files, ["data.JSON"])
        self.assertNotIn(".private.json", json_files)
        self.assertNotIn(".config", json_files)
        self.assertNotIn(".zefm", json_files)

        with_hidden = [
            p.name for p in directory_entries(
                self.folder, OPEN_FILTERS["JSON (*.json)"],
                show_hidden=True)]
        self.assertEqual(set(with_hidden), {".private.json", "data.JSON"})
        self.assertNotIn(".config", with_hidden)
        self.assertNotIn(".zefm", with_hidden)
        self.assertNotIn("subfolder", with_hidden)
        # Even with hidden entries visible, nonmatching hidden files
        # must not slip past a JSON extension filter.
        self.assertNotIn(".bashrc", with_hidden)

    def test_all_files_may_show_hidden_when_requested(self):
        default = self.names(None)
        self.assertNotIn(".bashrc", default)
        self.assertNotIn(".zefm", default)
        with_hidden = [
            p.name for p in directory_entries(
                self.folder, show_hidden=True)]
        self.assertIn(".bashrc", with_hidden)
        self.assertIn(".zefm", with_hidden)

    def test_filename_search_combines_with_extension_and_hidden_filters(self):
        def names(extensions, query, hidden=False):
            return [p.name for p in directory_entries(
                self.folder, extensions, show_hidden=hidden,
                name_query=query)]
        tex = OPEN_FILTERS["LaTeX (*.tex)"]
        json_ext = OPEN_FILTERS["JSON (*.json)"]
        self.assertEqual(names(tex, "TEX"), ["A.TEX", "b.tex"])
        self.assertEqual(names(json_ext, "DaTa"), ["data.JSON"])
        self.assertEqual(names(json_ext, "private"), [])
        self.assertEqual(names(json_ext, "private", True), [".private.json"])
        self.assertEqual(names(json_ext, "not-present"), [])
        # A search filters *filenames* even when All files is active;
        # directories do not clutter a searched result.
        self.assertEqual(names(None, "subfolder"), [])
        self.assertEqual(names(None, "program"), ["program.py"])
        self.assertEqual(names(tex, " "), ["A.TEX", "b.tex"])

    def test_extension_choices_are_present(self):
        self.assertEqual(
            list(OPEN_FILTERS),
            ["All files", "LaTeX (*.tex)", "Python (*.py)",
             "JSON (*.json)", "JSONL (*.jsonl, *.ndjson)",
              "Markdown (*.md, *.markdown)",
             "All four types"])

    def test_filters_show_only_matching_files_and_match_case_insensitively(self):
        for label, expected in (
                ("LaTeX (*.tex)", ["A.TEX", "b.tex"]),
                ("Python (*.py)", ["program.py"]),
                ("JSON (*.json)", ["data.JSON"]),
                ("JSONL (*.jsonl, *.ndjson)", ["events.NDJSON", "records.jsonl"]),
                ("Markdown (*.md, *.markdown)", ["notes.md", "readme.markdown"]),
                ("All four types", [
                    "A.TEX", "b.tex", "program.py", "data.JSON",
                    "notes.md", "readme.markdown", "records.jsonl",
                     "events.NDJSON"])):
            with self.subTest(filter=label):
                names = self.names(OPEN_FILTERS[label])
                self.assertEqual(set(names), set(expected))
                self.assertNotIn("subfolder", names)
        self.assertIn("image.png", self.names(OPEN_FILTERS["All files"]))
        self.assertIn("subfolder", self.names(OPEN_FILTERS["All files"]))
        self.assertEqual(self.names(OPEN_FILTERS["All files"]),
                         self.names(None))


class ExtensionFilterGuiTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        for name in ("draft.tex", "program.py", "data.json", "notes.md"):
            (self.folder / name).write_text(name)
        (self.folder / "subfolder").mkdir()
        (self.folder / ".git").mkdir()
        (self.folder / ".config").mkdir()
        (self.folder / ".secret.json").write_text('{"v": 1}')
        (self.folder / ".bashrc").write_text("hidden")
        self.previous_filter = FileChooser.last_open_filter
        FileChooser.last_open_filter = "All files"
        self.addCleanup(
            lambda: setattr(FileChooser, "last_open_filter", self.previous_filter))
        try:
            self.root = tk.Tk()
        except tk.TclError:
            self.skipTest("Tk display unavailable")
        self.addCleanup(
            lambda: self.root.destroy() if self.root.winfo_exists() else None)

    def chooser(self, *, save=False):
        dialog = FileChooser(self.root, self.folder, save=save)
        self.addCleanup(
            lambda: dialog.cancel() if dialog.winfo_exists() else None)
        return dialog

    @staticmethod
    def visible(dialog):
        return {p.name for p in dialog.paths.values()}

    def test_wheel_scrolls_long_listing_without_changing_filename(self):
        for number in range(100):
            (self.folder / f"file-{number:03}.txt").touch()
        dialog = self.chooser()
        self.root.update()
        dialog.tree.yview_moveto(0)
        self.root.update()
        before = dialog.tree.yview()[0]
        selected = dialog.tree.selection()
        dialog.name.set("typed-filename.txt")
        dialog.name_entry.focus_set()
        self.root.update()
        # Exercise the installed widget binding rather than calling the
        # handler directly. The file list must scroll without keyboard focus.
        if self.root.tk.call("tk", "windowingsystem") == "x11":
            dialog.tree.event_generate("<Button-5>", x=10, y=50)
        else:
            dialog.tree.event_generate("<MouseWheel>", delta=-120, x=10, y=50)
        self.root.update()
        self.assertGreater(dialog.tree.yview()[0], before)
        self.assertEqual(dialog.tree.selection(), selected)
        self.assertEqual(dialog.name.get(), "typed-filename.txt")
        if self.root.tk.call("tk", "windowingsystem") == "x11":
            dialog.tree.event_generate("<Button-4>", x=10, y=50)
        else:
            dialog.tree.event_generate("<MouseWheel>", delta=120, x=10, y=50)
        self.root.update()
        self.assertAlmostEqual(dialog.tree.yview()[0], before)

    def test_folder_popup_wheel_and_nested_grab(self):
        for number in range(100):
            (self.folder / f"folder-{number:03}").mkdir()
        dialog = self.chooser()
        self.root.update()
        popup = FolderChooser(dialog, self.folder)
        self.addCleanup(lambda: popup.cancel() if popup.winfo_exists() else None)
        self.root.update()
        self.assertEqual(popup.grab_current(), popup)
        self.assertTrue(all(p.is_dir() for p in popup.paths.values()))
        self.assertNotIn(".git", {p.name for p in popup.paths.values()})
        first = popup.tree.get_children()[0]
        popup.tree.selection_set(first)
        before = popup.tree.yview()[0]
        if self.root.tk.call("tk", "windowingsystem") == "x11":
            popup.tree.event_generate("<Button-5>", x=10, y=50)
        else:
            popup.tree.event_generate("<MouseWheel>", delta=-120, x=10, y=50)
        self.root.update()
        self.assertGreater(popup.tree.yview()[0], before)
        self.assertEqual(popup.tree.selection(), (first,))
        popup.location.set(str(self.folder / "subfolder"))
        popup.accept()
        self.assertEqual(popup.result, str((self.folder / "subfolder").resolve()))
        self.assertEqual(dialog.grab_current(), dialog)

    def test_folder_popup_custom_title_and_root_grab(self):
        self.root.update()
        popup = FolderChooser(self.root, self.folder,
                              title="Set ZEFM Working Directory")
        self.addCleanup(lambda: popup.cancel() if popup.winfo_exists() else None)
        self.assertEqual(popup.title(), "Set ZEFM Working Directory")
        self.assertEqual(popup.grab_current(), popup)
        popup.accept()
        self.assertEqual(popup.result, str(self.folder.resolve()))
        self.assertIsNone(self.root.grab_current())

    def test_folder_popup_navigation_and_cancel(self):
        dialog = self.chooser()
        self.root.update()
        popup = FolderChooser(dialog, self.folder)
        self.addCleanup(lambda: popup.cancel() if popup.winfo_exists() else None)
        popup.show_hidden.set(True)
        popup.populate()
        self.assertIn(".git", {p.name for p in popup.paths.values()})
        popup.navigate("subfolder")
        self.assertEqual(popup.folder, (self.folder / "subfolder").resolve())
        popup.go_up()
        self.assertEqual(popup.folder, self.folder.resolve())
        popup.cancel()
        self.assertIsNone(popup.result)
        self.assertEqual(dialog.grab_current(), dialog)

    def test_filter_switch_and_folder_navigation(self):
        dialog = self.chooser()
        self.assertEqual(self.visible(dialog),
                         {"draft.tex", "program.py", "data.json", "notes.md",
                          "subfolder"})
        dialog.filter_combo.set("LaTeX (*.tex)")
        dialog.filter_changed()
        self.assertEqual(self.visible(dialog), {"draft.tex"})
        self.assertEqual(FileChooser.last_open_filter, "LaTeX (*.tex)")
        # Navigate independently of the file listing using Change Folder.
        with patch(
                "zefm.editor.gui.file_chooser.choose_folder",
                return_value=str(self.folder / "subfolder")) as directory:
            dialog.change_folder()
        directory.assert_called_once()
        self.assertEqual(dialog.folder, (self.folder / "subfolder").resolve())
        self.assertEqual(self.visible(dialog), set())
        dialog.go_up()
        self.assertEqual(self.visible(dialog), {"draft.tex"})
        # The chosen filter persists across the next Open dialog.
        dialog.cancel()
        another = self.chooser()
        self.assertEqual(another.file_filter.get(), "LaTeX (*.tex)")
        self.assertEqual(self.visible(another), {"draft.tex"})
        # Manual filename entry continues to allow an existing file even if
        # the current view is filtered to a different extension.
        another.name.set("program.py")
        another.accept()
        self.assertEqual(another.result, str((self.folder / "program.py").resolve()))

    def test_live_filename_search_works_with_extension_and_clear(self):
        dialog = self.chooser()
        dialog.filter_combo.set("JSON (*.json)")
        dialog.filter_changed()
        self.assertEqual(self.visible(dialog), {"data.json"})
        self.assertEqual(dialog.match_count.get(), "1 file")
        dialog.filename_query.set("DATA")
        self.assertEqual(self.visible(dialog), {"data.json"})
        dialog.filename_query.set("missing")
        self.assertEqual(self.visible(dialog), set())
        self.assertEqual(dialog.match_count.get(), "0 files")
        self.assertEqual(dialog.name.get(), "")
        dialog.filename_query.set("")
        self.assertEqual(self.visible(dialog), {"data.json"})

        dialog.filename_query.set("data")
        dialog.filter_combo.set("LaTeX (*.tex)")
        dialog.filter_changed()
        self.assertEqual(self.visible(dialog), set())
        dialog.filename_query.set("draft")
        self.assertEqual(self.visible(dialog), {"draft.tex"})
        self.assertEqual(dialog.match_count.get(), "1 file")
        dialog.focus_search()
        self.root.update()
        self.assertEqual(self.root.focus_get(), dialog.search_entry)

    def test_search_enter_opens_file_and_empty_result_does_not_close(self):
        dialog = self.chooser()
        dialog.filter_combo.set("JSON (*.json)")
        dialog.filter_changed()
        dialog.filename_query.set("not-here")
        self.root.update()
        dialog.search_entry.event_generate("<Return>")
        self.root.update()
        self.assertIsNone(dialog.result)
        self.assertTrue(dialog.winfo_exists())

        dialog.filename_query.set("DATA")
        self.root.update()
        dialog.search_entry.event_generate("<Return>")
        self.root.update()
        self.assertEqual(
            dialog.result, str((self.folder / "data.json").resolve()))

    def test_name_search_respects_hidden_and_new_folder(self):
        dialog = self.chooser()
        dialog.filter_combo.set("JSON (*.json)")
        dialog.filter_changed()
        dialog.filename_query.set("secret")
        self.assertEqual(self.visible(dialog), set())
        dialog.show_hidden.set(True)
        dialog.filter_changed()
        self.assertEqual(self.visible(dialog), {".secret.json"})
        # Changing the folder leaves both filters intact.
        with patch("zefm.editor.gui.file_chooser.choose_folder",
                   return_value=str(self.folder / "subfolder")):
            dialog.change_folder()
        self.assertEqual(dialog.filename_query.get(), "secret")
        self.assertEqual(self.visible(dialog), set())
        dialog.go_up()
        self.assertEqual(self.visible(dialog), {".secret.json"})

    def test_json_filter_hides_hidden_entries_until_opted_in(self):
        dialog = self.chooser()
        self.assertFalse(dialog.show_hidden.get())
        self.assertNotIn(".git", self.visible(dialog))
        self.assertNotIn(".config", self.visible(dialog))
        self.assertNotIn(".secret.json", self.visible(dialog))
        dialog.filter_combo.set("JSON (*.json)")
        dialog.filter_changed()
        self.assertEqual(self.visible(dialog), {"data.json"})

        dialog.show_hidden.set(True)
        dialog.filter_changed()
        self.assertEqual(
            self.visible(dialog),
            {"data.json", ".secret.json"})
        # Hidden folders remain excluded even when explicitly visible.
        self.assertNotIn(".git", self.visible(dialog))
        self.assertNotIn(".config", self.visible(dialog))
        self.assertNotIn("subfolder", self.visible(dialog))
        self.assertNotIn(".bashrc", self.visible(dialog))

        dialog.show_hidden.set(False)
        dialog.filter_changed()
        self.assertEqual(self.visible(dialog), {"data.json"})

    def test_typed_directory_path_remains_available_when_filtered(self):
        dialog = self.chooser()
        dialog.filter_combo.set("JSON (*.json)")
        dialog.filter_changed()
        dialog.name.set("subfolder")
        dialog.accept()
        self.assertEqual(dialog.folder, (self.folder / "subfolder").resolve())
        self.assertEqual(self.visible(dialog), set())
        self.assertIsNone(dialog.result)
        dialog.go_up()
        self.assertEqual(self.visible(dialog), {"data.json"})

    def test_save_as_is_never_filtered(self):
        FileChooser.last_open_filter = "JSON (*.json)"
        dialog = self.chooser(save=True)
        self.assertFalse(hasattr(dialog, "file_filter"))
        self.assertFalse(hasattr(dialog, "filename_query"))
        self.assertEqual(self.visible(dialog),
                         {"draft.tex", "program.py", "data.json", "notes.md",
                          "subfolder", ".git", ".config", ".secret.json",
                          ".bashrc"})
        self.assertEqual(FileChooser.last_open_filter, "JSON (*.json)")


if __name__ == "__main__":
    unittest.main()
