import unittest

from zefm.editor.latex_insert import latex_environment, latex_definition


class LatexInsertTests(unittest.TestCase):
    def test_empty_environment(self):
        value, caret = latex_environment("align*")
        self.assertEqual(value, "\\begin{align*}\n\n\\end{align*}")
        self.assertEqual(caret, len("\\begin{align*}\n"))

    def test_wrap_preserves_source(self):
        source = "x &= y \\\\\n  &= z"
        value, caret = latex_environment("align", source)
        self.assertEqual(value, "\\begin{align}\n" + source + "\n\\end{align}")
        self.assertEqual(value[caret:caret+len(source)], source)

    def test_list_and_arguments(self):
        value, caret = latex_environment("itemize")
        self.assertEqual(value[:caret], "\\begin{itemize}\n\\item ")
        self.assertEqual(latex_environment("tabular", "x & y", "{cc}")[0],
                         "\\begin{tabular}{cc}\nx & y\n\\end{tabular}")

    def test_macro_definition(self):
        value, caret = latex_definition("newcommand", "\\RR", 1, "\\mathbb{#1}")
        self.assertEqual(value, "\\newcommand{\\RR}[1]{\\mathbb{#1}}")
        self.assertEqual(value[:caret], "\\newcommand{\\RR}[1]{")
        self.assertEqual(latex_definition("renewcommand", "foo")[0],
                         "\\renewcommand{\\foo}{}")

    def test_environment_and_theorem_declarations(self):
        self.assertEqual(latex_definition("newenvironment", "exercise", 1)[0],
                         "\\newenvironment{exercise}[1]{}{}")
        self.assertEqual(latex_definition("newtheorem", "lemma", title="Lemma")[0],
                         "\\newtheorem{lemma}{Lemma}")

    def test_invalid_names_and_counts(self):
        for name in ("", "x}", "foo bar", "\\foo"):
            with self.assertRaises(ValueError):
                latex_environment(name)
        with self.assertRaises(ValueError):
            latex_definition("newcommand", "foo", 10)
        with self.assertRaises(ValueError):
            latex_definition("newcommand", "foo bar")


if __name__ == "__main__":
    unittest.main()
