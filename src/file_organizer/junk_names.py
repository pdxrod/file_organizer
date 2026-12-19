"""junk_names — the filenames the December-2026 organizer flood left behind.

Single source of truth for the junk-name families. The cleanup tools
(tools/cleanup_pass2.py) and the live filters (phone_pull, phone_sync)
agree on these so that the flood can never be copied around again:

  - Sphinx / PyTorch docs copies: *.rst.txt, *.rst_N.txt, *.rst.html,
    *.rst_N.html, torch.*.html, FXE0007_*.html/txt
  - router hash names: 001207c29d34d15e_0
  - phone-app internals: events*.jsonl, *.ldb, LOG*.old, *.database_uuid,
    .nomedia, .pull_list, CURRENT*, Cookies*, LOCK*
  - Proton sync-conflict stamps: 'x (# Edit conflict 2026-11-19 AbC123x #).jpg'

is_junk_name() matches FILE names only. JUNK_DIR_NAMES are the Sphinx
build folders that should be skipped entirely wherever they appear.
"""

import re

_HASH = re.compile(r"^[0-9a-f]{12,}_\d+$")
_RST_TXT = re.compile(r"^.*\.rst(?:_\d+)?\.txt$")
_RST_HTML = re.compile(r"^.*\.rst(?:_\d+)?\.html$")
_TORCH_HTML = re.compile(r"^torch\..*\.html$", re.I)
_FXE = re.compile(r"^FXE\d+_.*\.(html|txt)$")
_EDIT_CONFLICT = re.compile(
    r".*\(# Edit conflict \d{4}-\d{2}-\d{2} [A-Za-z0-9]{6,12} #\).*"
)
_EVENTS = re.compile(r"^events.*\.jsonl$")
_LDB = re.compile(r"^.*\.ldb$")
_LOG_OLD = re.compile(r"^LOG.*\.old$")
_DB_UUID = re.compile(r"^.*\.database_uuid$")
_NOMEDIA = re.compile(r"^(_\d+)?\.nomedia$")
_PULL_LIST = re.compile(r"^(_\d+)?\.pull_list$")
_CURRENT = re.compile(r"^CURRENT(_\d+)?$")
_COOKIES = re.compile(r"^Cookies.*$")
_LOCK = re.compile(r"^LOCK(_\d+)?$")

JUNK_NAME_RES = (
    _HASH,
    _RST_TXT,
    _RST_HTML,
    _TORCH_HTML,
    _FXE,
    _EDIT_CONFLICT,
    _EVENTS,
    _LDB,
    _LOG_OLD,
    _DB_UUID,
    _NOMEDIA,
    _PULL_LIST,
    _CURRENT,
    _COOKIES,
    _LOCK,
)

JUNK_DIR_NAMES = frozenset(
    {"_sources", "_modules", "_static", "_images", "generated"}
)

JUNK_DEPTH0_RES = (
    # Browser/profile families that ALSO exist inside real databases
    # (e.g. Bitcoin's LevelDB CURRENT/LOCK/*.ldb) — junk only when they
    # sit loose at the top of a folder, never nested inside a project.
    _CURRENT,
    _LOCK,
    _LDB,
    _DB_UUID,
)


def is_junk_name(name: str) -> bool:
    """True when `name` (a file name, no path) is flood junk."""
    return any(rx.match(name) for rx in JUNK_NAME_RES)


def is_deep_junk_name(name: str) -> bool:
    """Junk families that stay junk at any depth (excludes the
    depth-0-only families in JUNK_DEPTH0_RES)."""
    return any(
        rx.match(name) for rx in JUNK_NAME_RES if rx not in JUNK_DEPTH0_RES
    )
