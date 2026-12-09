import unittest

from zefm.editor.reload_position import reload_positions


class ReloadPositionTests(unittest.TestCase):
    def test_unchanged(self):
        self.assertEqual(reload_positions("one\ntwo\nthree", "one\ntwo\nthree",
                                          ("3.2", "2.0")), ("3.2", "2.0"))

    def test_insert_above_editing_position(self):
        self.assertEqual(reload_positions("first\nsecond\nthird\nlast",
                                          "first\nnew\nsecond\nthird\nlast",
                                          ("3.2", "2.0")), ("4.2", "3.0"))

    def test_delete_above_editing_position(self):
        self.assertEqual(reload_positions("first\nremove\nsecond\nthird",
                                          "first\nsecond\nthird",
                                          ("4.3", "3.0")), ("3.3", "2.0"))

    def test_multiple_changed_regions(self):
        self.assertEqual(reload_positions("a\nb\nediting\nlast\nz",
                                          "a\nnew\nb\nediting\nlast\nnew end",
                                          ("3.4", "3.0")), ("4.4", "4.0"))

    def test_shorter_line_and_removed_tail(self):
        self.assertEqual(reload_positions("abcdef\nkeep\nremoved", "a\nkeep",
                                          ("1.5", "3.5")), ("1.1", "2.4"))

    def test_empty_file(self):
        self.assertEqual(reload_positions("abc\ndef", "", ("2.3", "1.0")),
                         ("1.0", "1.0"))

    def test_large_changed_region_unique_anchor(self):
        old = "old\n" * 2100 + "editing\nold end"
        new = "new\n" * 2200 + "editing\nnew end"
        self.assertEqual(reload_positions(old, new, ("2101.3",)),
                         ("2201.3",))


if __name__ == "__main__":
    unittest.main()
