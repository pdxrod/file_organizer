"""Tests for update.py's phone-output wrapping and helpers."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from file_organizer.update import PHONE_WIDTH, _wrap  # noqa: E402


class TestPhoneWrap(unittest.TestCase):
    def test_wrap_never_breaks_words(self):
        text = (
            "All done. The junk files are off this phone, and new ones are "
            "skipped automatically."
        )
        lines = list(_wrap(text))
        joined = " ".join(lines)
        self.assertEqual(
            joined.replace("  ", " "),
            text.replace("  ", " "),
        )

    def test_wrap_honours_width(self):
        text = "The quick brown fox jumps over the lazy dog repeatedly here."
        for line in _wrap(text):
            self.assertLessEqual(len(line), PHONE_WIDTH, line)

    def test_long_words_stay_whole(self):
        word = "x" * (PHONE_WIDTH + 10)
        lines = list(_wrap(f"see {word} done"))
        self.assertEqual(lines, ["see", word, "done"])

    def test_multiline_input(self):
        lines = list(_wrap("one two\nthree four five"))
        self.assertEqual(lines, ["one two", "three four five"])


if __name__ == "__main__":
    unittest.main()
