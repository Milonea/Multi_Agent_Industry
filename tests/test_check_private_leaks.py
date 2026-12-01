import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("check_private_leaks", ROOT / "scripts" / "check_private_leaks.py")
leaks = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(leaks)


class TermMatchTests(unittest.TestCase):
    def test_ascii_term_matches_whole_word_only(self):
        self.assertFalse(leaks.term_matches("Hare", "files are shared between workers"))
        self.assertTrue(leaks.term_matches("Hare", "ask hare to update"))
        self.assertTrue(leaks.term_matches("sample-app", "project: sample-app."))
        self.assertFalse(leaks.term_matches("sample-app", "sample-apps"))

    def test_non_ascii_term_matches_substring(self):
        self.assertTrue(leaks.term_matches("데브", "데브에게 맡겨줘"))
        self.assertFalse(leaks.term_matches("데브", "개발자에게 맡겨줘"))


if __name__ == "__main__":
    unittest.main()
