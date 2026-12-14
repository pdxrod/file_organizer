"""Tests for router.misc_folders: config-defined parking spots for loose
files, and the misc_pass sweep that moves matching loose files into
them. No network and no macOS Vision — nothing here touches the
extractor or DeepSeek."""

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
    """Minimal stand-in for Config: raw_config + _resolve_path passthrough."""

    def __init__(self, router_raw, extra=None):
        self.raw_config = {
            "exclude_patterns": [],
            "router": router_raw,
            **(extra or {}),
        }

    def _resolve_path(self, p):
        return p if isinstance(p, str) else str(p)


class StubExtractor:
    def extract(self, path):
        return {"text": "", "meta": {}}


class StubDeepSeek:
    api_key = "test-key"


def _make_router(tmp, misc_folders, targets=None, extra=None):
    router_raw = {
        "state_file": str(tmp / "router_state.json"),
        "target_folders": targets or {
            "development": str(tmp / "dev"),
            "misc": str(tmp / "misc"),
            "pictures": str(tmp / "Pictures"),
        },
        "misc_folders": misc_folders,
        "rename_folders": [],
        "year_folders": [],
        "keywords": {},
        "route_roots": [],
        "watch_folders": [],
        "watch_on_cycles": False,
    }
    return Router(
        FakeConfig(router_raw, extra=extra),
        deepseek=StubDeepSeek(),
        extractor=StubExtractor(),
    )


class MiscConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="misc_cfg_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_catch_all_entry_has_neither_kinds_nor_patterns(self):
        r = _make_router(
            self.tmp,
            [{"folder": str(self.tmp / "misc")},
             {"folder": str(self.tmp / "dev" / "misc"),
              "kinds": ["code"]}],
        )
        self.assertTrue(r.misc_folders[0]["catch_all"])
        self.assertFalse(r.misc_folders[1]["catch_all"])

    def test_unknown_kind_is_dropped_with_known_kind_kept(self):
        r = _make_router(
            self.tmp,
            [{"folder": str(self.tmp / "dev" / "misc"),
              "kinds": ["code", "bogus"]}],
        )
        self.assertEqual(r.misc_folders[0]["kinds"], ["code"])

    def test_tidy_excludes_do_not_apply_to_misc_folders(self):
        # tidy.exclude_folders protects trees from the tidy pass, but a
        # misc folder is an explicit opt-in destination (e.g. dev/misc
        # while dev itself is excluded).
        r = _make_router(
            self.tmp,
            [{"folder": str(self.tmp / "dev" / "misc"),
              "kinds": ["code"]}],
            extra={"tidy": {"exclude_folders": [str(self.tmp / "dev")]}},
        )
        self.assertEqual(len(r.misc_folders), 1)
        self.assertEqual(
            r.misc_folders[0]["folder"], (self.tmp / "dev" / "misc").resolve()
        )

    def test_non_dict_entries_are_ignored(self):
        r = _make_router(self.tmp, ["not-a-dict", 42, None])
        self.assertEqual(r.misc_folders, [])


class MiscDestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="misc_dest_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        dev_misc = str(self.tmp / "dev" / "misc")
        self.dev_misc = (self.tmp / "dev" / "misc").resolve()
        self.router = _make_router(
            self.tmp,
            [{"folder": str(self.tmp / "misc")},
             {"folder": dev_misc,
              "kinds": ["code", "data"],
              "patterns": ["*.rst.txt", "*.rst"]}],
        )

    def test_code_kind_matches_py_and_html(self):
        r = self.router
        self.assertEqual(
            r._misc_dest(self.tmp / "x" / "a.py"), self.dev_misc)
        self.assertEqual(
            r._misc_dest(self.tmp / "x" / "torch.html"), self.dev_misc)

    def test_data_kind_matches_extensionless_files(self):
        self.assertEqual(
            self.router._misc_dest(self.tmp / "x" / "1cd9cc51025d71e6_0"),
            self.dev_misc)

    def test_patterns_match_filenames(self):
        self.assertEqual(
            self.router._misc_dest(
                self.tmp / "x" / "torch.compiler_deepdive.rst.txt"),
            self.dev_misc)
        self.assertEqual(
            self.router._misc_dest(self.tmp / "x" / "notes.rst"),
            self.dev_misc)

    def test_unmatched_file_returns_none(self):
        # A jpg matches no configured kind — and the catch-all is never
        # a sweep destination.
        self.assertIsNone(self.router._misc_dest(self.tmp / "x" / "a.jpg"))
        self.assertIsNone(self.router._misc_dest(self.tmp / "x" / "a.woff"))

    def test_first_matching_folder_wins(self):
        r = _make_router(
            self.tmp,
            [{"folder": str(self.tmp / "misc")},
             {"folder": str(self.tmp / "one"), "kinds": ["code"]},
             {"folder": str(self.tmp / "two"), "kinds": ["code"]}],
        )
        self.assertEqual(r._misc_dest(self.tmp / "x" / "a.py"),
                         (self.tmp / "one").resolve())


class MiscPassTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="misc_pass_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "dev").mkdir()
        (self.tmp / "misc").mkdir()
        (self.tmp / "Pictures").mkdir()
        (self.tmp / "dev" / "a.py").write_text("print(1)")
        (self.tmp / "dev" / "torch.html").write_text("<html>")
        (self.tmp / "dev" / "notes.rst.txt").write_text("notes")
        (self.tmp / "misc" / "1cd9cc51025d71e6_0").write_bytes(b"\x00\x01")
        (self.tmp / "Pictures" / "8150.jpg").write_bytes(b"jpg")
        (self.tmp / "dev" / "proj").mkdir()
        (self.tmp / "dev" / "proj" / "x.py").write_text("print(2)")
        (self.tmp / "misc" / "downloading.crdownload").write_bytes(b"")
        self.router = _make_router(
            self.tmp,
            [{"folder": str(self.tmp / "misc")},
             {"folder": str(self.tmp / "dev" / "misc"),
              "kinds": ["code", "data"],
              "patterns": ["*.rst.txt", "*.rst"]}],
        )

    def test_plan_mode_moves_nothing_and_lists_moves(self):
        stats = self.router.misc_pass(apply=False)
        self.assertEqual(stats["moved"], 0)
        self.assertEqual(stats["eligible"], 4)
        self.assertEqual(len(stats["moves"]), 4)
        self.assertTrue((self.tmp / "dev" / "a.py").exists())
        self.assertTrue((self.tmp / "misc" / "1cd9cc51025d71e6_0").exists())

    def test_apply_moves_matching_loose_files_only(self):
        stats = self.router.misc_pass(apply=True)
        self.assertEqual(stats["moved"], 4)
        dev_misc = self.tmp / "dev" / "misc"
        self.assertTrue((dev_misc / "a.py").exists())
        self.assertTrue((dev_misc / "torch.html").exists())
        self.assertTrue((dev_misc / "notes.rst.txt").exists())
        self.assertTrue((dev_misc / "1cd9cc51025d71e6_0").exists())
        # Non-matching file stays put.
        self.assertTrue((self.tmp / "Pictures" / "8150.jpg").exists())
        # Subfolders are intentional organization — never swept.
        self.assertTrue((self.tmp / "dev" / "proj" / "x.py").exists())
        # In-progress downloads are skipped.
        self.assertTrue((self.tmp / "misc" / "downloading.crdownload").exists())

    def _seed_decision(self, name, size, category, dest):
        """A state entry for a file the router already moved to its
        category home (applied), keyed by its inbox origin."""
        self.router.state["entries"][
            str(self.tmp / "misc" / name)] = {
            "name": name,
            "origin": str(self.tmp / "misc" / name),
            "size": size,
            "mtime_ns": 0,
            "category": category,
            "confidence": 0.9,
            "source": "content",
            "reason": "test decision",
            "decided_at": 0.0,
            "status": "moved",
            "applied": True,
            "dest": str(dest),
            "year": None,
        }

    def test_router_home_decision_keeps_file_in_dev(self):
        # The router placed dev/torch.html there (development) — the
        # sweep must not yank it into dev/misc.
        p = self.tmp / "dev" / "torch.html"
        self._seed_decision("torch.html", p.stat().st_size,
                            "development", p)
        stats = self.router.misc_pass(apply=True)
        self.assertTrue(p.exists())
        self.assertFalse((self.tmp / "dev" / "misc" / "torch.html").exists())
        self.assertEqual(stats["kept_home"], 1)
        self.assertEqual(stats["moved"], 3)

    def test_decided_copy_already_at_home_is_not_parked(self):
        # notes.rst.txt in dev is a duplicate of a copy the router
        # placed at dev/ml — the sweep leaves it alone instead of
        # parking it in dev/misc.
        home = self.tmp / "dev" / "ml"
        home.mkdir()
        (home / "notes.rst.txt").write_text("notes")
        p = self.tmp / "dev" / "notes.rst.txt"
        self._seed_decision("notes.rst.txt", p.stat().st_size, "ml",
                            home / "notes.rst.txt")
        stats = self.router.misc_pass(apply=True)
        self.assertTrue(p.exists())
        self.assertFalse((self.tmp / "dev" / "misc" / "notes.rst.txt")
                         .exists())
        self.assertEqual(stats["kept_home"], 1)
        self.assertEqual(stats["moved"], 3)

    def test_decided_file_without_home_copy_is_rehomed(self):
        # The decided home (dev/ml/torch.html) no longer has the copy —
        # the sweep re-homes the loose file there instead of parking it
        # in dev/misc.
        home = self.tmp / "dev" / "ml"
        home.mkdir()
        p = self.tmp / "dev" / "torch.html"
        self._seed_decision("torch.html", p.stat().st_size, "ml",
                            home / "torch.html")
        stats = self.router.misc_pass(apply=True)
        self.assertFalse(p.exists())
        self.assertTrue((home / "torch.html").exists())
        self.assertEqual(stats["rehomed"], 1)
        self.assertEqual(stats["moved"], 3)

    def test_plan_mode_lists_rehome_and_skips(self):
        home = self.tmp / "dev" / "ml"
        home.mkdir()
        (home / "notes.rst.txt").write_text("notes")
        notes = self.tmp / "dev" / "notes.rst.txt"
        torch = self.tmp / "dev" / "torch.html"
        self._seed_decision("notes.rst.txt", notes.stat().st_size,
                            "ml", home / "notes.rst.txt")
        self._seed_decision("torch.html", torch.stat().st_size,
                            "ml", home / "torch.html")
        stats = self.router.misc_pass(apply=False)
        self.assertTrue(notes.exists())
        self.assertTrue(torch.exists())
        # macOS tmp paths may print as /private/var/… while the seeded
        # dest keeps the /var/… spelling — compare the destination tail.
        self.assertTrue(any(m.endswith(f"-> {home / 'torch.html'}")
                            for m in stats["moves"]))
        self.assertEqual(stats["kept_home"], 1)
        self.assertTrue(any("copy already at" in s for s in stats["skips"]))

    def test_apply_is_idempotent(self):
        self.router.misc_pass(apply=True)
        stats = self.router.misc_pass(apply=True)
        self.assertEqual(stats["moved"], 0)
        self.assertEqual(len(stats["moves"]), 0)

    def test_collision_gets_a_free_name(self):
        (self.tmp / "dev" / "misc").mkdir()
        (self.tmp / "dev" / "misc" / "a.py").write_text("existing")
        self.router.misc_pass(apply=True)
        self.assertEqual(
            (self.tmp / "dev" / "misc" / "a.py").read_text(), "existing")
        self.assertTrue((self.tmp / "dev" / "misc" / "a_1.py").exists())

    def test_no_config_means_no_work(self):
        empty = _make_router(self.tmp, [])
        stats = empty.misc_pass(apply=True)
        self.assertEqual(stats["scanned"], 0)
        self.assertEqual(stats["moves"], [])

    def test_target_nested_in_another_target_is_not_swept(self):
        (self.tmp / "dev" / "ml").mkdir()
        (self.tmp / "dev" / "ml" / "lesson.html").write_text("<html>")
        (self.tmp / "dev" / "ml" / "notes.py").write_text("x = 1")
        r = _make_router(
            self.tmp,
            [{"folder": str(self.tmp / "misc")},
             {"folder": str(self.tmp / "dev" / "misc"),
              "kinds": ["code", "data"],
              "patterns": ["*.rst.txt", "*.rst"]}],
            targets={
                "development": str(self.tmp / "dev"),
                "ml": str(self.tmp / "dev" / "ml"),
                "misc": str(self.tmp / "misc"),
                "pictures": str(self.tmp / "Pictures"),
            },
        )
        r.misc_pass(apply=True)
        # The ml target lives INSIDE the development target — its loose
        # files are deliberate organization and must stay put.
        self.assertTrue((self.tmp / "dev" / "ml" / "lesson.html").exists())
        self.assertTrue((self.tmp / "dev" / "ml" / "notes.py").exists())


if __name__ == "__main__":
    unittest.main()
