#!/usr/bin/env python3
"""fix_edit_conflicts.py — clean up files stamped by the file-organizer router.

The organizer's router renames colliding files to names like:

    session_store (# Edit conflict 2026-12-15 1aYpVGz #).rb
    5397 (# Edit conflict 2026-11-19 iBC5HlV #).jpg

This script finds every file matching that pattern under the given paths
and resolves each one safely:

  1. Stamped file, canonical name is free (e.g. "session_store.rb" does
     not exist)  -> rename the stamped file back to the canonical name.
                    This restores broken references in projects.

  2. Stamped file, canonical name exists, contents byte-identical
                  -> the stamped copy is an exact duplicate: move it to
                    the Trash (~/.Trash).

  3. Can't tell what the file really is (canonical name is taken by
     DIFFERENT content, a case-insensitive clash, several differing
     stamps, or an unparseable double marker)
                  -> rename it to a clean name built from its own marker:
                     "2026-11-19 iBC5HlV.jpg" (date + token + extension).
                    Both files stay; nothing is decided or deleted.

Nothing is ever hard-deleted. By default this is a dry run and prints a
plan; re-run with --apply to perform the actions.

Usage:
  python3 fix_edit_conflicts.py [PATH ...] [--apply] [--report FILE]

Examples:
  python3 fix_edit_conflicts.py ~/dev ~/misc
  python3 fix_edit_conflicts.py ~/dev ~/misc --apply --report conflicts.tsv

Exit codes: 0 = nothing needs manual review, 3 = some files were given
fallback names and may need a manual look.
"""

import argparse
import os
import re
import shutil
import sys
from pathlib import Path

# Anchored: the whole filename is "stem (# Edit conflict date token #)ext".
MARKER = re.compile(
    r"^(?P<stem>.*?) \(# Edit conflict \d{4}-\d{2}-\d{2} [A-Za-z0-9]{6,12} #\)"
    r"(?P<ext>\.[^.]*)?$"
)

# Unanchored: pull the last (date, token) out of any weird multi-marker name.
MARKER_FRAG = re.compile(
    r"\(# Edit conflict (\d{4}-\d{2}-\d{2}) ([A-Za-z0-9]{6,12}) #\)"
)

TRASH = Path.home() / ".Trash"
SKIP_DIRS = {".Trash", ".git", "__pycache__"}


def canonical_of(name: str):
    """Return the canonical name for a stamped name, or None if unresolvable."""
    m = MARKER.match(name)
    if not m:
        return None
    canon = m.group("stem") + (m.group("ext") or "")
    if MARKER.match(canon):  # still stamped (double marker) — leave alone
        return None
    return canon


def fallback_of(name: str):
    """Return a clean 'YYYY-MM-DD token.ext' name from the file's own marker."""
    frags = MARKER_FRAG.findall(name)
    if not frags:
        return None
    date, token = frags[-1]
    ext = Path(name).suffix
    return f"{date} {token}{ext}"


def files_equal(a: Path, b: Path, chunk: int = 1 << 20) -> bool:
    try:
        if a.stat().st_size != b.stat().st_size:
            return False
        with open(a, "rb") as fa, open(b, "rb") as fb:
            while True:
                ba, bb = fa.read(chunk), fb.read(chunk)
                if ba != bb:
                    return False
                if not ba:
                    return True
    except OSError:
        return False
    return False


def find_stamped(paths):
    for root in paths:
        root = Path(root)
        if root.is_file():
            if MARKER.match(root.name):
                yield root
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            dp = Path(dirpath)
            for fn in filenames:
                if MARKER.match(fn):
                    yield dp / fn


def unique_trash_dest(name: str) -> Path:
    dest = TRASH / name
    i = 1
    while dest.exists():
        dest = TRASH / f"{name}.fixconf{i}"
        i += 1
    return dest


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("paths", nargs="*", default=["."], help="files or folders to scan")
    ap.add_argument("--apply", action="store_true",
                    help="perform the fixes (default: dry run only)")
    ap.add_argument("--report", metavar="FILE",
                    help="write a tab-separated report of every decision")
    args = ap.parse_args()

    # Group stamped files by (directory, canonical name).
    groups = {}
    unparseable = []
    for p in find_stamped(args.paths):
        canon_name = canonical_of(p.name)
        if canon_name is None:
            unparseable.append(p)  # double marker etc. — fallback naming
            continue
        groups.setdefault((p.parent, canon_name), []).append(p)

    rows = []          # (action, path, target_name, detail)
    need_review = 0

    for p in unparseable:
        fb = fallback_of(p.name) or p.name
        rows.append(("FALLBACK", p, fb, "unparseable marker — clean name only"))
        need_review += 1

    for (parent, canon_name), stamped in sorted(groups.items()):
        canon = parent / canon_name
        if canon.exists():
            for p in stamped:
                if files_equal(p, canon):
                    rows.append(("DUP", p, canon_name, "byte-identical to canonical"))
                else:
                    fb = fallback_of(p.name) or canon_name
                    rows.append(("FALLBACK", p, fb,
                                 "content differs from canonical — keep both"))
                    need_review += 1
        else:
            # Canonical free. Check for a case-insensitive clash (APFS/HFS).
            clash = None
            try:
                for other in parent.iterdir():
                    if other != p and other.name.lower() == canon_name.lower():
                        clash = other
                        break
            except OSError:
                pass
            if clash is not None:
                fb = fallback_of(stamped[0].name) or canon_name
                rows.append(("FALLBACK", stamped[0], fb,
                             f"case-insensitive clash with {clash.name}"))
                need_review += 1
            elif len(stamped) == 1:
                rows.append(("RENAME", stamped[0], canon_name,
                             "canonical name is free"))
            else:
                # Several stamped variants, no canonical: keep the first,
                # trash the rest if identical to it, fallback-name if different.
                first, rest = stamped[0], stamped[1:]
                rows.append(("RENAME", first, canon_name,
                             "canonical name is free (first of several stamps)"))
                for p in rest:
                    if files_equal(p, first):
                        rows.append(("DUP", p, canon_name, "identical to the kept stamp"))
                    else:
                        fb = fallback_of(p.name) or canon_name
                        rows.append(("FALLBACK", p, fb,
                                     "differs from the kept stamp — keep both"))
                        need_review += 1

    renamed = trashed = fell_back = failed = 0
    used_fallback = set()
    for action, p, target_name, detail in rows:
        if action == "RENAME" and args.apply:
            try:
                p.rename(p.parent / target_name)
                renamed += 1
            except OSError as e:
                print(f"FAILED rename {p}: {e}")
                failed += 1
        elif action == "DUP" and args.apply:
            try:
                TRASH.mkdir(exist_ok=True)
                shutil.move(str(p), str(unique_trash_dest(p.name)))
                trashed += 1
            except OSError as e:
                print(f"FAILED trash {p}: {e}")
                failed += 1
        elif action == "FALLBACK":
            # Uniquify within the same folder: "date token.jpg", then
            # "date token_1.jpg", …
            base, ext = os.path.splitext(target_name)
            cand = target_name
            i = 1
            while (p.parent / cand).exists() or (p.parent, cand) in used_fallback:
                cand = f"{base}_{i}{ext}"
                i += 1
            used_fallback.add((p.parent, cand))
            if args.apply:
                try:
                    p.rename(p.parent / cand)
                    fell_back += 1
                except OSError as e:
                    print(f"FAILED rename {p}: {e}")
                    failed += 1
            target_name = cand
        kind = " (symlink)" if p.is_symlink() else ""
        print(f"[{action:8s}] {p}{kind}")
        print(f"          -> {target_name}  ({detail})")

    if args.report:
        with open(args.report, "w", encoding="utf-8") as f:
            f.write("action\tpath\ttarget\tdetail\n")
            for action, p, cn, detail in rows:
                f.write(f"{action}\t{p}\t{cn}\t{detail}\n")
        print(f"\nReport written: {args.report}")

    total = len(rows)
    print(f"\nStamped files found: {total}")
    print(f"  restore to canonical name:   {sum(1 for a, *_ in rows if a == 'RENAME')}")
    print(f"  exact duplicates (Trash):    {sum(1 for a, *_ in rows if a == 'DUP')}")
    print(f"  fallback 'date token' name:  {sum(1 for a, *_ in rows if a == 'FALLBACK')}")
    print(f"  may need a manual look:      {need_review}")
    if not args.apply:
        print("Dry run — nothing was changed. Re-run with --apply to perform the actions.")
    else:
        print(f"Applied: {renamed} renamed, {trashed} moved to Trash, "
              f"{fell_back} given fallback names"
              + (f", {failed} failed" if failed else ""))
    return 3 if need_review else (1 if failed else 0)


if __name__ == "__main__":
    sys.exit(main())
