"""Tests for AI image naming in router.rename_pass: when OCR finds no
text in a generic-named image, DeepSeek names it from the macOS Vision
scene labels. DeepSeek and the extractor are stubbed — no network, no
Vision."""

import logging
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SRC))

from file_organizer.router import Router  # noqa: E402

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
            {"enabled": True, "name_images": True},
            {"8150.jpg": {
                "text": "",
                "meta": {"classifications": "crowd 0.82; flag 0.31"},
            }},
            ds,
        )
        stats = r.rename_pass(apply=True)
        self.assertEqual(stats["renamed"], 1)
        self.assertEqual(ds.calls, [("crowd 0.82; flag 0.31", "")])
        self.assertTrue(
            (self.tmp / "Pictures" / "crowd-with-flags-in-the-square.jpg")
            .exists()
        )

    def test_ocr_text_wins_over_ai(self):
        ds = StubDeepSeek("should not be used")
        r = _make(
            self.tmp,
            {"enabled": True, "name_images": True},
            {"8150.jpg": {
                "text": "Post Rod McGlaughlin about Palestine",
                "meta": {},
            }},
            ds,
        )
        stats = r.rename_pass(apply=True)
        self.assertEqual(stats["renamed"], 1)
        self.assertEqual(ds.calls, [])
        self.assertTrue(
            (self.tmp / "Pictures"
             / "post-rod-mcglaughlin-about-palestine.jpg").exists()
        )

    def test_ai_naming_disabled_by_default(self):
        ds = StubDeepSeek("crowd with flags")
        r = _make(
            self.tmp,
            {"enabled": True, "name_images": False},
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
            {"enabled": True, "name_images": True},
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
            {"enabled": True, "name_images": True,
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
            {"enabled": True, "name_images": True},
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
            {"enabled": True, "name_images": True},
            {"8150.jpg": {
                "text": "",
                "meta": {"classifications": "crowd 0.82"},
            }},
            BrokenDeepSeek(),
        )
        stats = r.rename_pass(apply=True)
        self.assertEqual(stats["renamed"], 0)
        self.assertTrue(self.img.exists())


if __name__ == "__main__":
    unittest.main()
