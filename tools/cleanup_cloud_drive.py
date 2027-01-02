#!/usr/bin/env python3
"""cleanup_cloud_drive.py — bulk cleanup for a cloud drive (e.g. Proton Drive) folder.

One self-contained file, Python 3.8+ standard library only. Everything runs
in DRY-RUN mode (reports only) unless --execute is passed. When the root is
a Proton Drive mount, deletions move files to Proton's Trash (recoverable
~30 days); the quota is only freed after you empty Trash on drive.proton.me.

With ONLY a drive argument (no section flags) the full default sweep runs:
dedup + appledouble + metadata junk + numeric media + rst.txt + junk dirs.
--git-dirs and --dirs stay opt-in.

Sections (run in the order given):
  --dedup          keep ONE copy of duplicate files, delete the rest.
                   Duplicate = same file name + same size + same mtime
                   (Proton preserves mtimes), size >= 100 KB. The kept copy
                   is the first path alphabetically; every group is logged.
  --appledouble    delete macOS ._* AppleDouble sidecar files.
  --metadata-junk  delete .DS_Store, .localized, *.log, *.lock, *.swp,
                   *.tmp, *.bak, *~, *.part — never user content.
  --numeric-media  delete images whose whole name is digits (8844.jpg,
                   119.png) — scraped/dataset junk.
  --rst-txt        delete *.rst.txt documentation dumps.
  --junk-dirs      delete node_modules / venv / .venv / __pycache__ dirs.
  --git-dirs       ALSO delete .git dirs (local history is lost — re-clone
                   from the remote instead if you need it).
  --dirs P [P...]  delete the exact paths given, relative to DRIVE when not
                   absolute (e.g. dev/mongodata dev/test).

Usage:
  cleanup_cloud_drive.py DRIVE [sections] [--execute]

Examples:
  # full default sweep, dry-run report only
  cleanup_cloud_drive.py '/Users/janedoe/ProtonDrive'
  # preview selected sections
  cleanup_cloud_drive.py '/Users/janedoe/ProtonDrive' --dedup --appledouble --junk-dirs
  # really delete
  cleanup_cloud_drive.py '/Users/janedoe/ProtonDrive' --dedup --execute
"""

import argparse
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

MIN_DUP_SIZE = 100 * 1024  # 100 KB

METADATA_EXACT = {".DS_Store", ".localized"}
METADATA_SUFFIXES = (".log", ".lock", ".swp", ".tmp", ".bak", ".part")
JUNK_DIRS = {"node_modules", "venv", ".venv", "__pycache__"}
NUMERIC_RE = None  # set lazily (avoid top-level re import cost)


def _numeric_re():
    global NUMERIC_RE
    if NUMERIC_RE is None:
        import re
        NUMERIC_RE = re.compile(r"^\d+\.(?:jpg|jpeg|png)$", re.IGNORECASE)
    return NUMERIC_RE


def inventory(root: str):
    """Fast full listing via `du -a` (bulk attribute fetch — much faster on
    cloud mounts than per-file stat). Returns ({abspath: bytes}, leaf set).
    """
    try:
        out = subprocess.run(
            ["du", "-a", root],
            capture_output=True, text=True, timeout=7200,
            env=dict(os.environ, BLOCKSIZE="512"),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print("inventory failed:", exc, file=sys.stderr)
        sys.exit(2)
    entries = {}
    for line in out.stdout.splitlines():
        try:
            blocks, path = line.split("\t", 1)
            entries[path] = int(blocks) * 512
        except ValueError:
            continue
    paths = sorted(entries)
    leaves = set()
    for i, p in enumerate(paths):
        # a path is a directory iff another entry lives underneath it
        if i + 1 < len(paths) and paths[i + 1].startswith(p + "/"):
            continue
        leaves.add(p)
    return entries, leaves


def do_remove(path, execute, failed):
    """Remove one file or directory. Prints what it does."""
    if not execute:
        return True
    if not os.path.exists(path) and not os.path.islink(path):
        return True  # already gone (e.g. removed with a parent dir)
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        else:
            os.remove(path)
        return True
    except OSError as exc:
        print("  FAILED:", path, "-", exc)
        failed.append(path)
        return False


def section(title, candidates, execute, deleted, failed, log):
    print("\n== %s ==" % title)
    freed = 0
    for path, size in candidates:
        if path in deleted:
            continue
        print("  del %-90s %8.1f MB" % (path, size / 1e6))
        if do_remove(path, execute, failed):
            deleted.add(path)
            freed += size
        if log:
            log.write("%s\t%s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), path))
    print("  -> %d items, %.1f MB" % (
        sum(1 for p, _ in candidates if p in deleted), freed / 1e6))


def collect_dedup(entries, leaves):
    """Yield (path, size) of duplicate copies to delete (keep one per group)."""
    by_name = {}
    for p in leaves:
        size = entries.get(p, 0)
        if size < MIN_DUP_SIZE:
            continue
        by_name.setdefault((os.path.basename(p), size), []).append(p)

    for (name, size), paths in by_name.items():
        if len(paths) < 2:
            continue
        # split by mtime too: same name+size but different mtime are NOT
        # treated as duplicates (conservative)
        groups = {}
        for p in paths:
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            groups.setdefault(int(st.st_mtime), []).append(p)
        for _mtime, group in groups.items():
            if len(group) < 2:
                continue
            group.sort()
            print("\nDUP %s (%d copies, %.1f MB each) — keep:" %
                  (name, len(group), size / 1e6))
            print("    keep %s" % group[0])
            for p in group[1:]:
                yield p, size


def main():
    if len(sys.argv) <= 1:
        print("Give a cloud drive as an argument, "
              "e.g. '/Users/janedoe/ProtonDrive'", file=sys.stderr)
        sys.exit(2)

    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("drive",
                        help="cloud drive folder to clean, "
                             "e.g. '/Users/janedoe/ProtonDrive'")
    parser.add_argument("--dedup", action="store_true")
    parser.add_argument("--appledouble", action="store_true")
    parser.add_argument("--metadata-junk", action="store_true")
    parser.add_argument("--numeric-media", action="store_true")
    parser.add_argument("--rst-txt", action="store_true")
    parser.add_argument("--junk-dirs", action="store_true")
    parser.add_argument("--git-dirs", action="store_true")
    parser.add_argument("--dirs", nargs="*", default=[],
                        help="exact paths to delete (relative to DRIVE)")
    parser.add_argument("--execute", action="store_true",
                        help="actually delete (default is dry-run report)")
    args = parser.parse_args()

    # Resolve symlinks (~/ProtonDrive -> Library/CloudStorage/...) so the
    # inventory walks the real tree instead of the symlink itself.
    root = os.path.abspath(os.path.realpath(args.drive))
    if not os.path.isdir(root):
        print("cloud drive not found:", root, file=sys.stderr)
        sys.exit(2)
    if not any(m in root for m in (
            "CloudStorage", "GoogleDrive", "Google Drive", "Dropbox",
            "OneDrive", "iCloud", "Mobile Documents", "/Volumes/")):
        print("warning: %s does not look like a cloud drive mount — "
              "continuing anyway" % root)
    if not any([args.dedup, args.appledouble, args.metadata_junk,
                args.numeric_media, args.rst_txt, args.junk_dirs,
                args.git_dirs, args.dirs]):
        # No sections given: run the full default sweep (dry-run unless
        # --execute). .git dirs and explicit --dirs stay opt-in.
        args.dedup = True
        args.appledouble = True
        args.metadata_junk = True
        args.numeric_media = True
        args.rst_txt = True
        args.junk_dirs = True

    print("root: %s" % root)
    if args.execute:
        print("mode: EXECUTE — deletions are real")
    else:
        print("mode: DRY-RUN — nothing will be deleted")
        print("       re-run with --execute to actually delete")
    entries, leaves = inventory(root)
    print("inventory: %d entries, %d files" % (len(entries), len(leaves)))

    deleted = set()
    failed = []
    log = None
    if args.execute:
        log_path = os.path.join(os.getcwd(), "cleanup_cloud_drive.deleted.log")
        log = open(log_path, "a", encoding="utf-8")
        print("deletion log: %s" % log_path)

    try:
        if args.dedup:
            cands = list(collect_dedup(entries, leaves))
            section("dedup (keep one copy)", cands, args.execute,
                    deleted, failed, log)

        if args.appledouble:
            cands = [(p, entries[p]) for p in sorted(leaves)
                     if os.path.basename(p).startswith("._")]
            section("AppleDouble ._* files", cands, args.execute,
                    deleted, failed, log)

        if args.metadata_junk:
            cands = []
            for p in sorted(leaves):
                base = os.path.basename(p)
                if base in METADATA_EXACT or base.endswith(METADATA_SUFFIXES) \
                        or base.endswith("~"):
                    cands.append((p, entries[p]))
            section("metadata junk (.DS_Store/.log/.lock/...)", cands,
                    args.execute, deleted, failed, log)

        if args.numeric_media:
            rx = _numeric_re()
            cands = [(p, entries[p]) for p in sorted(leaves)
                     if rx.match(os.path.basename(p))]
            section("numeric-named images (NNNN.jpg/png)", cands,
                    args.execute, deleted, failed, log)

        if args.rst_txt:
            cands = [(p, entries[p]) for p in sorted(leaves)
                     if os.path.basename(p).endswith(".rst.txt")]
            section("*.rst.txt doc dumps", cands, args.execute,
                    deleted, failed, log)

        if args.junk_dirs or args.git_dirs:
            wanted = set()
            if args.junk_dirs:
                wanted |= JUNK_DIRS
            if args.git_dirs:
                wanted.add(".git")
            cands = []
            for p in sorted(entries, reverse=True):  # children before parents
                if p == root:
                    continue
                base = os.path.basename(p.rstrip("/"))
                if base in wanted:
                    cands.append((p, entries.get(p, 0)))
            section("package junk dirs (%s)" % ", ".join(sorted(wanted)),
                    cands, args.execute, deleted, failed, log)

        if args.dirs:
            cands = []
            for d in args.dirs:
                p = d if os.path.isabs(d) else os.path.join(root, d)
                if os.path.lexists(p):
                    size = entries.get(p, 0)
                    cands.append((p, size))
                else:
                    print("  (not found: %s)" % p)
            section("explicit dirs", cands, args.execute,
                    deleted, failed, log)

        total = sum(entries.get(p, 0) for p in deleted)
        print("\n=== summary: %d items, %.2f GB (%s) ===" %
              (len(deleted), total / 1e9,
               "DELETED" if args.execute else "WOULD DELETE (dry-run)"))
        if not args.execute and deleted:
            print("Run python %s --execute to make it delete these items" %
                  " ".join(sys.argv))
        if failed:
            print("%d items FAILED (see above)" % len(failed))
    finally:
        if log:
            log.close()

    print("\nREMINDER: if this is a Proton Drive mount, deleted files sit "
          "in Proton's Trash until you empty it at drive.proton.me -> "
          "Trash -> Empty trash (the quota is only freed then).")


if __name__ == "__main__":
    main()
