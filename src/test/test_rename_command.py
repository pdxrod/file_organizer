"""Tests for 'organize rename' — interactive renaming of held
(app-generated) files on the phone."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from file_organizer import phone_sync  # noqa: E402
from file_organizer.phone_sync import (  # noqa: E402
    PhoneSync,
    apply_rename,
    collect_held_files,
    rename_held_interactive,
)


class ApplyRenameTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def _file(self, name: str) -> Path:
        p = self.dir / name
        p.write_text("x")
        return p

    def test_renames_and_keeps_extension(self):
        p = self._file("shot.jpeg")
        new = apply_rename(p, "bank-statement")
        self.assertEqual(new.name, "bank-statement.jpeg")
        self.assertTrue(new.exists())
        self.assertFalse(p.exists())

    def test_screenshot_example_keeps_jpg(self):
        # The owner's rule: Screenshot_20261125_X.jpg + '20261125_foobar'
        # -> 20261125_foobar.jpg.
        p = self._file("Screenshot_20261125_X.jpg")
        new = apply_rename(p, "20261125_foobar")
        self.assertEqual(new.name, "20261125_foobar.jpg")

    def test_trailing_dot_does_not_double_the_extension(self):
        # A stray dot left after clearing the prefill gives notes.jpeg,
        # not notes..jpeg.
        p = self._file("shot.jpeg")
        new = apply_rename(p, "notes.")
        self.assertEqual(new.name, "notes.jpeg")

    def test_wrong_extension_gets_the_files_own_appended(self):
        # The owner's rule: a different typed extension is kept as part
        # of the name and the file's real extension goes on the end —
        # shot.jpeg + 'scan.pdf' -> scan.pdf.jpeg.
        p = self._file("shot.jpeg")
        new = apply_rename(p, "scan.pdf")
        self.assertEqual(new.name, "scan.pdf.jpeg")
        self.assertTrue(new.exists())
        self.assertFalse(p.exists())

    def test_wrong_extension_screenshot_example(self):
        # Screenshot_20261114_666_X.jpg + '20261114_jensen_h.png'
        # -> 20261114_jensen_h.png.jpg.
        p = self._file("Screenshot_20261114_666_X.jpg")
        new = apply_rename(p, "20261114_jensen_h.png")
        self.assertEqual(new.name, "20261114_jensen_h.png.jpg")

    def test_matching_extension_kept_as_typed(self):
        # Screenshot_20261114_666_X.jpg + '20261114_jensen_h.jpg' stays
        # exactly as typed — no double extension.
        p = self._file("Screenshot_20261114_666_X.jpg")
        new = apply_rename(p, "20261114_jensen_h.jpg")
        self.assertEqual(new.name, "20261114_jensen_h.jpg")

    def test_matching_extension_case_insensitive(self):
        p = self._file("Screenshot_20261114_666_X.jpg")
        new = apply_rename(p, "20261114_jensen_h.JPG")
        self.assertEqual(new.name, "20261114_jensen_h.JPG")

    def test_empty_name_raises(self):
        p = self._file("shot.jpeg")
        with self.assertRaises(ValueError):
            apply_rename(p, "   ")
        self.assertTrue(p.exists())

    def test_path_separators_and_dots_refused(self):
        p = self._file("shot.jpeg")
        for bad in ("a/b", "..", ".", "a\\b"):
            with self.assertRaises(ValueError):
                apply_rename(p, bad)
        self.assertTrue(p.exists())

    def test_existing_target_refused(self):
        p = self._file("shot.jpeg")
        self._file("taken.jpeg")
        with self.assertRaises(ValueError):
            apply_rename(p, "taken")
        self.assertTrue(p.exists())


class CollectHeldFilesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.src = self.dir / "pictures"
        self.src.mkdir()

    def _sync(self, extra: str = "") -> PhoneSync:
        config = self.dir / "phone_sync_config.yaml"
        config.write_text(
            f"db_path: \"{self.dir}/db.sqlite\"\n"
            f"target_directory: \"{self.dir}/staging\"\n"
            "min_age_minutes: 10\n"
            "source_directories:\n"
            f"  - \"{self.src}\"\n"
            + extra
        )
        return phone_sync.PhoneSync(str(config))

    def test_collects_only_app_generated_names(self):
        (self.src / "Screenshot_2026-01-01.png").write_text("x")
        (self.src / "holiday-photo.png").write_text("x")
        sync = self._sync()
        names = [p.name for p in collect_held_files(sync)]
        self.assertIn("Screenshot_2026-01-01.png", names)
        self.assertNotIn("holiday-photo.png", names)

    def test_fresh_files_included_min_age_ignored(self):
        # A brand-new screenshot is still offered for renaming.
        (self.src / "20261010_120000.jpg").write_text("x")
        sync = self._sync()
        self.assertEqual(len(collect_held_files(sync)), 1)

    def test_hold_disabled_returns_nothing(self):
        (self.src / "Screenshot_2026-01-01.png").write_text("x")
        sync = self._sync("hold_app_generated_names: false\n")
        self.assertEqual(collect_held_files(sync), [])


class RenameInteractiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.src = self.dir / "pictures"
        self.src.mkdir()

    def _sync(self, extra: str = "") -> PhoneSync:
        config = self.dir / "phone_sync_config.yaml"
        config.write_text(
            f"db_path: \"{self.dir}/db.sqlite\"\n"
            f"target_directory: \"{self.dir}/staging\"\n"
            "min_age_minutes: 10\n"
            "source_directories:\n"
            f"  - \"{self.src}\"\n"
            + extra
        )
        return phone_sync.PhoneSync(str(config))

    def test_renames_keeps_and_reprompts_on_bad_name(self):
        # Names without any YYYYMMDD / YYYY-MM-DD date, so no prefill.
        (self.src / "BBl-Screenshot-1700019577590.jpeg").write_text("x")
        (self.src / "Snapchat-12345.png").write_text("x")
        (self.src / "dsc_0001.jpg").write_text("x")
        sync = self._sync()

        prompts = []
        answers = iter(["wedding-photo", "", "a/b", "receipt"])
        stats = rename_held_interactive(
            sync,
            input_fn=lambda prompt: (
                prompts.append(prompt) or next(answers)
            ),
            print_fn=lambda msg: None,
        )
        self.assertEqual(stats, {"renamed": 2, "kept": 1, "deleted": 0})
        # File 1 renamed, extension kept.
        self.assertTrue((self.src / "wedding-photo.jpeg").exists())
        self.assertFalse(
            (self.src / "BBl-Screenshot-1700019577590.jpeg").exists()
        )
        # File 2 kept on empty input.
        self.assertTrue((self.src / "Snapchat-12345.png").exists())
        # File 3: bad name re-prompts, then renames.
        self.assertTrue((self.src / "receipt.jpg").exists())
        self.assertFalse((self.src / "dsc_0001.jpg").exists())
        # The prompt is exactly the format the user asked for.
        self.assertEqual(
            prompts[0],
            "name: BBl-Screenshot-1700019577590.jpeg "
            "new name (d for delete, x for stop): ",
        )
        self.assertEqual(len(prompts), 4)

    def test_d_deletes_the_file(self):
        (self.src / "Snapchat-12345.png").write_text("x")
        sync = self._sync()
        messages = []
        stats = rename_held_interactive(
            sync,
            input_fn=lambda prompt: "d",
            print_fn=messages.append,
        )
        self.assertEqual(stats, {"renamed": 0, "kept": 0, "deleted": 1})
        self.assertFalse((self.src / "Snapchat-12345.png").exists())
        self.assertTrue(any("deleted Snapchat-12345.png" in m for m in messages))

    def test_uppercase_D_deletes_the_file(self):
        (self.src / "Snapchat-12345.png").write_text("x")
        sync = self._sync()
        stats = rename_held_interactive(
            sync,
            input_fn=lambda prompt: "D",
            print_fn=lambda msg: None,
        )
        self.assertEqual(stats, {"renamed": 0, "kept": 0, "deleted": 1})
        self.assertFalse((self.src / "Snapchat-12345.png").exists())

    def test_x_stops_renaming(self):
        # 'x' ends the whole walk: no more prompts, files left untouched.
        (self.src / "Snapchat-12345.png").write_text("x")
        (self.src / "BBl-Screenshot-1700019577590.jpeg").write_text("x")
        sync = self._sync()
        prompts = []
        messages = []
        stats = rename_held_interactive(
            sync,
            input_fn=lambda prompt: (
                prompts.append(prompt) or "x"
            ),
            print_fn=messages.append,
        )
        self.assertEqual(stats, {"renamed": 0, "kept": 0, "deleted": 0})
        self.assertTrue((self.src / "Snapchat-12345.png").exists())
        self.assertTrue(
            (self.src / "BBl-Screenshot-1700019577590.jpeg").exists()
        )
        # Only the first file was prompted — the walk stopped right away.
        self.assertEqual(len(prompts), 1)
        self.assertTrue(any("Stopped" in m for m in messages))

    def test_uppercase_X_stops_renaming(self):
        (self.src / "Snapchat-12345.png").write_text("x")
        sync = self._sync()
        messages = []
        stats = rename_held_interactive(
            sync,
            input_fn=lambda prompt: "X",
            print_fn=messages.append,
        )
        self.assertEqual(stats, {"renamed": 0, "kept": 0, "deleted": 0})
        self.assertTrue((self.src / "Snapchat-12345.png").exists())
        self.assertTrue(any("Stopped" in m for m in messages))

    def test_x_with_date_prefill_stops_not_renames(self):
        # Typing 'x' at the prefilled prompt must stop, not rename the
        # file to '20260905-x.txt'.
        (self.src / "Screenshot-2026-09-05-999.txt").write_text("x")
        sync = self._sync()
        messages = []
        stats = rename_held_interactive(
            sync,
            input_fn=lambda prompt: "x",
            print_fn=messages.append,
        )
        self.assertEqual(stats, {"renamed": 0, "kept": 0, "deleted": 0})
        self.assertTrue(
            (self.src / "Screenshot-2026-09-05-999.txt").exists()
        )
        self.assertFalse((self.src / "20260905-x.txt").exists())
        self.assertTrue(any("Stopped" in m for m in messages))

    def test_x_after_readline_prefill_stops(self):
        # With readline the prefill is real text on the line, so 'x'
        # typed at the end arrives as '20260905-x' — still a stop.
        # (The printed-prefill fallback would have pre-returned 'x', so
        # simulate the readline path by stubbing the helper's answer.)
        (self.src / "Screenshot-2026-09-05-999.txt").write_text("x")
        sync = self._sync()
        with mock.patch.object(
            phone_sync, "_input_with_prefill", return_value="20260905-x"
        ):
            stats = rename_held_interactive(
                sync,
                input_fn=lambda prompt: "",
                print_fn=lambda msg: None,
            )
        self.assertEqual(stats, {"renamed": 0, "kept": 0, "deleted": 0})
        self.assertTrue(
            (self.src / "Screenshot-2026-09-05-999.txt").exists()
        )

    def test_date_prefill_prompt_and_rename(self):
        # A YYYY-MM-DD date in the name prefills the normalised date.
        (self.src / "Screenshot-2026-09-05-999.txt").write_text("x")
        sync = self._sync()
        prompts = []
        stats = rename_held_interactive(
            sync,
            input_fn=lambda prompt: (
                prompts.append(prompt) or "party"
            ),
            print_fn=lambda msg: None,
        )
        self.assertEqual(
            prompts[0],
            "name: Screenshot-2026-09-05-999.txt "
            "new name (d for delete, x for stop): 20260905-",
        )
        self.assertEqual(stats, {"renamed": 1, "kept": 0, "deleted": 0})
        self.assertTrue((self.src / "20260905-party.txt").exists())
        self.assertFalse(
            (self.src / "Screenshot-2026-09-05-999.txt").exists()
        )

    def test_eight_digit_date_prefill(self):
        (self.src / "Screenshot-20260905-999.jpg").write_text("x")
        sync = self._sync()
        prompts = []
        stats = rename_held_interactive(
            sync,
            input_fn=lambda prompt: (
                prompts.append(prompt) or "party"
            ),
            print_fn=lambda msg: None,
        )
        self.assertTrue(prompts[0].endswith("new name (d for delete, x for stop): 20260905-"))
        self.assertTrue((self.src / "20260905-party.jpg").exists())

    def test_date_prefill_enter_alone_keeps(self):
        (self.src / "Screenshot-2026-09-05-999.txt").write_text("x")
        sync = self._sync()
        stats = rename_held_interactive(
            sync,
            input_fn=lambda prompt: "",
            print_fn=lambda msg: None,
        )
        self.assertEqual(stats, {"renamed": 0, "kept": 1, "deleted": 0})
        self.assertTrue(
            (self.src / "Screenshot-2026-09-05-999.txt").exists()
        )

    def test_date_prefill_d_deletes(self):
        (self.src / "Screenshot-2026-09-05-999.txt").write_text("x")
        sync = self._sync()
        stats = rename_held_interactive(
            sync,
            input_fn=lambda prompt: "d",
            print_fn=lambda msg: None,
        )
        self.assertEqual(stats, {"renamed": 0, "kept": 0, "deleted": 1})
        self.assertFalse(
            (self.src / "Screenshot-2026-09-05-999.txt").exists()
        )

    def test_nothing_to_rename(self):
        sync = self._sync()
        messages = []
        stats = rename_held_interactive(
            sync,
            input_fn=lambda prompt: "",
            print_fn=messages.append,
        )
        self.assertEqual(stats, {"renamed": 0, "kept": 0, "deleted": 0})
        self.assertIn("Nothing to rename", messages[0])

    def test_warns_when_new_name_still_looks_app_generated(self):
        (self.src / "Snapchat-123.png").write_text("x")
        sync = self._sync()
        messages = []
        stats = rename_held_interactive(
            sync,
            input_fn=lambda prompt: "Snapchat-456",
            print_fn=messages.append,
        )
        self.assertEqual(stats, {"renamed": 1, "kept": 0, "deleted": 0})
        self.assertTrue((self.src / "Snapchat-456.png").exists())
        self.assertTrue(any("still looks app-generated" in m for m in messages))

    def test_eof_stops_gracefully(self):
        (self.src / "Screenshot_2026-01-01.png").write_text("x")
        sync = self._sync()

        def _eof(prompt):
            raise EOFError()

        messages = []
        stats = rename_held_interactive(
            sync, input_fn=_eof, print_fn=messages.append,
        )
        self.assertEqual(stats, {"renamed": 0, "kept": 0, "deleted": 0})
        self.assertTrue(any("Stopped" in m for m in messages))
        self.assertTrue((self.src / "Screenshot_2026-01-01.png").exists())


class DatePrefixInTests(unittest.TestCase):
    """The prompt prefill: normalised YYYYMMDD- of a date in the name."""

    def test_dashed_date_anywhere(self):
        self.assertEqual(
            phone_sync.date_prefix_in("Screenshot-2026-09-05-999.txt"),
            "20260905-",
        )

    def test_eight_digit_date(self):
        self.assertEqual(
            phone_sync.date_prefix_in("Screenshot-20260905-999.jpg"),
            "20260905-",
        )

    def test_underscore_and_dot_separators(self):
        self.assertEqual(phone_sync.date_prefix_in("a_2026_09_05_b"), "20260905-")
        self.assertEqual(phone_sync.date_prefix_in("a.2026.09.05.b"), "20260905-")

    def test_invalid_month_or_day_rejected(self):
        self.assertEqual(phone_sync.date_prefix_in("x-2026-24-05-y"), "")
        self.assertEqual(phone_sync.date_prefix_in("x-2026-09-45-y"), "")
        self.assertEqual(
            phone_sync.date_prefix_in("IMG-20241319-WA0000.jpg"), ""
        )  # month 13 is not a date

    def test_no_date_returns_empty(self):
        self.assertEqual(phone_sync.date_prefix_in("holiday-photo.png"), "")
        self.assertEqual(
            phone_sync.date_prefix_in("BBl-Screenshot-1788321667280.jpeg"), ""
        )  # phone timestamp, not a 19xx/20xx date

    def test_date_glued_to_digits_ignored(self):
        self.assertEqual(phone_sync.date_prefix_in("12026090599.jpg"), "")


if __name__ == "__main__":
    unittest.main()
