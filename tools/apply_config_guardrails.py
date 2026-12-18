#!/usr/bin/env python3
"""apply_config_guardrails.py — lock down a file_organizer config.yaml.

Applies the same guardrails that were applied on rod's MacBook Air after
the December 2026 organizer incident, to any other machine's config:

  - router off (plus its deepseek/ocr sub-flags off)
  - ~/dev removed from the sync pairs (two-way and one-way)
  - empty_folder_patterns trimmed to .tmp*/tmp/cache (stops the
    delete-everything-in-build/dist/vendor behaviour)
  - misc <-> Proton misc becomes ONE-WAY (computer -> Proton), so junk
    staged on another machine cannot flow back into ~/misc
  - phone_pull.include_extensions set to media/documents only, and
    .rst.txt/.html/.js/.json/.ldb added to exclude_extensions, so the
    torrent of programming files can never be pulled off the phone again
  - phone_pull.staging_map gets Music -> MAIN_DRIVE/Music (when the key
    exists and is empty)
  - max_drive_usage_percent 90 -> 80
  - v2-format extras: auto_git false, CLIP/semantic categories off

Usage:
  python3 apply_config_guardrails.py [config.yaml ...]

If no path is given it looks for ./config.yaml. Each file is backed up
to <path>.bak-<timestamp> before editing, and a per-change report is
printed. Re-running is safe: already-applied changes are reported as
skipped.
"""

import re
import shutil
import sys
import time
from pathlib import Path

INCLUDE_EXTS = (
    ".jpg .jpeg .png .gif .webp .heic .mp4 .mov .mp3 .m4a .wav "
    ".pdf .txt .md .csv .xlsx .doc .docx"
).split()

EXCLUDE_ADD = [".rst.txt", ".html", ".js", ".json", ".ldb"]


def _quote(s: str, quoted: bool) -> str:
    return '"' + s + '"' if quoted else s


def try_replace(text, old, new, label, report):
    n = text.count(old)
    if n == 1:
        report.append(f"APPLIED  {label}")
        return text.replace(old, new)
    report.append(f"SKIPPED  {label} ({n} match(es), left as-is)")
    return text


def remove_dev_pairs(text, label, report):
    """Drop every '- folders:' block whose two entries mention MAIN_DRIVE/dev."""
    lines = text.split("\n")
    out, removed = [], 0
    i = 0
    while i < len(lines):
        if lines[i].strip() == "- folders:":
            nxt = "\n".join(lines[i + 1:i + 3])
            if "MAIN_DRIVE/dev" in nxt:
                removed += 1
                i += 3
                continue
        out.append(lines[i])
        i += 1
    if removed:
        report.append(f"APPLIED  {label} (removed {removed} block(s))")
    else:
        report.append(f"SKIPPED  {label} (none found)")
    return "\n".join(out)


def trim_empty_patterns(text, label, report):
    """Keep only .tmp* / tmp/cache inside empty_folder_patterns."""
    lines = text.split("\n")
    out, in_sec = [], False
    for ln in lines:
        stripped = ln.strip()
        if not in_sec and stripped == "empty_folder_patterns:":
            in_sec = True
            out.append(ln)
            continue
        if in_sec:
            if ln and not ln[0].isspace() and not stripped.startswith("-"):
                in_sec = False  # next top-level key — section ends
            elif ".tmp*" in ln or "tmp/cache" in ln:
                out.append(ln)
                continue
            elif stripped.startswith("-"):
                continue  # drop entry
        if not in_sec:
            out.append(ln)
    result = "\n".join(out)
    # Verify only the section's own entries (up to the next top-level key).
    sec = result.split("empty_folder_patterns:", 1)[1]
    entries = []
    for l in sec.split("\n")[1:]:
        s = l.strip()
        if not s:
            continue
        if l and not l[0].isspace() and not s.startswith("-"):
            break
        if s.startswith("-"):
            entries.append(s)
    ok = ({s.replace('"', '') for s in entries} == {"- .tmp*", "- tmp/cache"}
          and len(entries) == 2)
    if ok:
        report.append("APPLIED  empty_folder_patterns trimmed")
        return result
    report.append(f"SKIPPED  empty_folder_patterns (now: {entries[:6]})")
    return text


def one_way_misc(text, label, report):
    """Remove misc from sync_pairs and add MAIN_DRIVE/misc -> PROTON_DRIVE/misc
    to one_way_pairs (when it isn't already there)."""
    one_way = text.split("one_way_pairs:", 1)[1]
    # End of the one_way_pairs section: the next top-level key (col 0,
    # no leading '-').
    m = re.search(r"\n(?=[a-zA-Z_][a-zA-Z_0-9]*:)", one_way)
    section = one_way if m is None else one_way[:m.start()]
    changed = False
    if "MAIN_DRIVE/misc" not in section:
        for block in ("\n- folders:\n  - MAIN_DRIVE/misc\n  - PROTON_DRIVE/misc",
                      '\n- folders:\n  - "MAIN_DRIVE/misc"\n  - "PROTON_DRIVE/misc"'):
            if block in text.split("one_way_pairs:", 1)[0]:
                text = text.replace(block, "", 1)
                changed = True
                break
        if '"MAIN_DRIVE' in text:
            new_block = ('\n  - folders:\n      - "MAIN_DRIVE/misc"\n'
                         '      - "PROTON_DRIVE/misc"')
        else:
            new_block = ("\n- folders:\n  - MAIN_DRIVE/misc\n"
                         "  - PROTON_DRIVE/misc")
        text = text.replace("one_way_pairs:" + section,
                            "one_way_pairs:" + section + new_block, 1)
        changed = True
    if changed:
        report.append("APPLIED  misc pair is now one-way (computer -> Proton)")
    else:
        report.append("SKIPPED  misc one-way (already applied)")
    return text


def phone_pull_edits(text, report):
    """include_extensions / exclude_extensions / staging_map for the
    phone_pull section (first occurrences after 'phone_pull:')."""
    pp_at = text.index("phone_pull:") if "phone_pull:" in text else 0
    tail = text[pp_at:]

    # include_extensions: []  (any indentation)
    m = re.search(r"^([ ]+)include_extensions: \[\]$", tail, re.M)
    if m:
        indent = m.group(1)
        quoted = '"MAIN_DRIVE' in text
        entries = "\n".join(
            f'{indent}  - {_quote(e, quoted)}' for e in INCLUDE_EXTS
        )
        tail = tail.replace(m.group(0),
                            f"{indent}include_extensions:\n{entries}", 1)
        report.append("APPLIED  phone_pull.include_extensions set")
    else:
        report.append("SKIPPED  include_extensions (not '[]' — already set?)")

    # exclude_extensions additions — first list after 'phone_pull:'
    m = re.search(r"^([ ]+)exclude_extensions:$", tail, re.M)
    if m:
        indent = m.group(1)
        rest = tail[m.end():]
        entry_pat = [re.compile(r"^" + indent + r"  - (\S.*)$", re.M),
                     re.compile(r"^" + indent + r"- (\S.*)$", re.M)]
        rest_lines = rest.split("\n")
        start = 0
        while start < len(rest_lines) and not rest_lines[start].strip():
            start += 1
        block_lines = []
        for line in rest_lines[start:]:
            if any(ep.match(line) for ep in entry_pat):
                block_lines.append(line)
            else:
                break
        quoted = any('"' in bl for bl in block_lines)
        added = [e for e in EXCLUDE_ADD if e not in "\n".join(block_lines)]
        if block_lines:
            first = block_lines[0]
            entry_indent = first[:len(first) - len(first.lstrip())]
        else:
            entry_indent = indent + "  "
        for e in added:
            block_lines.append(f'{entry_indent}- {_quote(e, quoted)}')
            report.append(f"APPLIED  exclude_extensions += {e}")
        old_block = m.group(0) + "\n".join(
            rest_lines[:start + len(block_lines) - len(added)]
        )
        new_block = m.group(0) + "\n".join(rest_lines[:start] + block_lines)
        if old_block in tail:
            tail = tail.replace(old_block, new_block, 1)
    else:
        report.append("SKIPPED  exclude_extensions (no list after phone_pull:)")
    text = text[:pp_at] + tail

    if "staging_map: {}" in text:
        text = text.replace(
            "staging_map: {}",
            "staging_map:\n    Music: MAIN_DRIVE/Music", 1)
        report.append("APPLIED  staging_map: Music -> MAIN_DRIVE/Music")
    return text


def process(path: Path) -> None:
    print(f"\n=== {path} ===")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        print(f"cannot read: {e}")
        return
    is_v2 = "config_version:" not in text
    report = []
    backup = f"{path}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.copy2(path, backup)
    print(f"backup -> {backup}")

    text = try_replace(
        text, "router:\n  enabled: true\n  action: move",
        "router:\n  enabled: false\n  action: move",
        "router.enabled -> false", report)
    text = try_replace(text, "  deepseek:\n    enabled: true",
                       "  deepseek:\n    enabled: false",
                       "router.deepseek.enabled -> false", report)
    text = try_replace(text, "  ocr:\n    enabled: true",
                       "  ocr:\n    enabled: false",
                       "router.ocr.enabled -> false", report)
    text = try_replace(text, "max_drive_usage_percent: 90",
                       "max_drive_usage_percent: 80",
                       "max_drive_usage_percent -> 80", report)
    text = try_replace(
        text,
        "\n  - folder: MAIN_DRIVE/dev/misc\n    kinds:\n    - code\n    - data"
        "\n    patterns:\n    - '*.rst.txt'\n    - '*.rst'",
        "", "misc_folders dev/misc entry removed", report)
    text = remove_dev_pairs(text, "dev sync pairs removed", report)
    text = one_way_misc(text, "misc pair one-way", report)
    text = trim_empty_patterns(text, "", report)
    text = phone_pull_edits(text, report)
    if is_v2:
        text = try_replace(text, "auto_git: true", "auto_git: false",
                           "auto_git -> false", report)
        text = try_replace(text, "  use_clip: true", "  use_clip: false",
                           "use_clip -> false", report)
        text = try_replace(text, "ml_content_analysis:\n  enabled: true",
                           "ml_content_analysis:\n  enabled: false",
                           "ml_content_analysis.enabled -> false", report)
    path.write_text(text, encoding="utf-8")
    for line in report:
        print("  " + line)
    print("done.")


def main() -> int:
    paths = [Path(a) for a in sys.argv[1:]] or [Path("config.yaml")]
    for p in paths:
        if not p.exists():
            print(f"not found: {p}")
            continue
        process(p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
