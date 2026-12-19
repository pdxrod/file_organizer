"""organize update — bring this device's file_organizer up to date.

Runs the same job as the old tools/organizer-update.sh, on the phone or
the computer:

  1. git pull        — fetch the latest code and fast-forward
                       (local changes are stashed and popped back)
  2. config lockdown — tools/apply_config_guardrails.py (computer;
                       backups are made automatically)
  3. junk sweep      — quarantines the December-2026 flood families
                       (torch docs, hash names, sync-conflict stamps,
                       phone-app internals) and resolves the
                       '(# Edit conflict ...)' stamped names
  4. rebuild         — computer only: packaging/build_macos.sh when it
                       exists (--apply only)
  5. checks          — computer only: nothing auto-runs the organizer
                       (processes, LaunchAgents, cron)

Nothing is ever hard-deleted: files move to a quarantine folder with a
MOVES.tsv log, and byte-identical edit-conflict duplicates go to the
Trash. The default is a DRY RUN; pass apply=True (or the --apply /
update-real spellings in the launcher) to perform the actions.

Usage:
  from file_organizer.update import run_update
  run_update(orgdir, apply=False, log=print, platform=None)
"""

import datetime as _dt
import hashlib
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from file_organizer.junk_names import JUNK_DIR_NAMES, is_deep_junk_name, is_junk_name

# ── platform ────────────────────────────────────────────────────────────────

def is_android() -> bool:
    """Best-effort Android detection (Termux or other Android Linux)."""
    if os.environ.get("ANDROID_ROOT") or os.environ.get("TERMUX_VERSION"):
        return True
    if os.path.exists("/system/build.prop") and os.path.exists("/data"):
        return True
    return os.path.exists("/data/data/com.termux")


# ── edit-conflict resolution (ported from tools/fix_edit_conflicts.py) ──────

_MARKER = re.compile(
    r"^(?P<stem>.*?) \(# Edit conflict \d{4}-\d{2}-\d{2} "
    r"[A-Za-z0-9]{6,12} #\)(?P<ext>\.[^.]*)?$"
)
_MARKER_FRAG = re.compile(
    r"\(# Edit conflict (\d{4}-\d{2}-\d{2}) ([A-Za-z0-9]{6,12}) #\)"
)


def _canonical_of(name: str):
    m = _MARKER.match(name)
    if not m:
        return None
    canon = m.group("stem") + (m.group("ext") or "")
    if _MARKER.match(canon):  # double marker — leave alone
        return None
    return canon


def _fallback_of(name: str):
    frags = _MARKER_FRAG.findall(name)
    if not frags:
        return None
    date, token = frags[-1]
    return f"{date} {token}{Path(name).suffix}"


def _files_equal(a: Path, b: Path, chunk: int = 1 << 20) -> bool:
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


# ── git pull ────────────────────────────────────────────────────────────────

def git_pull(orgdir: Path, log) -> None:
    log("== 1/5  Getting the latest code ==")
    git = shutil.which("git")
    if not git:
        log("  git is not installed — keeping the code that is already here.")
        return
    if not (orgdir / ".git").is_dir():
        log(f"  {orgdir} is not a git checkout — keeping the code that is")
        log("  already here (an installed copy can be updated by installing")
        log("  a new release).")
        return
    stashed = False
    try:
        status = subprocess.run(
            [git, "-C", str(orgdir), "status", "--porcelain"],
            capture_output=True, text=True,
        ).stdout
        # Only TRACKED changes are stashed — untracked files (backups,
        # local config) are left alone and never trigger a stash.
        tracked_changes = [
            line for line in status.splitlines()
            if line.strip() and not line.startswith("??")
        ]
        if tracked_changes:
            log("  Local changes detected — stashing before the update.")
            subprocess.run(
                [git, "-C", str(orgdir), "stash", "push", "-m",
                 f"organize update {_dt.date.today().isoformat()}"],
                capture_output=True,
            )
            stashed = True
        subprocess.run(
            [git, "-C", str(orgdir), "fetch", "origin"],
            capture_output=True,
        )
        proc = subprocess.run(
            [git, "-C", str(orgdir), "merge", "--ff-only", "origin/main"],
            capture_output=True, text=True,
        )
        if proc.returncode == 0:
            head = subprocess.run(
                [git, "-C", str(orgdir), "log", "--oneline", "-1"],
                capture_output=True, text=True,
            ).stdout.strip()
            log(f"  Updated to: {head}")
        else:
            log("  Could not fast-forward (local commits or conflicts) —")
            log("  continuing with the files that are already on disk.")
    finally:
        if stashed:
            proc = subprocess.run(
                [git, "-C", str(orgdir), "stash", "pop"],
                capture_output=True,
            )
            if proc.returncode != 0:
                log("  Stash pop had conflicts — your local changes are kept")
                log("  in the stash.")


# ── junk sweep ──────────────────────────────────────────────────────────────

_SKIP_PARTS = (
    ".git", "node_modules", "/.venv/", "/venv/",
    "site-packages", "/Library/", "__pycache__", ".Trash", "quarantine-",
)


def _skip_path(p: Path) -> bool:
    s = str(p)
    return any(part in s for part in _SKIP_PARTS)


def _skip_dir_name(name: str) -> bool:
    """Exact-name protection: the file_organizer repo itself is never
    swept (its test fixtures can look like junk). The phone's
    file_organizer_staging folder is a different name and stays scannable."""
    return name == "file_organizer"


# Phone terminals are narrow — wrap phone output at word boundaries so it
# never breaks mid-word.
PHONE_WIDTH = 36


def _wrap(text: str, width: int = PHONE_WIDTH):
    """Yield lines of `text` word-wrapped at `width` columns. Words longer
    than the width stay whole on their own line."""
    for raw in text.splitlines():
        raw = raw.rstrip()
        if not raw:
            yield ""
            continue
        buf, out = "", []
        for word in raw.split(" "):
            if buf and len(buf) + 1 + len(word) > width:
                out.append(buf)
                buf = word
            elif buf:
                buf += " " + word
            else:
                buf = word
        out.append(buf)
        yield from out


def _quarantine_dest(src: Path, quar: Path) -> Path:
    # Strip any leading slash first: joining an absolute path onto quar
    # would silently point back at the source location.
    rel = str(src).lstrip("/")
    home = str(Path.home()).lstrip("/")
    if rel.startswith(home):
        rel = rel[len(home):].lstrip("/")
    dest = quar / rel
    i = 1
    while dest.exists():
        dest = quar / f"{rel}.{i}"
        i += 1
    return dest


def _unique_fallback(parent: Path, target: str, used: set) -> str:
    base, ext = os.path.splitext(target)
    cand, i = target, 1
    while (parent / cand).exists() or (parent, cand) in used:
        cand = f"{base}_{i}{ext}"
        i += 1
    used.add((parent, cand))
    return cand


def plan_sweep(roots):
    """Return (junk_files, junk_dirs, conflict_rows) for the given roots."""
    junk_files = []   # [(path, kind)]
    junk_dirs = []    # [path]
    stamped = []      # [(path, canon_name)]

    for root in roots:
        root = Path(root)
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            rel = Path(dirpath)
            if rel != root and _skip_path(rel):
                dirnames[:] = []
                continue
            depth = len(rel.relative_to(root).parts)
            kept = []
            for d in dirnames:
                if d in (".git", "__pycache__", ".Trash") or _skip_dir_name(d):
                    continue
                child = rel / d
                if depth == 0 and d in JUNK_DIR_NAMES and not _skip_path(child):
                    junk_dirs.append(child)
                    continue
                if _skip_path(child):
                    continue
                kept.append(d)
            dirnames[:] = kept
            for fn in filenames:
                p = rel / fn
                if p.is_symlink():
                    continue
                canon = _canonical_of(fn)
                if canon is not None:
                    stamped.append((p, canon))
                elif depth == 0 and is_junk_name(fn):
                    junk_files.append((p, "junk"))
                elif depth > 0 and is_deep_junk_name(fn):
                    junk_files.append((p, "junk"))
    return junk_files, junk_dirs, stamped


def plan_conflicts(stamped):
    """Resolve stamped files → [(action, path, target_name, detail)]."""
    groups = {}
    for p, canon_name in stamped:
        groups.setdefault((p.parent, canon_name), []).append(p)
    rows = []
    for (parent, canon_name), group in sorted(groups.items()):
        canon = parent / canon_name
        if canon.exists():
            for p in group:
                if _files_equal(p, canon):
                    rows.append(("DUP", p, canon_name,
                                 "byte-identical to canonical"))
                else:
                    rows.append(("FALLBACK", p, _fallback_of(p.name) or canon_name,
                                 "content differs from canonical — keep both"))
        elif len(group) == 1:
            rows.append(("RENAME", group[0], canon_name,
                         "canonical name is free"))
        else:
            first, rest = group[0], group[1:]
            rows.append(("RENAME", first, canon_name,
                         "canonical name is free (first of several stamps)"))
            for p in rest:
                if _files_equal(p, first):
                    rows.append(("DUP", p, canon_name,
                                 "identical to the kept stamp"))
                else:
                    rows.append(("FALLBACK", p, _fallback_of(p.name) or canon_name,
                                 "differs from the kept stamp — keep both"))
    return rows


def sweep(roots, quar: Path, apply: bool, log, short_paths: bool = False) -> None:
    junk_files, junk_dirs, stamped = plan_sweep(roots)
    conflict_rows = plan_conflicts(stamped)

    log(f"  junk files to quarantine:  {len(junk_files)}")
    log(f"  junk folders to quarantine: {len(junk_dirs)}")
    renames = sum(1 for a, *_ in conflict_rows if a == "RENAME")
    dups = sum(1 for a, *_ in conflict_rows if a == "DUP")
    falls = sum(1 for a, *_ in conflict_rows if a == "FALLBACK")
    log(f"  '# Edit conflict' stamps:  {len(conflict_rows)} "
        f"({renames} rename, {dups} duplicate → Trash, {falls} fallback name)")

    def show(p: Path) -> str:
        # On the phone the full staging paths are too long for the
        # screen — show the file names instead.
        return p.name if short_paths else str(p)

    for p, _kind in junk_files:
        log(f"    [junk      ] {show(p)}")
    for p in junk_dirs:
        log(f"    [junk-dir  ] {show(p)}")
    for action, p, target, detail in conflict_rows:
        log(f"    [{action:8s}] {show(p)}")
        log(f"               -> {target}  ({detail})")

    if not apply:
        log("  DRY RUN — nothing changed. Run 'organize update-real' (or")
        log("  'organize update --apply') to perform the actions.")
        return

    if not (junk_files or junk_dirs or conflict_rows):
        log("  Nothing to do.")
        return

    quar.mkdir(parents=True, exist_ok=True)
    log_path = quar / "MOVES.tsv"
    moved = failed = 0
    for p, kind in junk_files + [(d, "junk-dir") for d in junk_dirs]:
        try:
            dest = _quarantine_dest(p, quar)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(dest))
            with open(log_path, "a") as f:
                f.write(f"{kind}\t{p}\t{dest}\n")
            moved += 1
        except OSError as e:
            failed += 1
            log(f"  FAILED {p}: {e}")

    renamed = trashed = fell_back = 0
    used = set()
    for action, p, target_name, _detail in conflict_rows:
        try:
            if action == "RENAME":
                p.rename(p.parent / target_name)
                renamed += 1
            elif action == "DUP":
                trash = Path.home() / ".Trash"
                trash.mkdir(exist_ok=True)
                dest = trash / p.name
                i = 1
                while dest.exists():
                    dest = trash / f"{p.name}.fixconf{i}"
                    i += 1
                shutil.move(str(p), str(dest))
                trashed += 1
            else:  # FALLBACK
                cand = _unique_fallback(p.parent, target_name, used)
                p.rename(p.parent / cand)
                fell_back += 1
        except OSError as e:
            failed += 1
            log(f"  FAILED {p}: {e}")

    log(f"  Applied: {moved} quarantined, {renamed} renamed, "
        f"{trashed} → Trash, {fell_back} fallback names"
        + (f", {failed} failed" if failed else ""))
    if moved:
        log(f"  Log: {log_path}")


# ── the update flow ─────────────────────────────────────────────────────────

def _computer_roots():
    home = Path.home()
    return [
        home / "misc", home / "dev" / "misc", home / "dev" / "ml",
        home / "dev", home / "Documents", home / "Desktop",
        home / "Downloads", home / "Pictures", home / "Music",
        home / "Movies", home / "Videos", home / "Public", home / "Sites",
        home / "tmp", home / "data", home / "pol",
    ]


def _phone_roots():
    roots = [Path("/storage/emulated/0/file_organizer_staging")]
    local = Path.home() / "file_organizer_staging"
    if local.is_dir():
        roots.append(local)
    return roots


def run_update(orgdir, apply=False, log=print, platform=None) -> int:
    orgdir = Path(orgdir)
    platform = platform or ("phone" if is_android() else "computer")

    def _log(msg):
        # Phones are narrow: wrap at word boundaries so nothing breaks
        # mid-word. Computers get the messages as they are.
        if platform == "phone":
            for line in _wrap(str(msg)):
                log(line)
        else:
            log(msg)

    bar = "=" * (PHONE_WIDTH if platform == "phone" else 64)
    _log(bar)
    if platform == "phone":
        _log("  organize update (phone)")
    else:
        _log(f"  organize update ({platform}) — {orgdir}")
    _log(bar)

    # 1. latest code
    git_pull(orgdir, _log)

    # 2. config lockdown (computer)
    if platform == "computer":
        _log("== 2/5  Locking down the config ==")
        cfg = orgdir / "config.yaml"
        guard = orgdir / "tools" / "apply_config_guardrails.py"
        python = shutil.which("python3") or (sys_exec() if _is_python(sys_exec()) else None)
        if cfg.exists() and guard.exists() and python:
            subprocess.run([python, str(guard), str(cfg)])
        elif cfg.exists() and guard.exists():
            _log("  No python3 available — skipping the config lockdown.")
        else:
            _log(f"  No config.yaml/guardrails here — nothing to lock down")
            _log(f"  (this copy lives at {orgdir}).")
    else:
        _log("== 2/5  Settings ==")
        _log("  This phone's settings are changed with")
        _log("  './organize config'. The junk filters are")
        _log("  always on — they cannot be turned off.")

    # 3. junk sweep
    _log("== 3/5  Junk sweep ==")
    roots = _computer_roots() if platform == "computer" else _phone_roots()
    if platform == "computer":
        quar = Path.home() / f"quarantine-{time.strftime('%Y%m%d')}"
    else:
        quar = Path("/storage/emulated/0") / \
            f"file_organizer_quarantine-{time.strftime('%Y%m%d')}"
    sweep(roots, quar, apply, _log, short_paths=(platform == "phone"))

    # 4. rebuild the binary (computer only)
    if platform == "computer":
        _log("== 4/5  Rebuilding ./organize ==")
        build = orgdir / "packaging" / "build_macos.sh"
        if build.exists():
            if apply:
                subprocess.run(["bash", str(build)])
            else:
                _log("  packaging/build_macos.sh exists — it runs when you")
                _log("  apply ('organize update-real').")
        else:
            _log("  No build script here — running from source (python).")

    # 5. nothing auto-runs it (computer only)
    if platform == "computer":
        _log("== 5/5  Checking nothing auto-runs the organizer ==")
        try:
            running = subprocess.run(
                ["pgrep", "-fl", "organize"], capture_output=True, text=True
            ).stdout.strip()
        except FileNotFoundError:
            running = ""
        running = "\n".join(
            l for l in running.splitlines() if "pgrep" not in l
        ).strip()
        if running:
            _log(f"  Organizer processes running right now:\n{running}")
        else:
            _log("  No organizer process running.")
        la_dir = Path.home() / "Library" / "LaunchAgents"
        agents = [p.name for p in la_dir.glob("*organiz*")] \
            if la_dir.is_dir() else []
        if agents:
            _log(f"  LaunchAgents found: {', '.join(agents)}")
        else:
            _log("  No organizer LaunchAgents.")
        try:
            cron = subprocess.run(
                ["crontab", "-l"], capture_output=True, text=True
            ).stdout
        except (FileNotFoundError, subprocess.SubprocessError):
            cron = ""
        cron_lines = [l for l in cron.splitlines() if "organiz" in l]
        if cron_lines:
            _log("  Cron entries: " + "; ".join(cron_lines))
        else:
            _log("  No organizer cron entries.")

    _log("")
    if platform == "phone":
        _log("All done. The junk files are off this phone,")
        _log("and new ones are skipped automatically.")
        _log("Plug the phone into your computer and run")
        _log("'./organize auto' there to collect your files.")
    else:
        _log("All done. The phone's file_organizer_staging folder should be")
        _log("cleared on the phone too ('./organize update' there), so the")
        _log("flood stays stopped.")
    return 0


def sys_exec() -> str:
    import sys
    return sys.executable or ""


def _is_python(exe: str) -> bool:
    return bool(exe) and "python" in os.path.basename(exe).lower()


def main() -> int:
    import argparse
    import sys
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("orgdir", nargs="?", default=".")
    ap.add_argument("--apply", action="store_true",
                    help="perform the actions (default: dry run)")
    args = ap.parse_args()
    return run_update(args.orgdir, apply=args.apply,
                      log=lambda m: print(m, flush=True))


if __name__ == "__main__":
    import sys
    sys.exit(main())
