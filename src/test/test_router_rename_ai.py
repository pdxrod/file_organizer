"""Tests for AI file naming in router.rename_pass. DeepSeek names
generic-named files from their content: images from the macOS Vision
scene labels (when OCR finds no text), text files from their own text.
DeepSeek and the extractor are stubbed — no network, no Vision."""

import logging
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SRC))

from file_organizer.router import Router, _name_from_text  # noqa: E402

logging.getLogger("file_organizer.router").addHandler(logging.NullHandler())


class FakeConfig:
    def __init__(self, router_raw):
        self.raw_config = {"exclude_patterns": [], "router": router_raw}

    def _resolve_path(self, p):
        return p if isinstance(p, str) else str(p)


class StubExtractor:
    def __init__(self, results):
        self.results = results

    def extract(self, path):
        return self.results.get(
            Path(path).name, {"text": "", "meta": {}})


class StubDeepSeek:
    api_key = "test-key"

    def __init__(self, result=""):
        self.result = result
        self.calls = []

    def name_image(self, labels, ocr_text=""):
        self.calls.append((labels, ocr_text))
        return self.result


class BrokenDeepSeek(StubDeepSeek):
    def name_image(self, labels, ocr_text=""):
        raise RuntimeError("boom")


def _make(tmp, deepseek_cfg, results, ds):
    router_raw = {
        "state_file": str(tmp / "router_state.json"),
        "target_folders": {"pictures": str(tmp / "Pictures")},
        "misc_folders": [],
        "rename_folders": [str(tmp / "Pictures")],
        "year_folders": [],
        "keywords": {},
        "route_roots": [],
        "watch_folders": [],
        "watch_on_cycles": False,
        "deepseek": deepseek_cfg,
        "ocr": {"enabled": True, "budget_per_run": 100},
    }
    return Router(
        FakeConfig(router_raw), deepseek=ds, extractor=StubExtractor(results)
    )


LONG_TEXT = (
    "Lawyers sometimes discourage defendants from testifying, because "
    "they tend to overdo it, which is unconvincing. No it's not "
    "absolutely insane, really sick, and arguably dangerous to say Bari "
    "lied and Refaat died. Translation: As the genocide continues into "
    "its third year, attitudes are hardening. Protestors are less afraid "
    "to use the J-word. That fear is going away."
)


class AiNamingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rename_ai_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "Pictures").mkdir()
        self.img = self.tmp / "Pictures" / "8150.jpg"
        self.img.write_bytes(b"jpeg")

    def test_ai_names_image_when_ocr_has_no_text(self):
        ds = StubDeepSeek("crowd with flags in the square")
        r = _make(
            self.tmp,
            {"enabled": True, "ai_names": True},
            {"8150.jpg": {
                "text": "",
                "meta": {"classifications": "crowd 0.82; flag 0.31"},
            }},
            ds,
        )
        stats = r.rename_pass(apply=True)
        self.assertEqual(stats["renamed"], 1)
        self.assertEqual(ds.calls, [("crowd 0.82; flag 0.31", "")])
        expected = _name_from_text("crowd with flags in the square") + ".jpg"
        self.assertTrue((self.tmp / "Pictures" / expected).exists())

    def test_ocr_text_wins_over_ai(self):
        ds = StubDeepSeek("should not be used")
        r = _make(
            self.tmp,
            {"enabled": True, "ai_names": True},
            {"8150.jpg": {
                "text": "Post Rod McGlaughlin about Palestine",
                "meta": {},
            }},
            ds,
        )
        stats = r.rename_pass(apply=True)
        self.assertEqual(stats["renamed"], 1)
        self.assertEqual(ds.calls, [])
        expected = _name_from_text(
            "Post Rod McGlaughlin about Palestine") + ".jpg"
        self.assertTrue((self.tmp / "Pictures" / expected).exists())

    def test_ai_naming_disabled_by_default(self):
        ds = StubDeepSeek("crowd with flags")
        r = _make(
            self.tmp,
            {"enabled": True, "ai_names": False},
            {"8150.jpg": {
                "text": "",
                "meta": {"classifications": "crowd 0.82"},
            }},
            ds,
        )
        stats = r.rename_pass(apply=True)
        self.assertEqual(stats["renamed"], 0)
        self.assertEqual(ds.calls, [])
        self.assertTrue(self.img.exists())

    def test_ai_naming_skips_when_no_labels(self):
        ds = StubDeepSeek("crowd with flags")
        r = _make(
            self.tmp,
            {"enabled": True, "ai_names": True},
            {"8150.jpg": {"text": "", "meta": {}}},
            ds,
        )
        stats = r.rename_pass(apply=True)
        self.assertEqual(stats["renamed"], 0)
        self.assertEqual(ds.calls, [])
        self.assertTrue(self.img.exists())

    def test_ai_naming_respects_call_budget(self):
        ds = StubDeepSeek("crowd with flags")
        r = _make(
            self.tmp,
            {"enabled": True, "ai_names": True,
             "max_calls_per_run": 0},
            {"8150.jpg": {
                "text": "",
                "meta": {"classifications": "crowd 0.82"},
            }},
            ds,
        )
        stats = r.rename_pass(apply=True)
        self.assertEqual(stats["renamed"], 0)
        self.assertEqual(ds.calls, [])
        self.assertTrue(self.img.exists())

    def test_no_name_result_is_remembered_and_not_retried(self):
        ds = StubDeepSeek("")
        r = _make(
            self.tmp,
            {"enabled": True, "ai_names": True},
            {"8150.jpg": {
                "text": "",
                "meta": {"classifications": "crowd 0.82"},
            }},
            ds,
        )
        r.rename_pass(apply=True)
        self.assertEqual(len(ds.calls), 1)
        # Same size + mtime: the no-name verdict is remembered, so the
        # next pass does not pay for the same image again.
        r.rename_pass(apply=True)
        self.assertEqual(len(ds.calls), 1)
        self.assertTrue(self.img.exists())

    def test_ai_error_is_skipped_not_fatal(self):
        r = _make(
            self.tmp,
            {"enabled": True, "ai_names": True},
            {"8150.jpg": {
                "text": "",
                "meta": {"classifications": "crowd 0.82"},
            }},
            BrokenDeepSeek(),
        )
        stats = r.rename_pass(apply=True)
        self.assertEqual(stats["renamed"], 0)
        self.assertTrue(self.img.exists())


class TextAiNamingTests(unittest.TestCase):
    """latest_N-style text files are rename candidates; DeepSeek names
    them from their text when ai_names is on, the local slug otherwise."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rename_txt_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "Pictures").mkdir()
        self.txt = self.tmp / "Pictures" / "latest_16.txt"
        self.txt.write_text(LONG_TEXT)

    def _rename(self, ai_names, ds):
        r = _make(
            self.tmp,
            {"enabled": True, "ai_names": ai_names},
            {self.txt.name: {"text": LONG_TEXT, "meta": {}}},
            ds,
        )
        return r, r.rename_pass(apply=True)

    def test_latest_stem_is_a_rename_candidate_with_local_slug(self):
        ds = StubDeepSeek("genocide-lawyers-bari-j-word")
        r, stats = self._rename(False, ds)
        self.assertEqual(stats["renamed"], 1)
        self.assertEqual(ds.calls, [])
        expected = _name_from_text(LONG_TEXT) + ".txt"
        self.assertTrue((self.tmp / "Pictures" / expected).exists())
        self.assertFalse(self.txt.exists())

    def test_text_file_uses_deepseek_name_when_enabled(self):
        ds = StubDeepSeek("genocide-lawyers-bari-j-word")
        r, stats = self._rename(True, ds)
        self.assertEqual(stats["renamed"], 1)
        self.assertEqual(ds.calls, [("", LONG_TEXT)])
        expected = _name_from_text("genocide-lawyers-bari-j-word") + ".txt"
        self.assertTrue((self.tmp / "Pictures" / expected).exists())

    def test_short_text_skips_ai_and_uses_local_slug(self):
        short = "Meeting notes from Tuesday"
        self.txt.write_text(short)
        ds = StubDeepSeek("should not be used")
        r = _make(
            self.tmp,
            {"enabled": True, "ai_names": True},
            {self.txt.name: {"text": short, "meta": {}}},
            ds,
        )
        stats = r.rename_pass(apply=True)
        self.assertEqual(stats["renamed"], 1)
        self.assertEqual(ds.calls, [])
        expected = _name_from_text(short) + ".txt"
        self.assertTrue((self.tmp / "Pictures" / expected).exists())

    def test_broken_ai_falls_back_to_local_slug(self):
        r = _make(
            self.tmp,
            {"enabled": True, "ai_names": True},
            {self.txt.name: {"text": LONG_TEXT, "meta": {}}},
            BrokenDeepSeek(),
        )
        stats = r.rename_pass(apply=True)
        self.assertEqual(stats["renamed"], 1)
        expected = _name_from_text(LONG_TEXT) + ".txt"
        self.assertTrue((self.tmp / "Pictures" / expected).exists())

    def test_date_inside_text_prefixes_the_name(self):
        dated = ("The protest rally outside parliament grew huge on "
                 "Oct 6, 2025 and the crowd stayed all evening. "
                 "Reporters called it a turning point for the movement.")
        self.txt.write_text(dated)
        r = _make(
            self.tmp,
            {"enabled": True, "ai_names": False},
            {self.txt.name: {"text": dated, "meta": {}}},
            StubDeepSeek(),
        )
        stats = r.rename_pass(apply=True)
        self.assertEqual(stats["renamed"], 1)
        renamed = list((self.tmp / "Pictures").glob("*.txt"))
        self.assertEqual(len(renamed), 1)
        self.assertTrue(renamed[0].name.startswith("20251006-"))


if __name__ == "__main__":
    unittest.main()
