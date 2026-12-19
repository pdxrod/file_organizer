"""Tests for update.py's phone output: plain English, narrow lines.

The phone version of 'organize update' must be readable by a non-technical
user on a ~40-column terminal: no internal jargon (junk, quarantine,
filters, staging, sweep, lockdown, Edit conflict) and no line wider than
PHONE_WIDTH characters.
"""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from file_organizer.update import PHONE_WIDTH, run_update  # noqa: E402

JARGON = (
    "junk", "quarantine", "filter", "staging", "sweep", "lockdown",
    "Edit conflict", "git", "flood junk", "MOVES",
)


def _run(apply, staging_files):
    """Run the phone update against fake staging folders. Returns
    (lines, staging_dir, quarantine_dir, tmp_root); the caller owns
    cleanup of tmp_root."""
    lines = []
    tmp_root = Path(tempfile.mkdtemp(prefix="phone-update-test-"))

    def log(msg):
        lines.append(str(msg))

    staging = tmp_root / "phone-staging"
    staging.mkdir()
    for name in staging_files:
        (staging / name).write_bytes(b"x")
    quar = tmp_root / "phone-quarantine"
    with mock.patch(
        "file_organizer.update._phone_roots", return_value=[staging]
    ), mock.patch(
        "file_organizer.update._phone_quarantine", return_value=quar
    ):
        run_update(tmp_root, apply=apply, log=log, platform="phone")
    return lines, staging, quar, tmp_root


class TestPhoneUpdateOutput(unittest.TestCase):
    def _run_case(self, apply, names):
        lines, staging, quar, tmp_root = _run(apply, names)
        self.addCleanup(shutil.rmtree, tmp_root, ignore_errors=True)
        return lines, staging, quar

    def test_lines_fit_the_phone_screen(self):
        for apply in (False, True):
            lines, _, _ = self._run_case(apply, ["torch.cuda.html"])
            for line in lines:
                self.assertLessEqual(
                    len(line), PHONE_WIDTH, f"too wide: {line!r}"
                )

    def test_no_internal_jargon(self):
        for apply in (False, True):
            lines, _, _ = self._run_case(apply, ["torch.cuda.html"])
            for line in lines:
                low = line.lower()
                for word in JARGON:
                    self.assertNotIn(
                        word.lower(), low, f"jargon in {line!r}"
                    )

    def test_says_what_it_did_in_plain_words(self):
        lines, _, _ = self._run_case(True, ["torch.cuda.html"])
        text = "\n".join(lines)
        self.assertIn("Done!", text)
        self.assertIn("real files", text)
        self.assertIn("Proton Drive", text)
        self.assertIn("Moved 1 clutter files", text)

    def test_dry_run_tells_how_to_apply(self):
        lines, staging, quar = self._run_case(False, ["torch.cuda.html"])
        text = "\n".join(lines)
        self.assertIn("Nothing was changed", text)
        self.assertIn("update-real", text)
        # Dry run must not move anything.
        self.assertTrue((staging / "torch.cuda.html").exists())
        self.assertFalse(quar.exists())

    def test_apply_moves_clutter_to_the_holding_folder(self):
        lines, staging, quar = self._run_case(True, ["torch.cuda.html"])
        self.assertIn("Moved 1 clutter files", "\n".join(lines))
        self.assertFalse((staging / "torch.cuda.html").exists())
        self.assertTrue(quar.exists())

    def test_nothing_to_do_is_plain(self):
        lines, _, _ = self._run_case(False, [])
        text = "\n".join(lines)
        self.assertIn("nothing to do", text)


if __name__ == "__main__":
    unittest.main()
