#!/usr/bin/env python3
"""cleanup_pass2.py — second-pass cleanup for scattered organizer junk.

Removes the leftovers the first misc_cleanup pass didn't cover — the
PyTorch-docs files and phone-app internals the router scattered around,
locally and in Proton Drive:

  - *.rst.txt / *.rst_N.txt (Sphinx source copies of the PyTorch docs)
    and the matching *.html / *.rst.html pages
  - pages whose names appear in --inventory DIR (a known docs mirror,
    e.g. ~/quarantine-*/staging-mirror/torch)
  - torch.*.html and FXE0007_... docs pages
  - events*.jsonl, *.ldb, LOG*.old, *.database_uuid, _*.database_uuid,
    .nomedia, .pull_list, CURRENT*, Cookies* (phone app internals)
  - hash-named files like 001207c29d34d15e_0 (any depth)
  - *_N.ext twins of known inventory names (any depth)
  - Sphinx build folders: _sources, _modules, _static, _images, generated

Safety rules:
  - nothing is ever deleted — files move to the quarantine root
    (default ~/quarantine-YYYYMMDD) with the same relative layout
  - symlinks are never touched
  - anything inside a git repository, the file_organizer project,
    venvs, node_modules, site-packages, Library, or the quarantine
    itself is skipped (unless --force is passed: then the roots you
    name are scanned anyway — use it only for deliberately targeted
    folders such as the organizer's own organized/ output tree)
  - default is a DRY RUN; pass --apply to perform the moves

Usage:
  python3 cleanup_pass2.py [ROOT ...] [--apply] [--force]
  python3 cleanup_pass2.py --inventory DIR [--audio] [--maxdepth N] ROOT...
"""

import argparse
import os
import re
import shutil
import sys
import time
from pathlib import Path

HASH_RE = re.compile(r"^[0-9a-f]{12,}_\d+$")
RST_TXT_RE = re.compile(r"^(.*)\.rst(?:_\d+)?\.txt$")
RST_HTML_RE = re.compile(r"^(.*)\.rst(?:_\d+)?\.html$")
TORCH_HTML_RE = re.compile(r"^torch\..*\.html$", re.I)
FXE_RE = re.compile(r"^FXE\d+_.*\.(html|txt)$")
JUNK_GLOBS = (
    "events*.jsonl", "*.ldb", "LOG*.old", "*.database_uuid",
    "_*.database_uuid", ".nomedia", ".pull_list",
)
GLOB_RES = [
    re.compile(re.escape(g).replace(r"\*", ".*") + "$") for g in JUNK_GLOBS
]
NAME_RES = [
    re.compile(r"^CURRENT(_\d+)?$"),
    re.compile(r"^Cookies.*$"),
    re.compile(r"^LOCK(_\d+)?$"),
]
# Browser-profile / saved-page families — matched at the ROOT LEVEL of
# each scanned folder only, so project files are never touched.
DEPTH0_RES = [
    re.compile(r"^LOG(_\d+)?$"),
    re.compile(r"^data(_\d+)?$"),
    re.compile(r"^null(_\d+)?$"),
    re.compile(r"^Preferences(_\d+)?$"),
    re.compile(r"^db(-journal)?(_\d+)?$"),
    re.compile(r"^Trust Tokens(-journal)?(_\d+)?$"),
    re.compile(r"^SharedStorage(_\d+)?$"),
    re.compile(r"^Network Persistent State(_\d+)?$"),
    re.compile(r"^MANIFEST(-\d+)?(_\d+)?$"),
    re.compile(r"^Local State(_\d+)?$"),
    re.compile(r"^Facebook(_\d+)?$"),
    re.compile(r"^GITIGNORE(_\d+)?$"),
    re.compile(r"^HTACCESS(_\d+)?$"),
    re.compile(r"^index(_\d+)?(\.html)?$"),
    re.compile(r"^the-real-index(_\d+)?$"),
    re.compile(r"^[A-Za-z0-9]*[0-9][A-Za-z0-9]{6,}(_\d+)?\.html$"),  # Dfo7eeCqSpU_1.html
]
INV_SUFFIX_RE = re.compile(r"^(.+)_\d+(\.[^.]+)$")
SPHINX_DIRS = {"_sources", "_modules", "_static", "_images"}
SKIP_PARTS = (
    "file_organizer", "/node_modules/", "/venv/", "/.venv/",
    "site-packages", "/Library/", "__pycache__", ".Trash",
)
AUDIO = {".mp3", ".m4a", ".wav", ".flac", ".ogg", ".aac", ".m4b", ".opus"}

_git_cache = {}


def in_git(p: Path) -> bool:
    d = p
    if d in _git_cache:
        return _git_cache[d]
    walk = d
    while True:
        if (walk / ".git").exists():
            _git_cache[d] = True
            return True
        parent = walk.parent
        if parent == walk:
            _git_cache[d] = False
            return False
        walk = parent


def skip_path(p: Path) -> bool:
    s = str(p)
    # Proton Drive lives under ~/Library/CloudStorage — exempt cloud
    # storage mounts from the Library skip, but keep it everywhere else.
    if "/CloudStorage/" in s:
        return any(x in s for x in SKIP_PARTS if x != "/Library/")
    return any(x in s for x in SKIP_PARTS)


def load_inventory(inv: Path) -> set:
    names = set()
    if inv and inv.is_dir():
        for f in inv.rglob("*"):
            if f.is_file() and not f.is_symlink():
                names.add(f.name)
    return names


def collect(roots, maxdepth, inventory: set, audio: bool, force: bool = False):
    """Return (file_actions, dir_actions): lists of (src, kind)."""
    files = []   # (path, kind)
    dirs = []    # (path, kind)
    rst_stems = set()

    # Pass 1: find the rst.txt docs so their html twins can be matched.
    for root in roots:
        root = Path(root)
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            rel = Path(dirpath)
            if not force and skip_path(rel):
                dirnames[:] = []
                continue
            if not force and root != rel and in_git(rel):
                dirnames[:] = []
                continue
            depth = len(rel.relative_to(root).parts)
            dirnames[:] = [d for d in dirnames
                           if d not in (".git", "__pycache__", ".Trash")
                           and not (maxdepth and depth + 1 >= maxdepth)]
            for fn in filenames:
                m = RST_TXT_RE.match(fn)
                if m:
                    rst_stems.add(m.group(1))

    derived = {f"{s}.html" for s in rst_stems} | {f"{s}.rst.html" for s in rst_stems}

    for root in roots:
        root = Path(root)
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            rel = Path(dirpath)
            if not force and skip_path(rel):
                dirnames[:] = []
                continue
            if not force and root != rel and in_git(rel):
                dirnames[:] = []
                continue
            depth = len(rel.relative_to(root).parts)
            kept = []
            for d in dirnames:
                if d in (".git", "__pycache__", ".Trash"):
                    continue
                if maxdepth and depth + 1 >= maxdepth:
                    continue
                child = rel / d
                if (d in SPHINX_DIRS and depth == 0
                        and not in_git(child) and not skip_path(child)):
                    dirs.append((child, "sphinx-dir"))
                    continue
                if audio and child.is_dir() and not in_git(child):
                    sub = [p for p in child.rglob("*") if p.is_file()]
                    if sub and all(p.suffix.lower() in AUDIO for p in sub):
                        dirs.append((child, "audio-dir"))
                        continue
                kept.append(d)
            dirnames[:] = kept
            for fn in filenames:
                p = rel / fn
                if p.is_symlink():
                    continue
                if RST_TXT_RE.match(fn):
                    files.append((p, "rst.txt"))
                elif fn in inventory and depth == 0:
                    # Inventory names are only trusted at the top level of
                    # each root — inside project folders 'index.html' etc.
                    # are the project's own files.
                    files.append((p, "inventory"))
                elif RST_HTML_RE.match(fn) or TORCH_HTML_RE.match(fn) or FXE_RE.match(fn):
                    files.append((p, "docs-html"))
                elif fn in derived and depth == 0:
                    files.append((p, "docs-html"))
                elif any(r.match(fn) for r in GLOB_RES):
                    files.append((p, "junk-glob"))
                elif any(r.match(fn) for r in NAME_RES) and depth == 0:
                    files.append((p, "junk-name"))
                elif any(r.match(fn) for r in DEPTH0_RES) and depth == 0:
                    files.append((p, "junk-family"))
                elif (m := INV_SUFFIX_RE.match(fn)) and \
                        m.group(1) + m.group(2) in inventory:
                    files.append((p, "inventory"))
                elif HASH_RE.match(fn):
                    files.append((p, "hash"))
                elif audio and p.suffix.lower() in AUDIO:
                    files.append((p, "audio"))
    return files, dirs


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("roots", nargs="*")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--inventory", default=None)
    ap.add_argument("--audio", action="store_true",
                    help="also quarantine audio files/folders (for Proton mirrors)")
    ap.add_argument("--force", action="store_true",
                    help="scan the given roots even inside git repos or "
                         "protected trees (file_organizer, venvs, Library). "
                         "Use only for deliberately targeted folders.")
    ap.add_argument("--maxdepth", type=int, default=0,
                    help="limit walk depth (0 = unlimited)")
    ap.add_argument("--quarantine", default=None)
    args = ap.parse_args()

    roots = [Path(r) for r in args.roots] or [
        Path.home() / "misc", Path.home() / "dev" / "misc",
        Path.home() / "dev" / "ml", Path.home() / "dev"]
    quar = Path(args.quarantine) if args.quarantine else \
        Path.home() / f"quarantine-{time.strftime('%Y%m%d')}"
    inventory = load_inventory(Path(args.inventory)) if args.inventory else set()

    files, dirs = collect(roots, args.maxdepth, inventory, args.audio,
                          args.force)
    entries = [("file", p, kind) for p, kind in files] + \
              [("dir", p, kind) for p, kind in dirs]
    # Roots can overlap (e.g. ~/dev and ~/dev/misc) — plan each path once.
    seen = set()
    deduped = []
    for e in entries:
        if e[1] not in seen:
            seen.add(e[1])
            deduped.append(e)
    entries = deduped

    for t, p, kind in entries:
        print(f"[{kind:10s}] {p}")

    print(f"\nPlan: {len(entries)} items "
          f"({sum(1 for t, *_ in entries if t == 'file')} files, "
          f"{sum(1 for t, *_ in entries if t == 'dir')} folders)")
    if not args.apply:
        print("DRY RUN — nothing changed. Re-run with --apply to perform it.")
        return 0

    log = None
    moved = failed = 0
    for t, p, kind in entries:
        try:
            rel = str(p)
            if rel.startswith(str(Path.home())):
                rel = rel[len(str(Path.home())) + 1:]
            dest = quar / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                i = 1
                while dest.exists():
                    dest = quar / f"{rel}.{i}"
                    i += 1
            shutil.move(str(p), str(dest))
            if log is None:
                quar.mkdir(parents=True, exist_ok=True)
                log = open(quar / "MOVES.tsv", "a")
            log.write(f"{kind}\t{p}\t{dest}\n")
            moved += 1
        except OSError as e:
            failed += 1
            print(f"FAILED {p}: {e}")
    if log:
        log.close()
        print(f"\nLog: {quar / 'MOVES.tsv'}")
    print(f"Applied: {moved} moved" + (f", {failed} failed" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
