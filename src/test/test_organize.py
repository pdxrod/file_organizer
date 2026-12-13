"""Tests for the single `organize` entry point (item 12a).

organize lives at the project root and dispatches to the computer package
or the phone sync program depending on the platform. These tests cover the
pure parts: platform detection, subcommand mapping, and usage text.
"""

import importlib.util
from importlib.machinery import SourceFileLoader
import io
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

# The repo layout is: organize at the root, package under src/, tests under
# src/test/. Make both importable.
SRC = Path(__file__).resolve().parent.parent
ROOT = SRC.parent
sys.path.insert(0, str(SRC))

_organize_path = ROOT / "organize"
_loader = SourceFileLoader("organize", str(_organize_path))
_spec = importlib.util.spec_from_loader("organize", _loader)
organize = importlib.util.module_from_spec(_spec)
_loader.exec_module(organize)

# The guided test runner is a plain module inside the package; load it by
# path so its _pause prompt can be exercised directly.
_testplan_path = SRC / "file_organizer" / "test_plan.py"
_tp_loader = SourceFileLoader("file_organizer_testplan", str(_testplan_path))
_tp_spec = importlib.util.spec_from_loader("file_organizer_testplan",
                                           _tp_loader)
test_plan = importlib.util.module_from_spec(_tp_spec)
_tp_loader.exec_module(test_plan)


class PlatformDetectionTests(unittest.TestCase):
    def _env_cleared(self):
        self._old = os.environ.get("ORGANIZE_PLATFORM")
        os.environ.pop("ORGANIZE_PLATFORM", None)
        self.addCleanup(
            lambda: os.environ.__setitem__("ORGANIZE_PLATFORM", self._old)
            if self._old is not None
            else os.environ.pop("ORGANIZE_PLATFORM", None)
        )

    def test_flag_overrides_win(self):
        self._env_cleared()
        self.assertEqual(organize.detect_platform(["--phone"]), "phone")
        self.assertEqual(organize.detect_platform(["--computer"]), "computer")
        self.assertEqual(
            organize.detect_platform(["--computer", "--phone"]), "computer"
        )

    def test_env_override(self):
        os.environ["ORGANIZE_PLATFORM"] = "phone"
        self.addCleanup(os.environ.pop, "ORGANIZE_PLATFORM", None)
        self.assertEqual(organize.detect_platform([]), "phone")

    def test_automatic_is_computer_on_this_host(self):
        self._env_cleared()
        # macOS test host has no /system/build.prop — must be computer.
        self.assertEqual(organize.detect_platform([]), "computer")

    def test_split_platform_args_removes_flags(self):
        platform, rest = organize.split_platform_args(
            ["--phone", "scan", "--dry-run"]
        )
        self.assertEqual(platform, "phone")
        self.assertEqual(rest, ["scan", "--dry-run"])
        self.assertIsNone(organize.split_platform_args(["test"])[0])


class SubcommandMappingTests(unittest.TestCase):
    def test_computer_test_is_guided_runner(self):
        mapped, handled = organize.map_command("computer", ["test"])
        self.assertEqual(mapped, ["test"])
        self.assertEqual(handled, "test")

    def test_full_is_shared_by_both_devices(self):
        # 'full' runs the whole pipeline on the computer, the phone's
        # half (rename held files + copy ready files) on the phone.
        mapped, handled = organize.map_command("computer", ["full"])
        self.assertEqual((mapped, handled), (["full"], "full"))
        mapped, handled = organize.map_command("phone", ["full"])
        self.assertEqual((mapped, handled), (["full"], "full"))

    def test_full_is_case_and_dash_insensitive(self):
        for spelling in ("full", "Full", "FULL", "-full", "--FULL"):
            mapped, handled = organize.map_command("computer", [spelling])
            self.assertEqual(handled, "full", spelling)

    def test_computer_sanity_is_dry_run(self):
        mapped, handled = organize.map_command("computer", ["sanity"])
        self.assertEqual(mapped, ["--scan-once"])
        self.assertIsNone(handled)

    def test_computer_test_real_is_production(self):
        mapped, _ = organize.map_command("computer", ["test-real"])
        self.assertEqual(mapped, ["--REAL", "--scan-once"])

    def test_computer_auto_is_production(self):
        mapped, handled = organize.map_command("computer", ["auto"])
        self.assertEqual(mapped, ["--REAL", "--scan-once"])
        self.assertIsNone(handled)

    def test_computer_lifecycle_commands_handled_here(self):
        for cmd in ("start", "stop", "restart", "status", "log", "clean",
                    "gui", "web", "pull", "push", "list", "setup"):
            mapped, handled = organize.map_command("computer", [cmd])
            self.assertEqual(handled, cmd, cmd)
            self.assertEqual(mapped, [cmd])

    def test_adb_subcommands_map_to_phone_pull_flags(self):
        # Regression: `list` and `push` used to be dropped, so every ADB
        # subcommand ran phone_pull.sh with no flags (plain pull mode).
        self.assertEqual(organize.adb_argv(["pull"]), [])
        self.assertEqual(organize.adb_argv(["push"]),
                         ["--push", "--push-config"])
        self.assertEqual(organize.adb_argv(["list"]), ["--list"])

    def test_adb_subcommand_extra_flags_pass_through(self):
        self.assertEqual(
            organize.adb_argv(["push", "--dry-run"]),
            ["--push", "--push-config", "--dry-run"],
        )
        self.assertEqual(
            organize.adb_argv(["pull", "--device", "R5G123", "-v"]),
            ["--device", "R5G123", "-v"],
        )

    def test_phone_scan_is_production(self):
        mapped, handled = organize.map_command("phone", ["scan"])
        self.assertEqual(mapped, ["--scan-once"])
        self.assertIsNone(handled)

    def test_phone_auto_is_production(self):
        mapped, handled = organize.map_command("phone", ["auto"])
        self.assertEqual(mapped, ["--scan-once"])
        self.assertIsNone(handled)

    def test_phone_test_is_guided_runner(self):
        mapped, handled = organize.map_command("phone", ["test"])
        self.assertEqual(mapped, ["test"])
        self.assertEqual(handled, "test")

    def test_phone_sanity_is_dry_run(self):
        mapped, handled = organize.map_command("phone", ["sanity"])
        self.assertEqual(mapped, ["--scan-once", "--dry-run"])
        self.assertIsNone(handled)

    def test_phone_lifecycle_commands_handled_here(self):
        # start/stop/status delegate to phone_sync's own flags; only
        # restart/log/setup are orchestrated by organize itself.
        for cmd in ("restart", "log", "setup"):
            mapped, handled = organize.map_command("phone", [cmd])
            self.assertEqual(handled, cmd, cmd)

    def test_phone_start_maps_to_background_flag(self):
        mapped, handled = organize.map_command("phone", ["start"])
        self.assertEqual(mapped, ["--background"])
        self.assertIsNone(handled)

    def test_find_cloud_drives_maps_and_no_find_proton(self):
        mapped, handled = organize.map_command("phone", ["find-cloud-drives"])
        self.assertEqual(mapped, ["--find-cloud-drives"])
        self.assertIsNone(handled)
        # The user's spec: no specific find-proton command.

    def test_subcommands_are_case_and_dash_insensitive(self):
        """auto, -auto, Auto, AUTO and --AUTO all mean the same thing."""
        expected = ["--REAL", "--scan-once"]
        for spelling in ("auto", "-auto", "--auto", "Auto", "AUTO",
                         "-AUTO", "--AuTo"):
            mapped, handled = organize.map_command("computer", [spelling])
            self.assertEqual(mapped, expected, spelling)
            self.assertIsNone(handled)

    def test_lifecycle_commands_are_case_and_dash_insensitive(self):
        mapped, handled = organize.map_command("computer", ["-StOp"])
        self.assertEqual(handled, "stop")
        mapped, handled = organize.map_command("phone", ["START"])
        self.assertEqual(mapped, ["--background"])
        self.assertIsNone(handled)

    def test_passthrough_flags_are_normalized(self):
        mapped, handled = organize.map_command(
            "computer", ["-real", "Scan-Once", "-V"]
        )
        self.assertEqual(mapped, ["--REAL", "--scan-once", "-v"])
        self.assertIsNone(handled)

    def test_flag_values_pass_through_untouched(self):
        mapped, _ = organize.map_command("computer", ["--config", "MyConfig.YAML"])
        self.assertEqual(mapped, ["--config", "MyConfig.YAML"])

    def test_platform_override_is_case_and_dash_insensitive(self):
        for spelling in ("--phone", "-Phone", "PHONE", "--COMPUTER", "computer"):
            platform, rest = organize.split_platform_args([spelling, "scan"])
            expected = "phone" if spelling.lower().endswith("phone") else "computer"
            self.assertEqual(platform, expected, spelling)
            self.assertEqual(rest, ["scan"])
        self.assertNotIn("find-proton", organize.PHONE_COMMANDS)
        self.assertNotIn("--find-proton", organize.PHONE_PASSTHROUGH)

    def test_phone_rename_maps_to_rename_held(self):
        mapped, handled = organize.map_command("phone", ["rename"])
        self.assertEqual(mapped, ["--rename-held"])
        self.assertIsNone(handled)
        self.assertIn("--rename-held", organize.PHONE_PASSTHROUGH)

    def test_computer_rename_maps_to_the_rename_plan(self):
        # Regression: `organize rename` on a computer used to reach the
        # computer CLI and die with 'unrecognized arguments: rename'.
        for spelling in ("rename", "RENAME", "--Rename"):
            mapped, handled = organize.map_command("computer", [spelling])
            self.assertIsNone(handled, spelling)
            self.assertEqual(mapped, ["--rename"], spelling)

    def test_computer_scan_once_is_not_flagged_phone_only(self):
        # scan-once is a valid computer flag too — must still pass through.
        mapped, handled = organize.map_command("computer", ["scan-once"])
        self.assertEqual(mapped, ["--scan-once"])
        self.assertIsNone(handled)

    def test_unknown_flags_pass_through(self):
        mapped, handled = organize.map_command(
            "computer", ["--REAL", "--scan-once"]
        )
        self.assertEqual(mapped, ["--REAL", "--scan-once"])
        self.assertIsNone(handled)


class UsageTests(unittest.TestCase):
    def test_computer_usage_mentions_scan_and_start(self):
        text = organize.usage("computer")
        self.assertIn("./organize scan", text)
        self.assertIn("./organize start", text)
        self.assertIn("computer", text)

    def test_computer_usage_mentions_full(self):
        text = organize.usage("computer")
        self.assertIn("./organize full", text)
        self.assertIn("route-real", text)
        self.assertIn("tidy-real", text)

    def test_phone_usage_mentions_scan(self):
        text = organize.usage("phone")
        self.assertIn("./organize scan", text)
        self.assertIn("phone", text)

    def test_usage_mentions_auto_on_both_platforms(self):
        for platform in ("computer", "phone"):
            self.assertIn("./organize auto", organize.usage(platform))

    def test_usage_leads_with_auto_before_test(self):
        """./organize auto is the one command most people will run — the
        usage banner must put it first, ahead of the dry-run test command."""
        for platform in ("computer", "phone"):
            text = organize.usage(platform)
            self.assertIn("START HERE", text)
            self.assertLess(
                text.index("./organize auto"),
                text.index("./organize test"),
            )

    def test_usage_mentions_config_files(self):
        # Both texts name the live config files. The template is an
        # implementation detail now mentioned only on the computer.
        self.assertIn("config.yaml", organize.usage("computer"))
        self.assertIn("config_template.yaml", organize.usage("computer"))
        self.assertIn("phone_sync_config.yaml", organize.usage("phone"))

    def test_computer_usage_says_phone_config_is_created_on_the_phone(self):
        text = organize.usage("computer")
        self.assertIn("phone_sync_config.yaml", text)
        self.assertIn("section on the phone", text)
        # Regression: a computer run only ever creates config.yaml, so the
        # old "Both are created ... the first time you run" claim is gone.
        self.assertNotIn("Both are created", text)

    def test_phone_usage_says_config_is_changed_with_the_editor(self):
        text = organize.usage("phone")
        self.assertIn("phone_sync_config.yaml next to organize", text)
        self.assertIn("./organize config", text)
        self.assertIn("guided editor", text)
        self.assertNotIn("Both are created", text)


class ProjectRootTests(unittest.TestCase):
    def test_find_project_root_locates_template(self):
        from file_organizer.config import find_project_root
        root = find_project_root()
        self.assertTrue((root / "config_template.yaml").exists())
        self.assertTrue((root / "organize").exists())

    def test_phone_template_search_walks_up_to_root(self):
        from file_organizer import phone_sync
        # A config path deep in a temp dir: the search must walk up from
        # phone_sync.py to the project root and find config_template.yaml.
        found = phone_sync._find_template(Path("/tmp/nonexistent/xyz"))
        self.assertIsNotNone(found)
        self.assertEqual(found.name, "config_template.yaml")

    def test_resolve_log_path_defaults_inside_config_folder(self):
        """The log lives in the file_organizer folder, never in ~."""
        import tempfile
        from file_organizer.config import resolve_log_path
        with tempfile.TemporaryDirectory() as td:
            cfg_path = str(Path(td) / "config.yaml")
            (Path(td) / "config.yaml").write_text(
                "drives: {}\nlog_path: \"\"\n"
            )
            self.assertEqual(
                resolve_log_path(cfg_path),
                str(Path(td) / ".file_organizer.log"),
            )

    def test_resolve_log_path_respects_explicit_value(self):
        import tempfile
        from file_organizer.config import resolve_log_path
        with tempfile.TemporaryDirectory() as td:
            cfg_path = str(Path(td) / "config.yaml")
            (Path(td) / "config.yaml").write_text(
                f"log_path: \"{td}/custom.log\"\n"
            )
            self.assertEqual(
                resolve_log_path(cfg_path),
                str(Path(td) / "custom.log"),
            )


class MainEntryTests(unittest.TestCase):
    def test_help_prints_same_instructions_as_no_args(self):
        """`organize help` and `organize` print the same instructions."""
        import io
        from contextlib import redirect_stdout
        # Bare `organize` auto-opens the config editor when the device's
        # config is missing/invalid (neither config is tracked in git),
        # so pin the platform AND mock the auto-open decision — both
        # calls then print the same usage text without touching a config.
        os.environ["ORGANIZE_PLATFORM"] = "phone"
        self.addCleanup(os.environ.pop, "ORGANIZE_PLATFORM", None)
        buf1, buf2 = io.StringIO(), io.StringIO()
        with mock.patch.object(organize, "bare_run_action",
                               return_value="usage"):
            with redirect_stdout(buf1):
                organize.main([])
        with redirect_stdout(buf2):
            organize.main(["help"])
        self.assertEqual(buf1.getvalue(), buf2.getvalue())
        self.assertIn("START HERE", buf2.getvalue())
        self.assertIn("./organize auto", buf2.getvalue())

    def test_help_flag_variants_print_instructions(self):
        import io
        from contextlib import redirect_stdout
        for spelling in ("HELP", "--help", "-H"):
            buf = io.StringIO()
            with redirect_stdout(buf):
                organize.main([spelling])
            self.assertIn("START HERE", buf.getvalue(), spelling)

    def test_version_prints_version_number(self):
        import io
        from contextlib import redirect_stdout
        from file_organizer import __version__
        for spelling in ("version", "VERSION", "--version"):
            buf = io.StringIO()
            with redirect_stdout(buf):
                organize.main([spelling])
            self.assertEqual(
                buf.getvalue().strip(), f"organize {__version__}", spelling
            )

    def test_phone_rename_still_maps_to_rename_held(self):
        # `organize rename` means different things per device: held-file
        # renames on the phone, the rename plan on a computer.
        mapped, handled = organize.map_command("phone", ["rename"])
        self.assertEqual(mapped, ["--rename-held"])
        self.assertIsNone(handled)
        mapped, handled = organize.map_command("computer", ["rename"])
        self.assertEqual(mapped, ["--rename"])
        self.assertIsNone(handled)

    def test_usage_mentions_version_command(self):
        for platform in ("computer", "phone"):
            self.assertIn(
                "./organize version", organize.usage(platform)
            )


class ConfigSubcommandTests(unittest.TestCase):
    """`organize config` — the guided editor subcommand (item: config flag)."""

    def test_computer_config_is_handled_by_organize(self):
        for spelling in ("config", "Config", "CONFIG"):
            mapped, handled = organize.map_command("computer", [spelling])
            self.assertEqual(handled, "config", spelling)
            self.assertEqual(mapped, [spelling], spelling)

    def test_dashed_config_flag_still_passes_through(self):
        # `--config FILE` keeps its old meaning: a config path for the CLI.
        mapped, handled = organize.map_command(
            "computer", ["--config", "MyConfig.YAML"]
        )
        self.assertIsNone(handled)
        self.assertEqual(mapped, ["--config", "MyConfig.YAML"])
        # The dashed form alone is a CLI error, not the editor.
        mapped, handled = organize.map_command("computer", ["--config"])
        self.assertIsNone(handled)

    def test_phone_config_is_the_guided_editor(self):
        mapped, handled = organize.map_command("phone", ["config"])
        self.assertEqual(handled, "config")
        self.assertEqual(mapped, ["config"])
        # ...while the dashed flag still passes through on the phone.
        mapped, handled = organize.map_command("phone", ["--config", "p.yaml"])
        self.assertIsNone(handled)
        self.assertEqual(mapped, ["--config", "p.yaml"])

    def test_phone_config_keeps_extra_args(self):
        mapped, handled = organize.map_command("phone", ["config", "-v"])
        self.assertEqual(handled, "config")
        self.assertEqual(mapped, ["config", "-v"])


class WrongDeviceTests(unittest.TestCase):
    """A command that exists on the OTHER device must explain itself —
    never leak the local CLI's 'unrecognized arguments' error."""

    COMPUTER_ONLY = [
        "test-real", "sync", "dedupe", "cleanup",
        "clean", "git", "git-real", "rename-real",
        "misc-sweep", "misc-sweep-real",
        "route", "route-real", "route-status", "route-undo",
        "sort", "sort-real", "sort-status", "sort-undo",
        "gui", "web", "pull", "push", "list",
    ]

    PHONE_ONLY = ["dry-run", "stats", "find-cloud-drives", "make-config"]

    def test_phone_running_computer_commands_explains_them(self):
        for cmd in self.COMPUTER_ONLY:
            mapped, handled = organize.map_command("phone", [cmd])
            self.assertEqual(handled, f"computer-only-{cmd}", cmd)
            self.assertEqual(mapped, [], cmd)

    def test_computer_running_phone_commands_explains_them(self):
        for cmd in self.PHONE_ONLY:
            mapped, handled = organize.map_command("computer", [cmd])
            self.assertEqual(handled, f"phone-only-{cmd}", cmd)
            self.assertEqual(mapped, [], cmd)

    def test_wrong_device_commands_are_case_and_dash_insensitive(self):
        mapped, handled = organize.map_command("phone", ["-Test-Real"])
        self.assertEqual(handled, "computer-only-test-real")
        mapped, handled = organize.map_command("computer", ["--STATS"])
        self.assertEqual(handled, "phone-only-stats")

    def test_valid_flags_still_pass_through(self):
        # scan-once is both a phone subcommand and a real computer flag.
        mapped, handled = organize.map_command("computer", ["scan-once"])
        self.assertIsNone(handled)
        self.assertEqual(mapped, ["--scan-once"])
        # --config FILE stays a passthrough on both devices.
        for platform in ("phone", "computer"):
            mapped, handled = organize.map_command(
                platform, ["--config", "some.yaml"]
            )
            self.assertIsNone(handled, platform)

    def test_commands_that_exist_on_both_still_work(self):
        for cmd in ("test", "sanity", "scan", "auto", "start", "stop",
                    "status",
                    "restart", "log", "setup"):
            for platform in ("phone", "computer"):
                _, handled = organize.map_command(platform, [cmd])
                # Lifecycle commands (start/status/…) are handled by
                # organize itself — but none may ever come back as a
                # wrong-device explanation.
                self.assertTrue(
                    handled is None or handled == cmd,
                    f"{platform} {cmd} -> {handled}",
                )

    def test_test_real_message_points_at_phone_scan(self):
        text = organize.computer_only_message("test-real")
        self.assertIn("computer-only", text)
        self.assertIn("./organize scan", text)

    def test_route_message_points_at_phone_rename(self):
        text = organize.computer_only_message("route")
        self.assertIn("./organize rename", text)
        self.assertIn("computer", text)

    def test_full_message_points_at_computer_full(self):
        text = organize.computer_only_message("full")
        self.assertIn("./organize full", text)
        self.assertIn("route-real", text)
        self.assertIn("tidy-real", text)

    def test_stats_message_points_at_computer_status(self):
        text = organize.phone_only_message("stats")
        self.assertIn("./organize status", text)
        self.assertIn("phone-only", text)

    def test_generic_message_names_the_device(self):
        self.assertIn("computer-only", organize.computer_only_message("x-y-z"))
        self.assertIn("phone-only", organize.phone_only_message("x-y-z"))

    def test_wrong_device_command_explains_itself_via_main(self):
        """The real entry point prints the explanation, not argparse's
        'unrecognized arguments'."""
        import io
        from contextlib import redirect_stderr
        for argv, marker in ((["--phone", "test-real"], "computer-only"),
                             (["--computer", "stats"], "phone-only")):
            buf = io.StringIO()
            with redirect_stderr(buf):
                code = organize.main(argv)
            self.assertEqual(code, 1, argv)
            self.assertIn(marker, buf.getvalue(), argv)
            self.assertNotIn("unrecognized", buf.getvalue(), argv)

    def test_config_is_not_a_wrong_device_command(self):
        # `config` now exists on BOTH devices (computer: config.yaml,
        # phone: phone_sync_config.yaml) — it must never be explained
        # away as a computer-only command.
        text = organize.computer_only_message("config")
        self.assertNotIn("make-config", text)
        mapped, handled = organize.map_command("phone", ["config"])
        self.assertEqual(handled, "config")

    def test_computer_usage_mentions_config_command(self):
        text = organize.usage("computer")
        self.assertIn("./organize config", text)
        self.assertIn("guided", text)
        # The phone usage lists its own guided config editor — for
        # phone_sync_config.yaml — not the computer's config.yaml line.
        phone_text = organize.usage("phone")
        self.assertIn("phone_sync_config.yaml", phone_text)
        self.assertNotIn("change config.yaml section by section", phone_text)


class BareRunActionTests(unittest.TestCase):
    """Plain `./organize` auto-opens the editor when config.yaml is
    missing or invalid (the user's rule)."""

    def _tmp_config(self, text=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "config.yaml"
        if text is not None:
            path.write_text(text)
        return path

    def test_phone_missing_config_opens_editor(self):
        self.assertEqual(
            organize.bare_run_action("phone", config_path="/no/such/file"),
            "config",
        )

    def test_phone_valid_config_prints_usage(self):
        path = self._tmp_config("target_directory: /storage/emulated/0/staging\n")
        self.assertEqual(
            organize.bare_run_action("phone", config_path=str(path)),
            "usage",
        )

    def test_phone_invalid_config_opens_editor(self):
        path = self._tmp_config("target_directory\n\t/storage/x\n")
        self.assertEqual(
            organize.bare_run_action("phone", config_path=str(path)),
            "config",
        )

    def test_missing_config_opens_editor(self):
        path = self._tmp_config()
        self.assertEqual(
            organize.bare_run_action("computer", config_path=str(path)),
            "config",
        )

    def test_valid_config_prints_usage(self):
        path = self._tmp_config("output_base: organized\n")
        self.assertEqual(
            organize.bare_run_action("computer", config_path=str(path)),
            "usage",
        )

    def test_invalid_config_opens_editor(self):
        path = self._tmp_config("drives:\n\tMAIN_DRIVE: /tmp\n")
        self.assertEqual(
            organize.bare_run_action("computer", config_path=str(path)),
            "config",
        )

    def test_yaml_syntax_error_opens_editor(self):
        path = self._tmp_config("drives: [unclosed\n")
        self.assertEqual(
            organize.bare_run_action("computer", config_path=str(path)),
            "config",
        )


class GuiInterpreterTests(unittest.TestCase):
    """'organize gui' must launch with an interpreter whose Tk is 8.6+.

    Apple's bundled /usr/bin/python3 ships Tk 8.5 (2010-era Aqua Tk),
    which draws an empty black window on modern macOS. gui_python()
    prefers the current interpreter when its Tk is modern, otherwise
    the newest installed python3 with a modern Tk, otherwise None.
    """

    def test_current_interpreter_preferred_when_tk_modern(self):
        with mock.patch.object(organize, "tk_is_modern", return_value=True):
            self.assertEqual(organize.gui_python(), sys.executable)

    def test_newer_python_chosen_when_current_tk_old(self):
        def fake_modern(exe):
            return exe != sys.executable

        with mock.patch.object(organize, "tk_is_modern",
                               side_effect=fake_modern), \
             mock.patch.object(shutil, "which",
                               return_value="/opt/homebrew/bin/python3.14"):
            self.assertEqual(organize.gui_python(),
                             "/opt/homebrew/bin/python3.14")

    def test_none_when_no_modern_tk_anywhere(self):
        with mock.patch.object(organize, "tk_is_modern", return_value=False), \
             mock.patch.object(shutil, "which", return_value=None):
            self.assertIsNone(organize.gui_python())

    def test_candidates_checked_newest_first(self):
        checked = []

        def fake_modern(exe):
            checked.append(exe)
            return False

        with mock.patch.object(organize, "tk_is_modern",
                               side_effect=fake_modern), \
             mock.patch.object(shutil, "which",
                               side_effect=lambda name: f"/opt/{name}"):
            self.assertIsNone(organize.gui_python())
        self.assertEqual(
            checked,
            [sys.executable, "/opt/python3.14", "/opt/python3.13",
             "/opt/python3.12", "/opt/python3.11", "/opt/python3.10"],
        )

    def test_current_interpreter_never_relaunched(self):
        # A candidate resolving to sys.executable itself must be skipped
        # (it cannot be newer than the interpreter already running).
        with mock.patch.object(organize, "tk_is_modern", return_value=False), \
             mock.patch.object(shutil, "which",
                               return_value=sys.executable):
            self.assertIsNone(organize.gui_python())


class WebInterpreterTests(unittest.TestCase):
    """'organize web' must launch with an interpreter that has flask.

    Apple's bundled /usr/bin/python3 doesn't ship flask, so web_python()
    prefers the current interpreter when it can import flask, otherwise
    the newest installed python3 with flask, otherwise None.
    """

    def test_current_interpreter_preferred_when_flask_present(self):
        with mock.patch.object(organize, "flask_available", return_value=True):
            self.assertEqual(organize.web_python(), sys.executable)

    def test_newer_python_chosen_when_current_lacks_flask(self):
        def fake_available(exe):
            return exe != sys.executable

        with mock.patch.object(organize, "flask_available",
                               side_effect=fake_available), \
             mock.patch.object(shutil, "which",
                               return_value="/opt/homebrew/bin/python3.14"):
            self.assertEqual(organize.web_python(),
                             "/opt/homebrew/bin/python3.14")

    def test_none_when_no_flask_anywhere(self):
        with mock.patch.object(organize, "flask_available", return_value=False), \
             mock.patch.object(shutil, "which", return_value=None):
            self.assertIsNone(organize.web_python())

    def test_candidates_checked_newest_first(self):
        checked = []

        def fake_available(exe):
            checked.append(exe)
            return False

        with mock.patch.object(organize, "flask_available",
                               side_effect=fake_available), \
             mock.patch.object(shutil, "which",
                               side_effect=lambda name: f"/opt/{name}"):
            self.assertIsNone(organize.web_python())
        self.assertEqual(
            checked,
            [sys.executable, "/opt/python3.14", "/opt/python3.13",
             "/opt/python3.12", "/opt/python3.11", "/opt/python3.10"],
        )

    def test_current_interpreter_never_relaunched(self):
        # A candidate resolving to sys.executable itself must be skipped
        # (it cannot be newer than the interpreter already running).
        with mock.patch.object(organize, "flask_available", return_value=False), \
             mock.patch.object(shutil, "which",
                               return_value=sys.executable):
            self.assertIsNone(organize.web_python())


class TailLogQuitTests(unittest.TestCase):
    """'organize log' must offer a typed quit (q) when interactive.

    Ctrl+C remains a fallback, but the advertised way to stop is typing
    q and pressing Enter, so users who don't know Ctrl+C can still exit.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "organize.log"
        self.path.write_text("recent line\n")
        self.lines = []

    def _log(self, msg=""):
        self.lines.append(str(msg))

    def test_q_stops_interactive_follow(self):
        with mock.patch.object(sys.stdin, "isatty", return_value=True), \
             mock.patch.object(organize, "_stdin_ready", return_value=True), \
             mock.patch.object(sys.stdin, "read", return_value="q"), \
             mock.patch("time.sleep"), \
             mock.patch("sys.stdout", io.StringIO()):
            organize.tail_log(self.path, self._log)  # returns, not loops
        self.assertTrue(any("press q" in m for m in self.lines))

    def test_uppercase_q_also_stops(self):
        with mock.patch.object(sys.stdin, "isatty", return_value=True), \
             mock.patch.object(organize, "_stdin_ready", return_value=True), \
             mock.patch.object(sys.stdin, "read", return_value="Q"), \
             mock.patch("time.sleep"), \
             mock.patch("sys.stdout", io.StringIO()):
            organize.tail_log(self.path, self._log)

    def test_x_also_stops_interactive_follow(self):
        with mock.patch.object(sys.stdin, "isatty", return_value=True), \
             mock.patch.object(organize, "_stdin_ready", return_value=True), \
             mock.patch.object(sys.stdin, "read", return_value="x"), \
             mock.patch("time.sleep") as sl, \
             mock.patch("sys.stdout", io.StringIO()):
            organize.tail_log(self.path, self._log)  # returns, not loops
        sl.assert_not_called()

    def test_other_keys_keep_following(self):
        # A non-q/x key must not stop the follow; Ctrl+C still interrupts.
        with mock.patch.object(sys.stdin, "isatty", return_value=True), \
             mock.patch.object(organize, "_stdin_ready", return_value=True), \
             mock.patch.object(sys.stdin, "read", return_value="a"), \
             mock.patch("time.sleep", side_effect=KeyboardInterrupt), \
             mock.patch("sys.stdout", io.StringIO()):
            organize.tail_log(self.path, self._log)  # exits via interrupt

    def test_non_interactive_never_reads_stdin(self):
        ready = mock.Mock()
        with mock.patch.object(sys.stdin, "isatty", return_value=False), \
             mock.patch.object(organize, "_stdin_ready", ready), \
             mock.patch("time.sleep", side_effect=KeyboardInterrupt), \
             mock.patch("sys.stdout", io.StringIO()):
            organize.tail_log(self.path, self._log)
        ready.assert_not_called()


class TestPlanPauseTests(unittest.TestCase):
    """'organize test' pauses: typing x cancels, Enter continues."""

    def test_x_cancels_cleanly(self):
        out = io.StringIO()
        with mock.patch("builtins.input", return_value="x"), \
             mock.patch("sys.stdout", out):
            with self.assertRaises(SystemExit) as ctx:
                test_plan._pause("Ready?")
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("Stopped", out.getvalue())

    def test_x_is_case_and_space_insensitive(self):
        with mock.patch("builtins.input", return_value="  X  "), \
             mock.patch("sys.stdout", io.StringIO()):
            with self.assertRaises(SystemExit):
                test_plan._pause("Ready?")

    def test_enter_continues(self):
        with mock.patch("builtins.input", return_value=""), \
             mock.patch("sys.stdout", io.StringIO()):
            test_plan._pause("Ready?")  # no exception

    def test_ctrl_c_still_cancels(self):
        with mock.patch("builtins.input", side_effect=KeyboardInterrupt), \
             mock.patch("sys.stdout", io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                test_plan._pause("Ready?")
        self.assertEqual(ctx.exception.code, 130)

    def test_eof_continues(self):
        out = io.StringIO()
        with mock.patch("builtins.input", side_effect=EOFError), \
             mock.patch("sys.stdout", out):
            test_plan._pause("Ready?")  # no exception
        self.assertIn("continuing", out.getvalue())


class ComputerFullTests(unittest.TestCase):
    """'organize full' — the guided EVERYTHING run (computer only)."""

    def test_missing_config_stops_before_any_prompt(self):
        with mock.patch.object(organize, "computer_config_path",
                               return_value=Path("/no/such/config.yaml")):
            code = organize.computer_full(lambda m: None)
        self.assertEqual(code, 1)

    def test_phone_ready_matches_device_state_rows(self):
        fake = mock.Mock()
        fake.stdout = (
            "Connected devices:\n"
            "R5GL11RL4ML       device product:a20 model:SM-A20\n"
        )
        fake.stderr = ""
        with mock.patch("subprocess.run", return_value=fake):
            self.assertTrue(organize._phone_ready())

    def test_phone_ready_rejects_unauthorized_and_offline(self):
        for state in ("unauthorized", "offline"):
            fake = mock.Mock()
            fake.stdout = (
                "Connected devices:\n"
                f"R5GL11RL4ML       {state}\n"
            )
            fake.stderr = ""
            with mock.patch("subprocess.run", return_value=fake):
                self.assertFalse(organize._phone_ready(), state)

    def test_phone_ready_false_when_no_devices(self):
        fake = mock.Mock()
        fake.stdout = "No devices connected.\n"
        fake.stderr = ""
        with mock.patch("subprocess.run", return_value=fake):
            self.assertFalse(organize._phone_ready())

    def test_phone_ready_false_when_adb_run_fails(self):
        with mock.patch("subprocess.run", side_effect=OSError("no adb")):
            self.assertFalse(organize._phone_ready())

    def test_x_cancels_before_anything_runs(self):
        with mock.patch.object(organize, "_read_key", return_value="x"), \
             mock.patch("sys.stdout", io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                organize._full_pause("Ready?")
        self.assertEqual(ctx.exception.code, 0)

    def test_q_also_cancels(self):
        with mock.patch.object(organize, "_read_key", return_value="q"), \
             mock.patch("sys.stdout", io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                organize._full_pause("Ready?")
        self.assertEqual(ctx.exception.code, 0)

    def test_enter_continues(self):
        with mock.patch.object(organize, "_read_key", return_value="\n"), \
             mock.patch("sys.stdout", io.StringIO()):
            organize._full_pause("Ready?")  # no exception

    def test_ctrl_c_cancels_with_130(self):
        with mock.patch.object(organize, "_read_key",
                               side_effect=KeyboardInterrupt), \
             mock.patch("sys.stdout", io.StringIO()):
            with self.assertRaises(SystemExit) as ctx:
                organize._full_pause("Ready?")
        self.assertEqual(ctx.exception.code, 130)

    def test_eof_continues(self):
        out = io.StringIO()
        with mock.patch.object(organize, "_read_key", return_value=""), \
             mock.patch("sys.stdout", out):
            organize._full_pause("Ready?")  # no exception
        self.assertIn("continuing", out.getvalue())


if __name__ == "__main__":
    unittest.main()
