#!/usr/bin/env python3
"""misc_cleanup.py — safe cleanup for a flooded ~/misc.

Moves the December-2026 organizer mess out of ~/misc without deleting
anything (everything goes to a quarantine folder with a MOVES.tsv log):

  1. Music at the top of ~/misc (*.mp3 *.m4a *.wav *.flac *.ogg *.aac
     *.m4b *.opus) -> ~/Music. Never overwrites: an identical file
     already in Music goes to the quarantine instead, a different file
     gets a _1/_2 suffix.
  2. Artist folders directly under ~/misc that contain ONLY audio
     files -> ~/Music (kept as folders).
  3. Programming junk at the top of ~/misc (*.html *.htm *.js *.json
     *.ldb and files with no extension) -> quarantine/junk-files.
  4. Staging-mirror folders (file_organizer_staging,
     file_organizer_test_staging, .tmp_pull*) -> quarantine/staging-mirror.
  5. Empty folders -> removed (they contain nothing).

Default is a DRY RUN that prints the plan. Pass --apply to perform it.

Usage:
  python3 misc_cleanup.py                # plan only
  python3 misc_cleanup.py --apply        # do it
  python3 misc_cleanup.py --misc ~/misc --music ~/Music --apply
"""

import argparse
import hashlib
import shutil
import sys
import time
from pathlib import Path

AUDIO = {".mp3", ".m4a", ".wav", ".flac", ".ogg", ".aac", ".m4b", ".opus"}
JUNK = {".html", ".htm", ".js", ".json", ".ldb"}
STAGING_NAMES = {"file_organizer_staging", "file_organizer_test_staging"}


def same_bytes(a: Path, b: Path) -> bool:
    try:
        if a.stat().st_size != b.stat().st_size:
            return False
        return (hashlib.sha256(a.read_bytes()).digest()
                == hashlib.sha256(b.read_bytes()).digest())
    except OSError:
        return False


def unique(dst: Path) -> Path:
    i = 1
    while dst.exists():
        dst = dst.with_name(f"{dst.stem}_{i}{dst.suffix}")
        i += 1
    return dst


def plan(args):
    misc = args.misc
    music = args.music
    quar = args.quarantine
    actions = []  # (kind, src, dst)
    reports = []  # strings

    music_files = sorted(p for p in misc.iterdir()
                         if p.is_file() and p.suffix.lower() in AUDIO)
    for p in music_files:
        target = music / p.name
        if not target.exists():
            actions.append(("music", p, target))
        elif same_bytes(p, target):
            actions.append(("dup-music", p, quar / "music-duplicates" / p.name))
        else:
            actions.append(("music", p, unique(music / p.name)))

    junk = sorted(p for p in misc.iterdir()
                  if p.is_file()
                  and (p.suffix.lower() in JUNK or "." not in p.name))
    for p in junk:
        actions.append(("junk", p, quar / "junk-files" / p.name))

    for d in sorted(misc.iterdir()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        files = [p for p in d.rglob("*") if p.is_file()]
        if not files:
            actions.append(("rmdir", d, None))
        elif d.name in STAGING_NAMES:
            actions.append(("staging", d, quar / "staging-mirror" / d.name))
        elif all(p.suffix.lower() in AUDIO for p in files):
            actions.append(("artist", d, music / d.name))

    for d in sorted(misc.iterdir()):
        if d.is_dir() and d.name.startswith(".") and d.name.startswith(".tmp_pull"):
            actions.append(("staging", d, quar / "staging-mirror" / d.name))

    return actions, reports


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--misc", default=str(Path.home() / "misc"))
    ap.add_argument("--music", default=str(Path.home() / "Music"))
    ap.add_argument("--quarantine", default=None,
                    help="default: ~/quarantine-YYYYMMDD")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    args.misc = Path(args.misc)
    args.music = Path(args.music)
    args.quarantine = Path(args.quarantine) if args.quarantine else \
        Path.home() / f"quarantine-{time.strftime('%Y%m%d')}"

    if not args.misc.is_dir():
        print(f"not a folder: {args.misc}")
        return 1

    actions, _ = plan(args)

    counts = {}
    for kind, src, dst in actions:
        counts[kind] = counts.get(kind, 0) + 1
        print(f"[{kind:9s}] {src}  ->  {dst}")

    print(f"\nPlan: {len(actions)} actions  {counts or ''}")
    if not args.apply:
        print("DRY RUN — nothing changed. Re-run with --apply to perform it.")
        return 0

    args.music.mkdir(exist_ok=True)
    log = None
    moved = failed = 0
    for kind, src, dst in actions:
        try:
            if kind == "rmdir":
                src.rmdir()
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists():
                    dst = unique(dst)
                shutil.move(str(src), str(dst))
                if log is None:
                    (args.quarantine / "MOVES.tsv").parent.mkdir(
                        parents=True, exist_ok=True)
                    log = open(args.quarantine / "MOVES.tsv", "a")
                log.write(f"{kind}\t{src}\t{dst}\n")
            moved += 1
        except OSError as e:
            failed += 1
            print(f"FAILED {src}: {e}")
    if log:
        log.close()
        print(f"\nLog: {args.quarantine / 'MOVES.tsv'}")
    print(f"Applied: {moved} actions" + (f", {failed} failed" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
