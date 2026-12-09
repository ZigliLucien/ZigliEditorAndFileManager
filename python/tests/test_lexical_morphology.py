import unittest

from zefm.storage.lexical_morphology import suggest_yiddish, suggest_french


class MorphologyTests(unittest.TestCase):
    def test_yiddish_recorded_forms_and_internal_insertions(self):
        entries = [
            {"word": "שטײ", "roman": "shtey", "grammar": "/Vshteyn/Bgeshtanen", "data": "stand"},
            {"word": "אויפֿשטיין", "data": "stand up"},
            {"word": "שרײַב", "roman": "shrayb", "grammar": "/V/Bgeshribn", "data": "write"},
            {"word": "גײ", "roman": "gey", "grammar": "/Vgeyn/Bgegangen", "data": "go"},
            {"word": "מאַך", "roman": "makh", "grammar": "/V/T", "data": "make"},
            {"word": "בוך", "grammar": "/Xbikher", "data": "book"},
            {"word": "טאָג", "grammar": "/Xteg", "data": "day"},
        ]
        def results(query):
            return [(row["word"], reason) for row, reason in suggest_yiddish(entries, query)]
        self.assertEqual(results("אויפֿגעשטאַנען")[0][0], "אויפֿשטיין")
        self.assertIn("שטײ", [word for word, _ in results("געשטאַנען")])
        for term, base in (("אויסגעשריבן", "שרײַב"),
                           ("אַרײַנצוגיין", "גײ"),
                           ("אויפֿגעמאַכט", "מאַך")):
            self.assertIn((base, "Underlying verb only; compound meaning may differ"), results(term))
        self.assertIn("מאַך", [word for word, _ in results("מאַכסט")])
        self.assertEqual(results("xyz"), [])
        self.assertEqual(results("בוך"), [])
        self.assertIn("בוך", [word for word, _ in results("ביכער")])
        self.assertIn("טאָג", [word for word, _ in results("טעג")])
        self.assertEqual(results("אויפֿגעשטאַנען"), results("אויפגעשטאנען"))

    def test_french_inflection_and_spelling(self):
        entries = [{"word": word, "data": "definition"} for word in
                   ("parler", "manger", "finir", "commencer", "cheval")]
        for term, lemma in (("parlions", "parler"), ("mangeaient", "manger"),
                            ("finissions", "finir"), ("commençons", "commencer"),
                            ("chevaux", "cheval")):
            with self.subTest(term=term):
                self.assertIn(lemma, [row["word"] for row, _ in suggest_french(entries, term)])
        self.assertEqual(suggest_french(entries, "xyz"), [])


if __name__ == "__main__":
    unittest.main()
