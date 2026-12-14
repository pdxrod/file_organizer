#!/usr/bin/env python3
"""CLI entry point for file_organizer."""

import os, sys, argparse, logging, signal, subprocess, time, yaml
from pathlib import Path

from file_organizer.config import Config, ConfigError, report_first_run, resolve_log_path, find_project_root, ensure_output_dir, CONFIG_VERSION
from file_organizer.scanner import FileScanner
from file_organizer.analyzer import ContentAnalyzer
from file_organizer.organizer import Organizer
from file_organizer.sync_engine import SyncEngine
from file_organizer.run_lock import RunLock
from file_organizer.softlink_handler import SoftlinkHandler
from file_organizer.auto_git import AutoGit
from file_organizer.dedup import DedupEngine
from file_organizer.organizer import _TYPE_MAP

logger = logging.getLogger("file_organizer")

def setup_logging(verbose: bool = False, config_path: str = "config.yaml"):
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(resolve_log_path(config_path)),
        ],
    )

def auto_pull_enabled(config: Config) -> bool:
    """Should a production auto cycle attempt the ADB phone pull?

    True unless phone_pull.auto_pull is explicitly false in config.yaml.
    The pull itself is best-effort — phone_pull.sh exits quietly when no
    device is connected.
    """
    pp = config.raw_config.get("phone_pull") or {}
    return bool(pp.get("auto_pull", True))


def run_auto_phone_pull(config: Config) -> bool:
    """Best-effort ADB phone pull for production auto cycles.

    Runs src/phone_pull.sh in quiet pull mode. Returns True when a pull
    actually ran, False when it was skipped or nothing was connected.
    Never raises — a broken adb setup must not break the organize cycle.
    """
    if not auto_pull_enabled(config):
        return False
    logger.info("Auto phone pull: checking for a connected phone...")
    done = {"flag": False}
    if sys.stdout.isatty():
        import threading

        def _spin():
            frames = ("|", "/", "-", "\\")
            i = 0
            while not done["flag"]:
                sys.stdout.write("\r  " + frames[i % 4]
                                 + "  pulling from the phone…")
                sys.stdout.flush()
                i += 1
                time.sleep(0.15)
            sys.stdout.write("\r  done\n")
            sys.stdout.flush()

        threading.Thread(target=_spin, daemon=True).start()
    try:
        from file_organizer.phone_pull import Puller
        ok = Puller(config.raw_config, quiet=True).pull_all()
        if ok:
            logger.info("Auto phone pull finished.")
        else:
            logger.warning("Auto phone pull reported a problem — see the "
                           "messages above.")
        return ok
    except Exception as exc:  # noqa: BLE001 — never break the cycle
        logger.warning("Auto phone pull failed: %s", exc)
        return False
    finally:
        done["flag"] = True


def compute_idle_sleep(base: int, factor: int, max_multiplier: int, streak: int) -> int:
    """Sleep duration for a daemon cycle after `streak` idle cycles.

    Each idle cycle multiplies the base interval by `factor`, capped at
    base * max_multiplier. Any action resets the streak to 0 (item 14).
    Kept in sync with phone_sync.compute_idle_sleep.
    """
    if streak <= 0 or factor <= 1:
        return base
    multiplier = min(factor ** min(streak, 12), max_multiplier)
    return base * multiplier


def run_full_cycle(config: Config, dry_run: bool = False):
    """Run a full organization + sync + dedup cycle.

    Returns (actions, sync_thread):
      actions      — dict counting real changes (links, sync transfers,
                     dedup removals, git inits) for idle detection.
      sync_thread  — the background sync thread, or None if no sync ran.
    """
    actions = {
        "links_created": 0,
        "orphans_removed": 0,
        "sync_changes": 0,
        "dedup_removed": 0,
        "git_initialized": 0,
        "collapse_changes": 0,
    }
    sync_thread = None
    scanner = FileScanner(config)
    analyzer = ContentAnalyzer(config)
    organizer = Organizer(config)
    sync_engine = SyncEngine(config)
    softlink_handler = SoftlinkHandler(config)
    auto_git = AutoGit(config)
    dedup = DedupEngine(config)

    if dry_run:
        logger.info("=== PLAN ONLY — nothing will be changed ===")
    else:
        logger.info("=== LIVE RUN — changes will be applied ===")

    # 1. Auto phone pull — FIRST, before anything else: if a phone is
    # connected, its ready files land on this computer before the scan
    # builds the organized tree, so freshly pulled files are organized
    # and synced in this same cycle instead of the next one. Best-effort:
    # no device = one quiet log line.
    if not dry_run:
        pulled = run_auto_phone_pull(config)
        if pulled:
            logger.info("Auto phone pull: pulled the phone's files "
                        "onto this computer")

    # 2. Scan — build allowed extensions from organize_file_types config
    allowed_types: list[str] = config.raw_config.get("organize_file_types", []) or []
    if allowed_types:
        allowed_extensions: set[str] = {
            ext for ext, ftype in _TYPE_MAP.items() if ftype in allowed_types
        }
        logger.info("Filtering to file types: %s (%d extensions)",
                     allowed_types, len(allowed_extensions))
    else:
        allowed_extensions = None  # include all

    logger.info("Scanning source folders...")
    scanned = list(scanner.scan_all_sources(allowed_extensions=allowed_extensions))
    logger.info("Scanned %d files.", len(scanned))

    # 3. Analyze
    if config.raw_config.get("enable_content_analysis", False):
        logger.info("Analyzing file contents...")
        file_keywords = []
        for sf in scanned:
            kws = analyzer.analyze_file(sf.path)
            if kws:
                file_keywords.append((sf.path, kws))
        freq = analyzer.build_category_frequencies(file_keywords)
        categories = analyzer.filter_meaningful_categories(freq, total_files=len(scanned))
        logger.info("Found %d meaningful categories.", len(categories))
    else:
        categories = []

    # 4. Organize
    logger.info("Building organized link tree...")
    # Build mapping of file -> assigned categories
    file_cat_map: dict = {}
    if categories:
        for fp, kws in file_keywords:
            matched = [cat for cat in categories if cat in kws]
            if matched:
                file_cat_map[fp] = matched
    # Convert scanned files to entries for organizer
    entries = [(sf.path, sf.mtime, file_cat_map.get(sf.path, [])) for sf in scanned]
    stats = organizer.organize(entries, dry_run=dry_run)
    logger.info('Links created: %s', stats)
    actions["links_created"] += stats.get("links_created", 0)
    valid_files = {sf.path for sf in scanned}
    # Keep organized/ links that point at files the router has already
    # moved into their category/year folders (~/Videos and ~/dev are not
    # in source_folders, so without this the next cleanup would remove
    # the router's own links).
    try:
        if config.raw_config.get("router", {}).get("enabled"):
            from file_organizer.router import Router
            for e in Router(config).state["entries"].values():
                dest = e.get("dest") if e.get("applied") else ""
                if dest and Path(dest).exists():
                    valid_files.add(Path(dest))
    except Exception as e:  # never break the cycle over link housekeeping
        logger.warning("Could not load router destinations: %s", e)
    if not dry_run:
        actions["orphans_removed"] += organizer.clean_orphaned_links(valid_files)

    # 5. Sync — run in background thread so slow ProtonDrive/external
    # drives don't block the fast scan + organize work
    if config.raw_config.get("enable_folder_sync", False) and not dry_run:
        logger.info("Starting background folder sync...")
        import threading
        def background_sync():
            try:
                summary = sync_engine.run_all_sync_pairs()
                actions["sync_changes"] = sync_engine.last_change_count
                logger.info("Background sync complete: %s", summary)
            except Exception as e:
                logger.error("Background sync failed: %s", e)
        sync_thread = threading.Thread(target=background_sync, daemon=True)
        sync_thread.start()

    # 6. Softlink handling (exclude patterns for rsync)
    exclude_for_rsync = softlink_handler.get_rsync_exclude_patterns()
    if exclude_for_rsync:
        logger.info("Excluding from sync: %s", exclude_for_rsync[:10])

    # 7. Auto-git (only in production mode — this makes real changes)
    if auto_git.enabled and not dry_run:
        logger.info("Auto-git scan...")
        git_summary = auto_git.scan_and_init()
        logger.info("Auto-git: %s", git_summary)
        actions["git_initialized"] += git_summary.get("initialized", 0)

    # 7b. Wait for the folder sync to finish before anything below deletes
    # files (dedup / collapse / copy-tidy). A background rsync still in
    # flight would re-copy a file the dedupe just deleted from the other
    # side of a pair, so copies came back every cycle (e.g. ~/misc ↔
    # Proton/misc restoring foo_1.mp3 after the tidy deleted it). The sync
    # still runs concurrently with the fast scan/organize work above.
    if sync_thread is not None:
        sync_thread.join()

    # 8. Dedup
    if config.raw_config.get("enable_duplicate_detection", False):
        logger.info("Running deduplication...")
        dedup_summary = dedup.run(dry_run=dry_run)
        logger.info("Dedup: %s", dedup_summary)
        actions["dedup_removed"] += dedup_summary.get("removed", 0)

    # 8. (N)-rename-family collapse (item 10). Deleting siblings is
    # destructive, so it runs only when the config flag is on AND we are
    # not in dry-run. Use `--collapse-renames` for a dry-run preview.
    if config.raw_config.get("collapse_rename_families", False):
        logger.info("Collapsing (N)-rename families...")
        collapse_stats = _run_collapse(config, dry_run=dry_run)
        logger.info("Collapse: %s", collapse_stats)
        actions["collapse_changes"] += (
            collapse_stats.get("renamed", 0) + collapse_stats.get("deleted", 0)
        )

    # 9. Copy-name tidy-up: repair trailing ' (N)' counters
    # ('foo.m4a (1)' → 'foo_1.m4a', counter preserved, different files
    # kept) and delete foo_1 / foo (1) / foo-1 / foo 1 / foo (1) (1) copies
    # when a plain-named file with IDENTICAL content exists. Runs in every
    # auto cycle (previews in dry-run); identical bytes are the only
    # thing ever deleted, so nothing real is lost.
    if config.raw_config.get("dedupe_download_copies", True):
        logger.info("Deduping download copies...")
        dedupe_stats = _run_download_copy_dedupe(config, dry_run=dry_run)
        logger.info("Download-copy dedupe: %s", dedupe_stats)
        actions["dedup_removed"] += dedupe_stats.get("deleted", 0)
        actions["dedup_removed"] += dedupe_stats.get("renamed", 0)

    logger.info("=== Cycle complete ===")
    return actions, sync_thread


def _router_watch_pass(config: Config, apply: bool = False) -> dict:
    """Route new files that appear in the router's watch folders
    (router.watch_folders in config.yaml). Runs each cycle when the
    router is enabled with watch_on_cycles. Returns the router stats,
    or {} when nothing ran.
    """
    raw = config.raw_config.get("router") or {}
    if not raw.get("enabled") or not raw.get("watch_on_cycles", True):
        return {}
    try:
        from file_organizer.router import Router
        router = Router(config)
    except Exception as e:  # never break the main cycle over routing
        logger.warning("Router watch pass skipped: %s", e)
        return {}
    if not router.enabled or not router.watch_folders:
        return {}
    try:
        stats = router.watch_pass(apply=apply)
    except Exception as e:
        logger.warning("Router watch pass failed: %s", e)
        return {}
    if stats.get("moved") or stats.get("copied"):
        logger.info("Router watch pass: moved %s, copied %s new files.",
                    stats["moved"], stats["copied"])
    elif apply:
        logger.info("Router watch pass: nothing new to route.")
    return stats


def _collapse_folders(config: Config):
    """Folders to scan for (N)-rename families: organize_folders, falling
    back to source_folders."""
    return (
        config.raw_config.get("organize_folders")
        or config.raw_config.get("source_folders")
        or []
    )


def _run_collapse(config: Config, dry_run: bool = True) -> dict:
    """Plan (and optionally apply) the duplicate collapse across the
    configured folders: (N)-rename families plus identical-content '_N'
    duplicates. Returns stats {"renamed", "deleted"}."""
    from file_organizer.rename_family import collapse_in_tree, apply_collapse
    actions = []
    for folder in _collapse_folders(config):
        root = Path(folder)
        if not root.exists():
            logger.warning("Collapse: skipping missing folder %s", root)
            continue
        # keep_differing: siblings whose content differs from the winner
        # are NOT deleted — numbered web-archive assets are different
        # files, not duplicates.
        actions.extend(collapse_in_tree(root, keep_differing=True))
    return apply_collapse(actions, dry_run=dry_run)


def _run_download_copy_dedupe(config: Config, dry_run: bool = True) -> dict:
    """Delete redundant download copies (foo_1, foo (1), foo-1,
    foo 1, foo (1) (1)) across the configured folders when a plain-named
    file with identical content exists, rename differing (N)/-N/' N'
    copies to the '_N' form, and repair trailing ' (N)' counters
    ('foo.m4a (1)' → 'foo_1.m4a'). Returns stats {"renamed", "deleted"}."""
    from file_organizer.rename_family import (
        download_copies_in_tree, trailing_counter_fixes_in_tree,
        apply_collapse,
    )
    actions = []
    for folder in _dedupe_folders(config):
        root = Path(folder)
        if not root.exists():
            logger.warning(
                "Download-copy dedupe: skipping missing folder %s", root
            )
            continue
        actions.extend(trailing_counter_fixes_in_tree(root))
        actions.extend(download_copies_in_tree(root))
    return apply_collapse(actions, dry_run=dry_run)


def _dedupe_folders(config: Config):
    """Folders to scan for redundant download copies: organize_folders AND
    source_folders — copies pile up in both (e.g. MAIN_DRIVE/misc and
    MAIN_DRIVE/pol are sources, not organize targets).

    Sync-pair peers are included too, or the next sync undoes the work:
    deleting foo_1.mp3 from ~/misc is pointless when the two-way pair
    ~/misc ↔ Proton/misc copies it straight back from the other side.
    For a two-way pair, cleaning one side cleans both; for a one-way
    pair, the SOURCE is added when the TARGET is a dedupe folder
    (otherwise the source restores the copies on the next cycle).
    """
    folders = []
    seen = set()
    for f in (config.raw_config.get("organize_folders") or []) + \
            (config.raw_config.get("source_folders") or []):
        if f not in seen:
            seen.add(f)
            folders.append(f)
    # Fixpoint: a peer added by one pair may be the target of another
    # pair (chains), so keep expanding until nothing new appears.
    changed = True
    while changed:
        changed = False
        for pair in config.raw_config.get("sync_pairs") or []:
            sides = pair.get("folders") or []
            if len(sides) == 2 and (
                    sides[0] in seen or sides[1] in seen):
                for side in sides:
                    if side not in seen:
                        seen.add(side)
                        folders.append(side)
                        changed = True
        for pair in config.raw_config.get("one_way_pairs") or []:
            sides = pair.get("folders") or []
            if len(sides) == 2 and sides[1] in seen and sides[0] not in seen:
                seen.add(sides[0])
                folders.append(sides[0])
                changed = True
    return folders

def normalize_flag_token(token, option_strings):
    """One CLI flag token → its canonical spelling.

    Case-insensitive and dash-optional: real, -real, Real, REAL, --real
    and -REAL all resolve to --REAL. Tokens that match no known option
    pass through untouched (they are values, e.g. a file name after
    --config).
    """
    name = token.lstrip("-").lower()
    for canon in option_strings:
        if canon.lstrip("-").lower() == name:
            return canon
    return token


def normalize_argv(argv, option_strings):
    """Canonicalize every flag token in argv (values untouched)."""
    return [normalize_flag_token(a, option_strings) for a in argv]


def main(argv=None):
    parser = argparse.ArgumentParser(description="File Organizer v2")
    parser.add_argument("-R", "--REAL", action="store_true", help="Production mode (default: test/dry-run)")
    parser.add_argument("--scan-once", action="store_true", help="Run one cycle then exit")
    parser.add_argument("--sync-only", action="store_true", help="Only sync folders")
    parser.add_argument("--dedupe-only", action="store_true", help="Only run deduplication")
    parser.add_argument("--git", "--git-preview", dest="git",
                        action="store_true",
                        help="Show which folders would get git init — "
                             "'organize git-real' actually runs it")
    parser.add_argument("--cleanup", action="store_true", help="Clear broken shortcuts out of the organized folder")
    parser.add_argument("--rename", "--rename-by-content", "--collapse-renames",
                        dest="rename", action="store_true",
                        help="Plan content-based renames and '(1)'/copy-name "
                             "cleanups — 'organize rename-real' applies")
    parser.add_argument("--route", action="store_true",
                        help="Route files into your category folders "
                             "(politics, development, pictures, videos, "
                             "music, documents, misc) by name AND content "
                             "(dry-run unless --REAL)")
    parser.add_argument("--route-status", action="store_true",
                        help="Show what the router has decided so far")
    parser.add_argument("--route-undo", nargs="?", const=0, type=int,
                        default=None, metavar="N",
                        help="Undo the last N router moves (all if no N); "
                             "moves files back only with --REAL")
    parser.add_argument("--misc-sweep", action="store_true",
                        help="Sweep loose files into the router.misc_folders "
                             "configured in config.yaml — plan unless --REAL")
    parser.add_argument("--tidy", action="store_true",
                        help="One-command tidy: content-based names, year-sort, "
                             "folder tidy, and misc sweep — plan unless --REAL")
    parser.add_argument("--config", type=str, default="config.yaml", help="Config file path")
    parser.add_argument("-v", "--verbose", action="store_true", help="Verbose logging")
    # Flags are case-insensitive and dashes are optional (real/-real/
    # -REAL/--REAL all work); normalize before argparse sees them.
    option_strings = [
        opt for action in parser._actions for opt in action.option_strings
    ]
    if argv is not None:
        argv = normalize_argv(list(argv), option_strings)
    args = parser.parse_args(argv)

    # Running `python -m file_organizer` from src/ should still find the
    # live config.yaml at the project root (next to organize).
    if args.config == "config.yaml" and not os.path.exists("config.yaml"):
        root_cfg = find_project_root() / "config.yaml"
        if root_cfg.exists():
            args.config = str(root_cfg)

    setup_logging(args.verbose, args.config)
    real_mode = args.REAL

    # Load config
    config_path = Path(args.config)
    if not config_path.exists():
        logger.info("No config.yaml found. Creating starter config...")
        Config.create_starter(config_path)
        logger.info("Created %s — please edit it and run again.", config_path)
        # First-run UX (item 9): tell the user whether the template paths
        # will work and exactly how to finish editing.
        report_first_run(str(config_path))
        # Item 15: create the organized folder up front so the user can see
        # where the soft links will live.
        default_out = find_project_root() / "organized"
        default_out.mkdir(parents=True, exist_ok=True)
        logger.info("Organized folder (where soft links will go): %s", default_out)
        return

    try:
        config = Config(config_path)
    except (ConfigError, yaml.YAMLError) as e:
        # YAML syntax errors used to crash with a traceback (only
        # ConfigError was caught) — both cases now point at the guided
        # editor that fixes the file for the user.
        print(
            f"\nERROR: {e}\n"
            "\nRun './organize config' to fix it — a guided editor that\n"
            "changes config.yaml section by section for you. (Or open the\n"
            "file in TextEdit (Mac), Notepad (Windows) or nano (Termux),\n"
            "fix the problem above, then run again.)\n",
            file=sys.stderr,
        )
        sys.exit(1)
    if config.outdated:
        print(
            "\nERROR: config.yaml is out of date.\n"
            f"\n  config_version: {config.config_version} — "
            f"this organize expects {CONFIG_VERSION}",
            file=sys.stderr,
        )
        for section in config.outdated_sections:
            print(f"  missing section: '{section}'", file=sys.stderr)
        print(
            "\nAdd the missing section(s) to config.yaml — copy them "
            "from\nconfig_template.yaml (for example the 'tidy:' section "
            "with its\nexclude_folders list) and set 'config_version: 1' "
            "at the top of\nconfig.yaml.\n"
            "\nExiting without changing anything.\n",
            file=sys.stderr,
        )
        sys.exit(1)
    logger.info("Loaded config from %s", config_path)

    # Item 15: the organized folder (replacement for ~/organized) lives
    # inside the file_organizer folder by default. Create it up front so
    # it is always visible, even in dry-run mode.
    out_dir = ensure_output_dir(config)
    logger.info("Organized folder: %s", out_dir)

    if args.route_status:
        import json as _json
        from file_organizer.router import Router
        router = Router(config)
        print("=== Router status ===")
        print(_json.dumps(router.status(), indent=2))
        if not router.enabled:
            print("\nFile routing is turned off (router.enabled: false in "
                  "config.yaml).\n"
                  "Run './organize config' or set 'enabled: true' to turn "
                  "it on —\nuntil then the plan above is empty.")
        return

    if args.route_undo is not None:
        from file_organizer.router import Router
        router = Router(config)
        if not real_mode:
            print("route-undo puts files back where they came from — run "
                  "'./organize route-undo' (it always applies).")
            return
        undone = router.undo(count=args.route_undo or None)
        if undone:
            print(f"Put {len(undone)} file(s) back where they came from:")
            for line in undone:
                print("  " + line)
        else:
            print("Nothing to put back — there are no applied router "
                  "moves to undo.")
        return

    if args.route:
        from file_organizer.router import Router
        router = Router(config)
        if not router.enabled:
            print(
                "\nFile routing is turned off.\n"
                "\n"
                "Routing moves files out of your unsorted folder into "
                "their homes\n"
                "(whatever categories you set in router.target_folders — "
                "documents,\n"
                "pictures, music, development, misc by default), so it "
                "stays off\n"
                "until you turn it on.\n"
                "\n"
                "To turn it on:\n"
                "  • run './organize config', or\n"
                "  • edit config.yaml — under 'router:' set 'enabled: "
                "true'\n"
                "    (and check route_roots, watch_folders and "
                "target_folders).\n"
                "\n"
                "'route' only ever plans — it never moves files. "
                "'route-real'\n"
                "moves them; 'route-undo' puts them back.\n"
            )
            return
        roots_desc = ", ".join(str(r) for r in router.route_roots) or "?"
        print("=== Routing plan — nothing moves yet ===" if not real_mode
              else "=== Routing — moving files ===")
        print(f"Sweeping: {roots_desc}")
        stats = router.run(apply=real_mode)
        new_decisions = sum(v for v in stats["by_category"].values())
        if new_decisions:
            cats = ", ".join(
                f"{v} {k.replace('_', ' ')}" for k, v
                in stats["by_category"].items() if v)
            print(f"Decided {new_decisions}: {cats}")
        else:
            print("No new decisions — every file already has one "
                  "(see './organize route-status').")
        print(f"AI help: read the text in {stats['ocr_used']} file(s); "
              f"DeepSeek made {stats['deepseek_calls']} call(s)")
        if stats["copies_found"] and not real_mode:
            print(f"Would remove {stats['copies_found']} duplicate "
                  f"download copies (foo_1 / foo (1) style).")
        if not real_mode:
            entries = [
                e for e in router.state["entries"].values()
                if e.get("status") == "pending" and not e.get("applied")
            ]
            if entries:
                print(f"\nWould move {len(entries)} file(s):")
                for e in sorted(entries, key=lambda e: (
                        e.get("category", ""), e.get("name", "")))[:200]:
                    dest = router.dest_for(e)
                    print(f"  {Path(e['origin']).name} -> {dest}")
                if len(entries) > 200:
                    print(f"  … and {len(entries) - 200} more")
            else:
                print("\nNothing left to plan — every scanned file is "
                      "already decided.")
            print("\nNothing was moved — this is just a plan.")
            print("Review it with './organize route-status', then run")
            print("'./organize route-real' to move the files for real.")
        else:
            print(f"\nDone — moved {stats['moved']} file(s).")
            if stats["copies_deleted"]:
                print(f"Removed {stats['copies_deleted']} duplicate "
                      f"download copies (foo_1 / foo (1) style).")
            if stats["duplicates"]:
                print(f"{stats['duplicates']} were already at their "
                      f"destination (kept).")
            if stats["collisions"]:
                print(f"{stats['collisions']} left alone — a different "
                      f"file with the same name is already there.")
            if stats["errors"]:
                print(f"{stats['errors']} could not be moved — see the log "
                      f"lines above (e.g. disk full or permissions).")
            print("Changed your mind? './organize route-undo' puts the "
                  "last moves back.")
        return

    if args.rename:
        from file_organizer.router import Router
        from file_organizer.rename_family import (
            collapse_in_tree, format_actions, apply_collapse,
        )
        router = Router(config)
        roots_desc = ", ".join(
            str(r) for r in router.rename_folders) or "?"
        print("=== Rename plan — nothing changed yet ==="
              if not real_mode
              else "=== Rename — applying ===")

        print(f"\n[1/2] Content-based names, sweeping: {roots_desc}")
        stats = router.rename_pass(apply=real_mode)
        print(f"  Scanned {stats['scanned']} file(s); "
              f"{stats['eligible']} had machine-made names; "
              f"read the text in {stats['ocr_used']} of them.")
        if stats["renames"]:
            verb = "Renamed" if real_mode else "Would rename"
            print(f"  {verb} {len(stats['renames'])} file(s):")
            for line in stats["renames"][:200]:
                print(f"    {line}")
            if len(stats["renames"]) > 200:
                print(f"    … and {len(stats['renames']) - 200} more")
        else:
            print("  No content renames — nothing matched the generic "
                  "name patterns or no readable text was found.")

        print("\n[2/2] '(1)' / 'foo 1.png' copy-name cleanup:")
        actions = []
        for folder in _collapse_folders(config):
            root = Path(folder)
            if not root.exists():
                logger.warning("Collapse: skipping missing folder %s", root)
                continue
            actions.extend(collapse_in_tree(root))
        summary = format_actions(actions)
        if summary.strip():
            print("  " + summary.replace("\n", "\n  ").rstrip())
        else:
            print("  (none — no 'foo (1).png' families or copy-name "
                  "clutter found)")
        if real_mode:
            applied = apply_collapse(actions, dry_run=False)
            print(f"  Applied: {applied}")
        else:
            print("\nNothing was changed — this is just a plan.")
            print("Run './organize rename-real' to apply everything.")
        return

    if args.misc_sweep:
        from file_organizer.router import Router
        router = Router(config)
        desc = ", ".join(str(m["folder"]) for m in router.misc_folders)
        print("=== Misc-folder sweep plan — nothing moved yet ==="
              if not real_mode
              else "=== Misc-folder sweep — applying ===")
        if desc:
            print(f"Misc folders: {desc}")
        else:
            print("Misc folders: (none configured — see "
                  "router.misc_folders in config.yaml)")
        stats = router.misc_pass(apply=real_mode)
        print(f"Scanned {stats['scanned']} loose file(s); "
              f"{stats['eligible']} will be handled.")
        if stats["moves"]:
            verb = "Moved" if real_mode else "Would move"
            print(f"\n{verb} {len(stats['moves'])} file(s):")
            for line in stats["moves"][:200]:
                print(f"  {line}")
            if len(stats["moves"]) > 200:
                print(f"  … and {len(stats['moves']) - 200} more")
        else:
            print("\nNo moves planned — nothing matched the misc "
                  "folders' kinds or patterns.")
        if stats["kept_home"] or stats["left_for_router"]:
            print(f"\nLeft alone: {stats['kept_home']} already at their "
                  f"router home; {stats['left_for_router']} still with "
                  "the router.")
            for line in stats["skips"][:20]:
                print(f"  {line}")
            if len(stats["skips"]) > 20:
                print(f"  … and {len(stats['skips']) - 20} more")
        if not real_mode:
            print("\nNothing was moved — this is just a plan.")
            print("Run './organize misc-sweep-real' to apply.")
        return

    if args.tidy:
        from file_organizer.router import Router
        from file_organizer.tidy import tidy_folders
        from file_organizer.sync_engine import SyncEngine
        router = Router(config)
        print("=== Tidy plan — nothing changed yet ===" if not real_mode
              else "=== Tidy — applying ===")

        print("\n[1/5] Give machine-named images proper names:")
        r = router.rename_pass(apply=real_mode)
        print(f"  scanned {r['scanned']}, eligible {r['eligible']}, "
              f"renames planned {len(r['renames'])}")
        for line in r["renames"][:40]:
            print(f"    {line}")
        if len(r["renames"]) > 40:
            print(f"    … and {len(r['renames']) - 40} more")

        print("\n[2/5] Sort dated files into year subfolders:")
        y = router.year_pass(apply=real_mode)
        print(f"  scanned {y['scanned']}, moves planned {len(y['moves'])}")
        for line in y["moves"][:40]:
            print(f"    {line}")
        if len(y["moves"]) > 40:
            print(f"    … and {len(y['moves']) - 40} more")

        music_root = Path(
            config._resolve_path("MAIN_DRIVE/Music")).expanduser()
        print("\n[3/5] Tidy folders:")
        tidy_roots = router.tidy_roots()
        print(f"  roots: {', '.join(str(r) for r in tidy_roots)}")
        if router.tidy_excludes:
            print(f"  excluded: "
                  f"{', '.join(str(e) for e in router.tidy_excludes)}")
        m = tidy_folders(tidy_roots, excludes=router.tidy_excludes,
                         apply=real_mode)
        for key, label in (
            ("merged", "merges"), ("renamed_dirs", "folder renames"),
            ("flattened", "flattens"), ("removed_dirs", "empty folders"),
            ("file_renames", "file renames"), ("file_moves", "file moves"),
            ("dupes_deleted", "duplicate files"),
        ):
            lst = m[key]
            print(f"  {label}: {len(lst)}")
            for line in lst[:25]:
                print(f"    {line}")
            if len(lst) > 25:
                print(f"    … and {len(lst) - 25} more")
        if m["errors"]:
            print(f"  errors: {m['errors']}")

        print("\n[4/5] Sweep loose files into the misc folders:")
        ms = router.misc_pass(apply=real_mode)
        print(f"  scanned {ms['scanned']}, moves planned "
              f"{len(ms['moves'])}")
        for line in ms["moves"][:40]:
            print(f"    {line}")
        if len(ms["moves"]) > 40:
            print(f"    … and {len(ms['moves']) - 40} more")
        if ms["kept_home"] or ms["left_for_router"]:
            print(f"    left alone: {ms['kept_home']} already at their "
                  f"router home; {ms['left_for_router']} still with the "
                  "router")

        proton_music = Path(
            config._resolve_path("PROTON_DRIVE/Music")).expanduser()
        print("\n[5/5] Sync: ~/Music -> Proton Drive Music (mirror)")
        if real_mode:
            se = SyncEngine(config)
            run_lock = RunLock(config)
            if not run_lock.acquire():
                print("  another organizer is running on another "
                      "computer — skipping the sync step (see the log)")
                return
            try:
                ok = se.sync_one_way(music_root, proton_music, delete=True)
                print("  sync " + ("OK" if ok else "FAILED — see log"))
            finally:
                run_lock.release()
        else:
            print("  (would mirror ~/Music to Proton Drive, deleting "
                  "Proton-only files)")

        if not real_mode:
            print("\nNothing was changed — this is just a plan.")
            print("Run './organize tidy-real' to apply everything.")
        return

    if args.sync_only and real_mode:
        sync_engine = SyncEngine(config)
        run_lock = RunLock(config)
        if not run_lock.acquire():
            print("organize is already running (here or on another "
                  "computer) — skipping this sync. It will happen on "
                  "the next run.")
            return
        try:
            sync_engine.run_all_sync_pairs()
        finally:
            run_lock.release()
        return

    if args.dedupe_only and real_mode:
        dedup = DedupEngine(config)
        run_lock = RunLock(config)
        if not run_lock.acquire():
            print("organize is already running (here or on another "
                  "computer) — skipping this dedupe. It will happen on "
                  "the next run.")
            return
        try:
            dedup.run(dry_run=False)
        finally:
            run_lock.release()
        return

    if args.cleanup and real_mode:
        organizer = Organizer(config)
        output_base = organizer.output_base
        removed = 0
        for link_path in output_base.rglob("*"):
            if not link_path.is_symlink():
                continue
            try:
                target = link_path.resolve()
            except OSError:
                # Broken symlink
                link_path.unlink(missing_ok=True)
                logger.info("Removed broken shortcut: %s", link_path)
                removed += 1
                continue
            if not target.exists():
                link_path.unlink(missing_ok=True)
                logger.info("Removed shortcut (its target is gone): %s -> %s", link_path, target)
                removed += 1
        # Remove empty directories
        for dirpath in sorted(output_base.rglob("*"), key=lambda p: -len(str(p))):
            if dirpath.is_dir() and not any(dirpath.iterdir()):
                try:
                    dirpath.rmdir()
                    logger.info("Removed empty directory: %s", dirpath)
                except OSError:
                    pass
        logger.info("Cleanup done: removed %d broken shortcuts.", removed)
        return

    if args.git:
        auto_git = AutoGit(config)
        if real_mode:
            if not auto_git.enabled:
                print("Auto-git is disabled in config. Nothing to do.")
                print("To switch it on: set auto_git: true in config.yaml "
                      "(or run './organize config').")
            else:
                print(f"Running auto-git on: "
                      f"{', '.join(auto_git._auto_git_folders)}")
                summary = auto_git.scan_and_init()
                print(f"Scanned: {summary['scanned']}, Initialized: "
                      f"{summary['initialized']}, "
                      f"Skipped: {summary['skipped']}")
                print("Check %s for details."
                      % resolve_log_path(args.config))
            return
        result = auto_git.preview()
        if not result["enabled"]:
            print(result["message"])
            print("To switch it on: set auto_git: true in config.yaml "
                  "(or run './organize config').")
        else:
            print(f"Auto-git is enabled. Scanning: "
                  f"{', '.join(result['auto_git_folders'])}")
            print(f"Folders that would get 'git init': "
                  f"{result['candidate_count']}")
            print()
            for c in result["candidates"]:
                print(f"  {c['path']}")
                print(f"    Reason: {c['reason']}")
            if result["candidate_count"] == 0:
                print("  (none — all folders already have .git "
                      "or don't qualify)")
            print()
            print("No changes made — run './organize git-real' to apply.")
        return

    # Daemon mode
    if real_mode and not args.scan_once:
        from file_organizer.single_instance import (
            acquire, release, read_holder,
        )
        pid_path = str(
            config.data.get("pid_path") or "/tmp/file_organizer.pid"
        )
        lock = acquire(pid_path)
        if lock is None:
            holder = read_holder(pid_path)
            msg = (
                "organize is already running — "
                "'./organize stop' stops it. Only one organizer may run "
                "at a time."
            )
            print(msg)
            logger.warning(msg)
            return
        logger.info("Now working in the background "
                    "(Ctrl+C to stop, or './organize stop')")
        interval = config.raw_config.get("scan_interval", 3600)
        backoff_factor = int(config.raw_config.get("idle_backoff_factor", 2) or 2)
        backoff_max = int(
            config.raw_config.get("idle_backoff_max_multiplier", 8) or 8
        )
        idle_streak = 0

        def _sigterm(_signum, _frame):
            # './organize stop' sends SIGTERM — treat it like Ctrl+C so
            # the finally block releases the lock and removes the pid
            # file instead of leaving a stale one behind.
            raise KeyboardInterrupt

        previous = signal.signal(signal.SIGTERM, _sigterm)
        try:
            while True:
                # Cross-device run lock: only ONE organizer may touch the
                # shared cloud drive at a time, whatever computer it runs
                # on. The second machine backs out of its whole cycle and
                # retries on a later loop.
                run_lock = RunLock(config)
                if not run_lock.acquire():
                    time.sleep(min(interval, 600) if interval > 0 else 60)
                    continue
                try:
                    # Run the cycle, then wait for the background sync so
                    # two rsyncs never overlap (cloud drives dislike that)
                    # and the action counts are complete.
                    actions, sync_thread = run_full_cycle(
                        config, dry_run=False)
                    if sync_thread is not None:
                        sync_thread.join(timeout=max(interval, 60))
                    # Classify anything new in the router watch folders.
                    _router_watch_pass(config, apply=True)
                    total = sum(actions.values())
                    if total == 0:
                        idle_streak += 1
                    else:
                        idle_streak = 0
                    sleep_for = compute_idle_sleep(
                        interval, backoff_factor, backoff_max, idle_streak
                    )
                    logger.info(
                        "Cycle actions: %s. Sleeping %ds (idle streak %d).",
                        actions, sleep_for, idle_streak,
                    )
                finally:
                    run_lock.release()
                time.sleep(sleep_for)
        except KeyboardInterrupt:
            logger.info("Program stopped.")
        finally:
            signal.signal(signal.SIGTERM, previous)
            release(lock, pid_path)
        return

    # One-shot cycle
    if real_mode:
        # A production run while the daemon is running would double up on
        # syncs (the daemon holds the single-instance lock). Refuse — the
        # user asked for it: 'organize stop' first.
        from file_organizer.single_instance import read_holder
        pid_path = str(
            config.data.get("pid_path") or "/tmp/file_organizer.pid"
        )
        holder = read_holder(pid_path)
        if holder:
            msg = (
                f"A file_organizer daemon is already running (PID {holder}) "
                "— './organize stop' stops it. Only one organizer may run "
                "at a time."
            )
            print(msg)
            logger.warning(msg)
            return
    try:
        # Cross-device run lock: back out when another computer's
        # organizer is mid-run. Test/dry-run reads but writes nothing,
        # so it proceeds without the lock.
        run_lock = RunLock(config)
        if real_mode and not run_lock.acquire():
            print(
                "organize is already running (here or on another "
                "computer) — backing out of this run so two copies "
                "never touch the cloud drive at once. The next "
                "scheduled run will retry."
            )
            return
        try:
            _, sync_thread = run_full_cycle(config, dry_run=not real_mode)
            # The folder sync runs in a background daemon thread; a one-shot
            # run must wait for it or the process exit kills the rsyncs
            # mid-transfer (cloud drives dislike that, and the sync would
            # silently never finish).
            if sync_thread is not None:
                sync_thread.join()
            # Classify anything new in the router watch folders (production
            # one-shots move files; test mode only plans).
            _router_watch_pass(config, apply=real_mode)
        finally:
            run_lock.release()
    except KeyboardInterrupt:
        logger.info("Interrupted by user. Exiting.")
        return

if __name__ == "__main__":
    main()
