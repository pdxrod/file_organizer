"""Tests for junk_names and the phone-side junk filters.

The December-2026 flood families (torch docs, hash names, sync-conflict
stamps, phone-app internals) must be recognised by every filter that
moves files between devices and cloud drives.
"""

import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from file_organizer.junk_names import JUNK_DIR_NAMES, is_junk_name  # noqa: E402

JUNK = [
    "torch.nn.utils.rnn.unpad_sequence.rst_1.txt",
    "torch.Tensor.clamp.rst.txt",
    "torch.Tensor.addmv.rst_4.txt",
    "torch.cuda.html",
    "signal.rst.html",
    "signal.rst_2.html",
    "FXE0007_something.html",
    "FXE12_other.txt",
    "0a30923bc29ccf6f_0",
    "001207c29d34d15e_0",
    "5039 (# Edit conflict 2026-11-19 GHJqjSl #).jpg",
    "events123.jsonl",
    "x.ldb",
    "LOG.old",
    "LOG_2.old",
    "x.database_uuid",
    "_1.database_uuid",
    ".nomedia",
    "_2.nomedia",
    ".pull_list",
    "_1.pull_list",
    "CURRENT",
    "CURRENT_1",
    "Cookies",
    "LOCK",
    "LOCK_2",
]

NOT_JUNK = [
    "Surfing USA.mp3",
    "photo.jpg",
    "invoice.pdf",
    "cuda.html",
    "signal.html",
    "index.html",
    "notes.txt",
    "13213.jpg",
    "ticket.html",
    "NotaryAppointment.html",
    "main.py",
    "events.txt",
]


class TestJunkNames(unittest.TestCase):
    def test_junk_names_are_recognised(self):
        for name in JUNK:
            self.assertTrue(is_junk_name(name), f"should be junk: {name!r}")

    def test_regular_names_pass(self):
        for name in NOT_JUNK:
            self.assertFalse(is_junk_name(name), f"should NOT be junk: {name!r}")

    def test_junk_dir_names(self):
        for d in ("_sources", "_modules", "_static", "_images", "generated"):
            self.assertIn(d, JUNK_DIR_NAMES)
        self.assertNotIn("Documents", JUNK_DIR_NAMES)
        self.assertNotIn("Pictures", JUNK_DIR_NAMES)


class TestScanSourcesFilter(unittest.TestCase):
    def test_scan_sources_skips_junk(self):
        from file_organizer.phone_sync import scan_sources

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sub").mkdir()
            (root / "good.jpg").write_bytes(b"x")
            (root / "sub" / "torch.cuda.html").write_bytes(b"j")
            (root / "sub" / "0a30923bc29ccf6f_0").write_bytes(b"j")
            (root / "sub" / "real-photo.jpg").write_bytes(b"y")
            (root / "_sources").mkdir()
            (root / "_sources" / "page.rst.txt").write_bytes(b"j")

            found = sorted(
                p.name for p, _mtime in scan_sources(
                    source_dirs=[str(root)],
                    include_extensions=[],
                    exclude_extensions=[],
                    exclude_patterns=[],
                    exclude_folder_patterns=[],
                    exclude_folder_names=[],
                    max_file_size_mb=100,
                    min_age_seconds=0,
                )
            )
            self.assertEqual(found, ["good.jpg", "real-photo.jpg"])


class TestPhonePullFilter(unittest.TestCase):
    def test_place_filters_junk(self):
        from file_organizer.phone_pull import Puller

        puller = Puller({}, quiet=True)

        class FakeMember:
            name = "torch.nn.utils.rnn.unpad_sequence.rst_1.txt"
            mtime = 123

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)
            (src / FakeMember.name).write_bytes(b"junk")
            with tarfile.open(str(src / "in.tar"), "w") as t:
                t.add(str(src / FakeMember.name), arcname=FakeMember.name)
            with tarfile.open(str(src / "in.tar")) as t:
                outcome = puller._place(
                    "serial1", FakeMember(), t, src, FakeMember.name
                )
            self.assertEqual(outcome, "filtered")


if __name__ == "__main__":
    unittest.main()
