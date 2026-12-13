"""Phone copy path: the same content is never staged twice under new numbers.

copy_file must reuse an existing '_N' family copy when the incoming
file's content is already staged (size + SHA-256 both match), instead of
minting yet another latest_N.txt. Regression for the latest_1..latest_67
pile-ups that grew from re-staged copies of a handful of real versions.
"""

import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from file_organizer import phone_sync  # noqa: E402

logging.getLogger("phone_sync").addHandler(logging.NullHandler())


class CopyReuseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name).resolve()
        self.source_dir = self.dir / "source"
        self.target_dir = self.dir / "target"
        self.source_dir.mkdir()
        cfg = self.dir / "phone_sync_config.yaml"
        cfg.write_text(
            "target_directory: {t}\n"
            "source_directories:\n"
            "  - {s}\n"
            "sync_cloud_drives: false\n"
            "hold_app_generated_names: false\n"
            "normalise_leading_dates: false\n"
            "db_path: {db}\n".format(
                t=self.target_dir, s=self.source_dir,
                db=self.dir / "sync.db"),
            encoding="utf-8",
        )
        self.sync = phone_sync.PhoneSync(str(cfg))

    def _write_source(self, content):
        p = self.source_dir / "latest.txt"
        p.write_text(content, encoding="utf-8")
        return p

    def test_same_content_reuses_existing_numbered_copy(self):
        src = self._write_source("version A")
        out1 = self.sync.copy_file(src)
        self.assertEqual(out1.name, "latest.txt")
        src = self._write_source("version B")
        out2 = self.sync.copy_file(src)
        self.assertEqual(out2.name, "latest_1.txt")
        src = self._write_source("version C")
        out3 = self.sync.copy_file(src)
        self.assertEqual(out3.name, "latest_2.txt")
        # "B" comes back: it must be REUSED, not copied under a new number.
        src = self._write_source("version B")
        out4 = self.sync.copy_file(src)
        self.assertEqual(out4.name, "latest_1.txt")
        self.assertEqual(
            sorted(p.name for p in self.target_dir.iterdir()),
            ["latest.txt", "latest_1.txt", "latest_2.txt"],
        )
        # And the reused copy really holds version B.
        self.assertEqual(out4.read_text(encoding="utf-8"), "version B")


if __name__ == "__main__":
    unittest.main()
