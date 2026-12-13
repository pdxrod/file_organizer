"""Item 10, revised: no (1)-style names, no overwrites, files preserved.

Three rules live here:

1. **Copy-collision rule (the user's rule)** — when a copy/move lands on
   a same-named file with DIFFERENT content, the original is kept and the
   incoming file gets the next free name with `_N` inserted just before
   the extension (`foo.m4a` → `foo_1.m4a`, then `foo_2.m4a`, …). Nothing
   is ever overwritten because the names match.

2. **Trailing-counter fix** — names that END in ` (N)` after the
   extension (`foo.m4a (1)`, made by Android/phone copies) are renamed
   to `_N` form with the counter preserved: `foo.m4a (1)` → `foo_1.m4a`,
   `foo.m4a (2)` → `foo_2.m4a`. A taken `_N` name (a DIFFERENT file)
   falls forward to the next free number. Identical copies are deleted
   instead. No `(1)` suffix is ever created or kept.

3. **Download-copy dedupe** — `foo_1.png`, `foo (1).png`, `foo-1.pdf`,
   `foo 1.ext` (space + number, made by desktop duplicate copies) and
   chained counters like `foo-1_1.pdf` are deleted when a plain-named
   file with IDENTICAL content exists (`plan_download_copies`). A copy
   whose content DIFFERS from the base is renamed to the `_N` form
   (`foo (1).png` → `foo_1.png`) instead of keeping the `(1)` name; a
   plain `_N` name is never renamed (item 10). The base is never
   touched.

(N)-rename families (`foo (1).png`, `foo (2).png` before the extension)
keep their original item-10 collapse behaviour in `plan_collapse`.

This module is pure planning + applying — callers decide when it runs and
always show a dry-run plan before deleting anything.
"""

import logging
import hashlib
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

# Matches a name with at least one (N) group and an optional trailing _N,
# e.g. "foo (1).png", "foo (1) (2).png", "foo (1) (1)_1.png".
# The (N) groups are limited to 1-3 digits so real names with year suffixes
# like "report (2026).txt" are NOT treated as rename families.
# A plain "foo_1.png" (underscore without a (N) group) is also NOT a family
# member — item 10 says we must not rename plain _1 files.
_FAMILY_RE = re.compile(
    r"^(?P<base>.*?)\s*(?P<groups>(?:\(\d{1,3}\)\s*)+)"
    r"(?P<underscore>_\d+)?(?P<ext>\.[^.]+)?$"
)

# A plain "_N" suffix: foo_1.png, report_2.pdf. Handled SEPARATELY from the
# (N)-family regex, with content comparison (see plan_underscore_duplicates)
# because numbered names are often DIFFERENT files (web archives:
# combo_019.js vs combo.js) and must not be deleted blindly.
_UNDERSCORE_N_RE = re.compile(r"^(?P<base>.+?)_(?P<n>\d+)(?P<ext>\.[^.]+)?$")

# Download-counter suffixes, stripped repeatedly to find the plain base:
#   foo (1) (1).jpg → foo (1) → foo
#   welch_..._rev_12-1_1.pdf → welch_..._rev_12-1 → welch_..._rev_12
# The (N) and space-N groups are limited to 1-3 digits so year-style
# names like "report (2026).txt" or "report 2026.txt" are never treated
# as download counters.
_DOWNLOAD_SUFFIX_RES = (
    re.compile(r"^(?P<base>.+?) \((?P<n>\d{1,3})\)$"),  # foo (1)
    re.compile(r"^(?P<base>.+?)_(?P<n>\d+)$"),            # foo_1
    re.compile(r"^(?P<base>.+?)-(?P<n>\d+)$"),            # foo-1
    re.compile(r"^(?P<base>.+?) (?P<n>\d{1,3})$"),        # foo 1
)

# A trailing copy counter AFTER the extension: "foo.m4a (1)", "foo.pdf (2)",
# or "foo (1)" with no extension at all. The (N) group is limited to 1-3
# digits so year-style names like "report (2026).txt" are never touched.
# "foo (1).m4a" (counter BEFORE the extension) does NOT match this — that
# shape is an (N)-rename family, handled by _FAMILY_RE.
_TRAILING_COUNTER_RE = re.compile(
    r"^(?P<base>.+?)(?P<ext>\.[^.\s]+)?\s+\((?P<n>\d{1,3})\)$"
)

# Hashing is skipped above this size (treated as "content differs").
_MAX_HASH_BYTES = 256 * 1024 * 1024


def _content_hash(path: Path) -> Optional[str]:
    """SHA-256 of a file's content, or None when it can't be read / is huge."""
    try:
        if path.stat().st_size > _MAX_HASH_BYTES:
            return None
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def files_differ(a: Path, b: Path) -> bool:
    """True when two files have different content (size pre-check first).

    Unknown content (unreadable or oversized files) counts as DIFFERENT so
    nothing is ever deleted on a guess.
    """
    try:
        if a.stat().st_size != b.stat().st_size:
            return True
    except OSError:
        return True
    ha, hb = _content_hash(a), _content_hash(b)
    if ha is None or hb is None:
        return True
    return ha != hb


def find_same_content_copy(directory, base_name: str, source) -> Optional[Path]:
    """Existing copy of `source`'s content among base_name's '_N' family,
    else None. The base itself and every numbered member are checked;
    size and SHA-256 must BOTH match, so a match is never a guess.
    Unreadable or oversized files never match.

    The phone copy path uses this to reuse an already-staged copy instead
    of minting yet another '_N' name for the same bytes (how the
    latest_1..latest_67 piles grew).
    """
    directory = Path(directory)
    source = Path(source)
    try:
        src_size = source.stat().st_size
    except OSError:
        return None
    src_hash = _content_hash(source)
    if src_hash is None:
        return None
    base = directory / base_name
    candidates = [base] if base.is_file() else []
    stem, ext = os.path.splitext(base_name)
    try:
        entries = list(directory.iterdir())
    except OSError:
        entries = []
    for p in entries:
        if not p.is_file() or p.name == base_name:
            continue
        m = _UNDERSCORE_N_RE.match(p.name)
        if not m:
            continue
        if m.group("base") == stem and (m.group("ext") or "") == ext:
            candidates.append(p)
    for cand in candidates:
        try:
            if cand.stat().st_size != src_size:
                continue
        except OSError:
            continue
        if _content_hash(cand) == src_hash:
            return cand
    return None


@dataclass
class FamilyMatch:
    original: str
    base_name: str   # e.g. "foo.png"
    base_stem: str   # e.g. "foo"
    ext: str         # e.g. ".png" ("" when there is no extension)


def parse_family(name: str) -> Optional[FamilyMatch]:
    """Return the family base for names like 'foo (1).png' or None if the
    name is not a (N)-rename member."""
    if not isinstance(name, str) or not name:
        return None
    m = _FAMILY_RE.match(name)
    if not m:
        return None
    base = m.group("base").rstrip()
    if not base:
        return None
    ext = m.group("ext") or ""
    return FamilyMatch(original=name, base_name=base + ext, base_stem=base, ext=ext)


@dataclass
class CollapseAction:
    kind: str                        # "rename" or "delete"
    path: Path
    target: Optional[Path] = None    # set for "rename"


def plan_collapse(directory, min_age_seconds: int = 0,
                  keep_differing: bool = False) -> List[CollapseAction]:
    """Plan the collapse of (N)-rename families inside one directory.

    The directory is scanned non-recursively. For every family the NEWEST
    member (by mtime, ties broken by larger size) becomes the base name —
    replacing the base file if it exists — and all other members are
    deleted. A single member with no base file is left alone (it may be a
    real name, e.g. a year suffix). Families whose newest file is younger
    than min_age_seconds are skipped entirely (grace period).

    keep_differing: when True, a sibling whose CONTENT differs from the
    winner is NOT deleted (safety for web-archive files where
    saved_resource(1).html is a different asset, not a duplicate).

    Returns a list of actions; nothing is touched on disk.
    """
    directory = Path(directory)
    actions: List[CollapseAction] = []
    if not directory.is_dir():
        return actions

    groups: dict = {}
    try:
        entries = list(directory.iterdir())
    except OSError:
        return actions

    for p in entries:
        if not p.is_file():
            continue
        fm = parse_family(p.name)
        if fm:
            groups.setdefault(fm.base_name, []).append(p)

    now = time.time()
    for base_name, members in groups.items():
        base = directory / base_name
        candidates = list(members)
        if base.exists() and base.is_file():
            candidates.append(base)
        if len(candidates) < 2:
            continue  # single member and no base — leave alone

        def sort_key(p):
            try:
                st = p.stat()
                return (st.st_mtime, st.st_size)
            except OSError:
                return (0, 0)

        candidates.sort(key=sort_key)
        newest = candidates[-1]

        if min_age_seconds > 0:
            try:
                age = now - newest.stat().st_mtime
            except OSError:
                age = float("inf")
            if age < min_age_seconds:
                logger.debug(
                    "Family %s skipped: newest file younger than %ds",
                    base_name, min_age_seconds,
                )
                continue

        # keep_differing safety: when the winner is not the base and its
        # content differs from the base's, renaming over the base would
        # DESTROY the base's content — skip the whole family.
        if newest != base and keep_differing and files_differ(newest, base):
            logger.info(
                "Kept family %s — the newest member's content differs "
                "from the base file", base_name,
            )
            continue

        if newest == base:
            for m in members:
                if keep_differing and files_differ(m, newest):
                    logger.info("Kept %s — different content from the winner", m)
                    continue
                actions.append(CollapseAction("delete", m))
        else:
            actions.append(CollapseAction("rename", newest, base))
            for m in members:
                if m == newest:
                    continue
                if keep_differing and files_differ(m, newest):
                    logger.info("Kept %s — different content from the winner", m)
                    continue
                actions.append(CollapseAction("delete", m))

    return actions


def _younger_than(path: Path, now: float, min_age_seconds: int) -> bool:
    """True when the file is younger than the min-age window. Unknown
    mtime counts as old — a guess must never skip a deletion."""
    try:
        return now - path.stat().st_mtime < min_age_seconds
    except OSError:
        return False


def _number_suffix(name: str) -> int:
    """The '_N' suffix value of a family member name, else 0."""
    m = _UNDERSCORE_N_RE.match(name)
    return int(m.group("n")) if m else 0


def plan_underscore_duplicates(directory, min_age_seconds: int = 0,
                               identical_only: bool = True) -> List[CollapseAction]:
    """Plan the deletion of plain '_N' duplicates (foo_1.png, report_2.pdf)
    whose base file exists in the same directory.

    Item 10 says our copy paths must never CREATE such names; these are
    leftovers from the Mac's old behaviour. Because numbered names are
    often DIFFERENT files (web archives: combo_019.js vs combo.js), the
    default is identical_only=True: the _N copy is only deleted when its
    content is IDENTICAL to the base. The base itself is never touched.

    Numbered members are also de-duplicated against EACH OTHER: the same
    content that arrived many times under fresh numbers (the
    latest_1..latest_67 pile-ups) keeps only its lowest-numbered copy.

    Returns a list of "delete" actions; nothing is touched on disk.
    """
    directory = Path(directory)
    actions: List[CollapseAction] = []
    if not directory.is_dir():
        return actions
    try:
        names = {p.name: p for p in directory.iterdir() if p.is_file()}
    except OSError:
        return actions

    now = time.time()
    # Group numbered members per base file (family).
    families: Dict[str, List[Path]] = {}
    for name, path in names.items():
        m = _UNDERSCORE_N_RE.match(name)
        if not m:
            continue
        base_name = m.group("base") + (m.group("ext") or "")
        if base_name in names:
            families.setdefault(base_name, []).append(path)

    for base_name, members in families.items():
        base = names[base_name]
        if not identical_only:
            # Aggressive mode (caller opts in): every numbered member goes.
            for path in members:
                if min_age_seconds > 0 and _younger_than(
                        path, now, min_age_seconds):
                    continue
                actions.append(CollapseAction("delete", path))
            continue

        # Safe mode: members identical to the base are deleted outright;
        # the rest survive only if their content is new to the family —
        # otherwise they are the same bytes under another number.
        members.sort(key=lambda p: _number_suffix(p.name))
        seen: Dict[str, Path] = {}
        deleted_dupes = 0
        for path in members:
            if min_age_seconds > 0 and _younger_than(
                    path, now, min_age_seconds):
                continue
            if not files_differ(path, base):
                actions.append(CollapseAction("delete", path))
                continue
            h = _content_hash(path)
            if h is None:
                logger.info("Kept %s — could not compare its content",
                            path.name)
                continue
            if h in seen:
                actions.append(CollapseAction("delete", path))
                deleted_dupes += 1
                continue
            seen[h] = path
            logger.info("Kept %s — different content from %s",
                        path.name, base_name)
        if deleted_dupes:
            logger.info(
                "Family %s: deleting %d numbered copies that duplicate "
                "each other (%d distinct contents kept)",
                base_name, deleted_dupes, len(seen),
            )

    return actions


def parse_trailing_counter(name: str):
    """Split a trailing ' (N)' copy counter off a name.

    Returns (base, ext, n) or None: '01 Unnamed Track 1.m4a (1)' →
    ('01 Unnamed Track 1', '.m4a', 1); 'foo (2)' → ('foo', '', 2).
    Names without a trailing counter ('foo.m4a', 'foo (1).m4a') → None.
    """
    if not isinstance(name, str) or not name:
        return None
    m = _TRAILING_COUNTER_RE.match(name)
    if not m:
        return None
    base = m.group("base").rstrip()
    if not base:
        return None
    return base, (m.group("ext") or ""), int(m.group("n"))


def strip_trailing_counter(name: str) -> str:
    """Drop trailing ' (N)' counters from a name, repeatedly for chains.

    '01 Unnamed Track 1.m4a (1)' → '01 Unnamed Track 1.m4a'
    'foo.m4a (1) (2)' → 'foo.m4a'
    Names without a trailing counter come back unchanged.
    """
    result = name
    while True:
        parsed = parse_trailing_counter(result)
        if parsed is None:
            return result
        base, ext, _n = parsed
        result = base + ext


def normalize_copy_counter(name: str) -> str:
    """Move a trailing ' (N)' copy counter inside the name, just before
    the extension, keeping its number: '01 Unnamed Track 1.m4a (1)' →
    '01 Unnamed Track 1_1.m4a', 'foo.pdf (2)' → 'foo_2.pdf'. Chained
    counters collapse onto the last one: 'foo.m4a (1) (2)' → 'foo_2.m4a'.
    Names without a trailing counter come back unchanged.
    """
    parsed = parse_trailing_counter(name)
    if parsed is None:
        return name
    base, ext, n = parsed
    inner = strip_trailing_counter(base)
    return f"{inner}_{n}{ext}"


def next_free_name(directory, name: str, taken: Optional[set] = None) -> str:
    """First free name for `name` in `directory` (never overwrites).

    'foo.png' is returned when free; otherwise 'foo_1.png', 'foo_2.png',
    … — the counter is inserted just BEFORE the extension. When `name`
    already ends in '_N', counting continues from N+1 ('foo_1.png' taken
    → 'foo_2.png'). `taken` marks extra names (other planned renames) as
    occupied. A trailing ' (N)' suffix is never produced.
    """
    directory = Path(directory)
    taken = taken or set()
    if name not in taken and not (directory / name).exists():
        return name
    stem, ext = os.path.splitext(name)
    m = re.match(r"^(?P<base>.+)_(?P<n>\d+)$", stem)
    if m:
        base, n = m.group("base"), int(m.group("n")) + 1
    else:
        base, n = stem, 1
    while True:
        candidate = f"{base}_{n}{ext}"
        if candidate not in taken and not (directory / candidate).exists():
            return candidate
        n += 1


def plan_trailing_counter_fixes(directory,
                                min_age_seconds: int = 0) -> List[CollapseAction]:
    """Plan the repair of trailing ' (N)' copy counters in one directory.

    For every file whose name ends in ' (N)' AFTER the extension
    ('foo.m4a (1)'):

    - the plain base exists with IDENTICAL content → delete the copy
      (same safety as download-copy dedupe);
    - otherwise the copy is renamed to the '_N' form with its counter
      preserved ('foo.m4a (1)' → 'foo_1.m4a', 'foo.m4a (2)' →
      'foo_2.m4a'); when that name is taken by a DIFFERENT file the
      next free number is used — nothing is ever overwritten.

    Files with no trailing counter are never touched. Returns
    rename/delete actions; nothing is touched on disk.
    """
    directory = Path(directory)
    actions: List[CollapseAction] = []
    if not directory.is_dir():
        return actions
    try:
        entries = {p.name: p for p in directory.iterdir() if p.is_file()}
    except OSError:
        return actions

    now = time.time()
    claimed: set = set()  # names a rename action already takes
    for name, path in sorted(entries.items()):
        parsed = parse_trailing_counter(name)
        if parsed is None:
            continue
        if min_age_seconds > 0:
            try:
                age = now - path.stat().st_mtime
            except OSError:
                age = float("inf")
            if age < min_age_seconds:
                continue
        base_name = parsed[0] + parsed[1]
        base = entries.get(base_name)
        if base is not None and not files_differ(path, base):
            logger.info(
                "Redundant copy: %s (identical to %s)",
                name, base.name,
            )
            actions.append(CollapseAction("delete", path))
            continue
        # Keep the copy and rename it to the '_N' form with its counter
        # preserved; a taken '_N' name (a DIFFERENT file) falls forward
        # to the next free number. The original is never overwritten.
        candidate = next_free_name(
            directory, normalize_copy_counter(name), taken=claimed
        )
        claimed.add(candidate)
        if base is not None:
            logger.info(
                "Kept %s — different content from %s",
                name, base.name,
            )
        actions.append(
            CollapseAction("rename", path, directory / candidate)
        )
    return actions


def trailing_counter_fixes_in_tree(root) -> List[CollapseAction]:
    """Plan trailing-counter fixes for every directory under root.

    Hidden folders are pruned (see download_copies_in_tree).
    """
    root = Path(root)
    actions: List[CollapseAction] = []
    if not root.is_dir():
        return actions
    for dirpath, dirnames, _filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        actions.extend(plan_trailing_counter_fixes(dirpath))
    return actions


def _strip_download_suffixes(stem: str) -> list:
    """Base stems reachable by repeatedly stripping download-counter
    suffixes, e.g. 'foo (1) (1)' → ['foo (1)', 'foo']."""
    bases = []
    seen = {stem}
    while True:
        matched = False
        for rx in _DOWNLOAD_SUFFIX_RES:
            m = rx.match(stem)
            if m and m.group("base"):
                stem = m.group("base").rstrip()
                if stem in seen:
                    continue
                seen.add(stem)
                bases.append(stem)
                matched = True
                break
        if not matched:
            break
    return bases


def _normalized_copy_name(stem: str, ext: str) -> Optional[str]:
    """The '_N' form of a download-counter stem, or None when the stem
    is already in its plain '_N' form (item 10: '_N' files are never
    renamed).

    'foo (1)' → 'foo_1'; 'foo-2' → 'foo_2'; 'foo 3' → 'foo_3';
    chained counters collapse onto the one nearest the extension:
    'foo (1) (2)' → 'foo_2', 'foo-1_1' → 'foo_1'.
    """
    bases = _strip_download_suffixes(stem)
    if not bases:
        return None
    for rx in _DOWNLOAD_SUFFIX_RES:
        m = rx.match(stem)
        if m and m.group("base"):
            normalized = f"{bases[-1]}_{m.group('n')}"
            if normalized == stem:
                return None  # already plain '_N' — leave it alone
            return normalized + ext
    return None


def _download_counter(name: str) -> int:
    """The numeric counter of a download-copy name, else 0. Used to order
    family members so de-duplication keeps the lowest counter."""
    stem, _ext = os.path.splitext(name)
    for rx in _DOWNLOAD_SUFFIX_RES:
        m = rx.match(stem)
        if m:
            return int(m.group("n"))
    return 0


def plan_download_copies(directory, min_age_seconds: int = 0) -> List[CollapseAction]:
    """Plan the deletion of download-counter copies: foo_1.png, foo (1).png,
    foo-1.pdf, foo 1.ext, foo (1) (1).jpg — including chained counters like
    foo-1_1.pdf — when a plain-named file with IDENTICAL content exists
    in the same directory.

    The copy is only ever deleted when the base file exists AND has the
    same bytes (any doubt counts as different). A copy whose content
    DIFFERS from the base is renamed to the '_N' form with its counter
    preserved ('foo (1).png' → 'foo_1.png', 'foo-2.pdf' → 'foo_2.pdf');
    a taken '_N' name falls forward to the next free number, and a plain
    '_N' name is never renamed (item 10). The base itself is never
    touched, and copies with no base file are left alone — numbered names
    are often real, different files.

    Copies whose content DIFFERS from the base are also de-duplicated
    against each other: the same bytes under many counters keep only the
    lowest-numbered copy (how latest_1..latest_77 piles grow).

    Returns a list of delete/rename actions; nothing is touched on disk.
    """
    directory = Path(directory)
    actions: List[CollapseAction] = []
    if not directory.is_dir():
        return actions
    try:
        entries = {p.name: p for p in directory.iterdir() if p.is_file()}
    except OSError:
        return actions

    now = time.time()
    claimed: set = set()  # names a rename action already takes
    # Group each member under the first existing base of its family
    # (mirrors the original per-member loop's search order).
    families: Dict[Path, List[Path]] = {}
    for name, path in entries.items():
        stem, ext = os.path.splitext(name)
        bases = _strip_download_suffixes(stem)
        if not bases:
            continue
        for base_stem in bases:
            base = entries.get(base_stem + ext)
            if base is None:
                continue  # no plain base at this level — try deeper
            families.setdefault(base, []).append(path)
            break

    for base, members in families.items():
        # Lowest counter first, so de-duplication keeps the smallest
        # numbered copy of each distinct content.
        members.sort(key=lambda p: _download_counter(p.name))
        seen: Dict[str, Path] = {}
        deleted_dupes = 0
        for path in members:
            name = path.name
            stem, ext = os.path.splitext(name)
            if min_age_seconds > 0:
                try:
                    age = now - path.stat().st_mtime
                except OSError:
                    age = float("inf")
                if age < min_age_seconds:
                    continue
            if not files_differ(path, base):
                logger.info(
                    "Redundant download copy: %s (identical to %s)",
                    name, base.name,
                )
                actions.append(CollapseAction("delete", path))
                continue
            # Different content from the base: keep ONE copy per distinct
            # content — the rest are the same bytes under yet another
            # counter (how latest_1..latest_77 piles grow).
            h = _content_hash(path)
            if h is not None:
                if h in seen:
                    actions.append(CollapseAction("delete", path))
                    deleted_dupes += 1
                    continue
                seen[h] = path
            # Keep the copy, but rename it to the '_N' form so no '(1)'
            # name survives ('foo (1).png' → 'foo_1.png'). A plain
            # '_N' name is never renamed (item 10).
            normalized = _normalized_copy_name(stem, ext)
            if normalized is not None:
                candidate = next_free_name(
                    directory, normalized, taken=claimed
                )
                claimed.add(candidate)
                actions.append(
                    CollapseAction("rename", path, directory / candidate)
                )
                logger.info(
                    "Different content from %s — rename %s → %s",
                    base.name, name, candidate,
                )
            else:
                logger.info(
                    "Kept %s — different content from %s",
                    name, base.name,
                )
        if deleted_dupes:
            logger.info(
                "Family %s: deleting %d download copies that duplicate "
                "each other (%d distinct contents kept)",
                base.name, deleted_dupes, len(seen),
            )

    return actions


def download_copies_in_tree(root) -> List[CollapseAction]:
    """Plan download-copy deletions for every directory under root.

    Hidden folders (names starting with '.') are pruned — they are
    transient program state (e.g. the phone-pull temp staging
    '.tmp_pull'), never user files to tidy.
    """
    root = Path(root)
    actions: List[CollapseAction] = []
    if not root.is_dir():
        return actions
    for dirpath, dirnames, _filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        actions.extend(plan_download_copies(dirpath))
    return actions


def collapse_in_tree(root, min_age_seconds: int = 0,
                     keep_differing: bool = False) -> List[CollapseAction]:
    """Plan collapse actions for every directory under root (recursive).

    Covers (N)-rename families and identical-content '_N' duplicates.
    Hidden folders are pruned (see download_copies_in_tree).
    """
    root = Path(root)
    actions: List[CollapseAction] = []
    if not root.is_dir():
        return actions
    for dirpath, dirnames, _filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        actions.extend(plan_collapse(
            dirpath, min_age_seconds=min_age_seconds,
            keep_differing=keep_differing,
        ))
        actions.extend(plan_underscore_duplicates(
            dirpath, min_age_seconds=min_age_seconds,
        ))
    return actions


def format_actions(actions: List[CollapseAction]) -> str:
    """Human-readable plan for printing."""
    if not actions:
        return "Nothing to collapse."
    lines = []
    for a in actions:
        if a.kind == "rename":
            lines.append(f"  RENAME {a.path} → {a.target.name}")
        else:
            lines.append(f"  DELETE {a.path}")
    return "\n".join(lines)


def apply_collapse(actions: List[CollapseAction], dry_run: bool = False) -> dict:
    """Apply a collapse plan. Returns stats {"renamed", "deleted"}."""
    stats = {"renamed": 0, "deleted": 0}
    for a in actions:
        if dry_run:
            if a.kind == "rename":
                logger.info("[DRY-RUN] Would rename %s → %s", a.path, a.target.name)
            else:
                logger.info("[DRY-RUN] Would delete %s", a.path)
            continue
        try:
            if a.kind == "rename":
                if not a.target:
                    continue
                a.target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(a.path, a.target)
                logger.info("Renamed %s → %s", a.path, a.target.name)
                stats["renamed"] += 1
            elif a.kind == "delete":
                a.path.unlink(missing_ok=True)
                logger.info("Deleted %s", a.path)
                stats["deleted"] += 1
        except OSError as e:
            logger.error("Collapse action failed for %s: %s", a.path, e)
    return stats
