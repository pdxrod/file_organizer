"""router.py — the deep router: works out where a file should go from its
NAME and its CONTENTS, then moves it there.

Categories come from config: the keys of router.target_folders ARE the
categories, each mapped to its folder. The template ships a generic set
(documents, pictures, videos, music, development, misc); users add any
category they want (e.g. 'political' -> ~/pol) or drop ones they don't.
Built-in recognition (extension fast paths, keyword tiers, scene labels,
DeepSeek descriptions) runs only for categories that are actually
configured — a file that would land in an unconfigured bucket goes to
misc instead. User-defined categories get keyword hints from
router.keywords.<name> (words or short phrases matched in names and
extracted text) and reach DeepSeek through the configured category list.

Year subfolders: files in year-subfolder categories whose YEAR can be
read from the name (20260914_…, 01-06-18-…, 'Gaza 2024_…') or the
content (OCR'd '…2019…') land in <target>/<year>/ (e.g. ~/pol/2019,
~/Pictures/2018, ~/Videos/2026); files with no readable year stay flat in
the target. router.year_subfolders / year_subfolder_categories tune this.

Decision cascade, cheapest first:
    1. extension fast path          (music; code -> dev family)
    2. filename keyword signals     (political / ml / development)
    3. extracted content signals    (text files, PDFs, OCR'd media,
                                     document-looking pictures)
    4. DeepSeek API batch           (only for text-bearing files rules
                                     couldn't decide; batched, capped)
    5. fallback by extension        (pictures / videos / documents / misc)

Every decision is persisted in router_state.json so re-runs skip what is
already decided and `route --undo` can put files back. Moves are
collision-safe: a same-named file with different content is never
overwritten — the original is kept and the incoming file is moved as
`name_1.ext` / `name_2.ext` (counter just before the extension). Names
that end in a trailing ` (N)` after the extension (`foo.m4a (1)`, made
by Android copies) are normalised to the plain or `_N` form on the way.
Duplicates (same content already in the target folder) are DELETED — the
copy in the sorted folder is the survivor, the incoming copy goes away.

Every moved file also gets soft links in the organized/ folder (by
keyword from its final name, e.g. organized/vienna/01-06-18-….jpg →
~/Pictures/2018/01-06-18-….jpg); route-undo removes them again.

Safety: dotfiles, symlinks, excluded patterns, files already inside a
target folder, and the file_organizer checkout itself are never touched.
"""

import fnmatch
import hashlib
import json
import logging
import os
import re
import shutil
import time
from pathlib import Path
from typing import Optional

from file_organizer.config import find_project_root
from file_organizer.credential_guard import file_contains_secret
from file_organizer.extractor import (
    Extractor, TEXT_EXTS, IMAGE_EXTS, VIDEO_EXTS, HTML_EXTS, OFFICE_EXTS,
)
from file_organizer.rename_family import (
    plan_download_copies, plan_trailing_counter_fixes,
    strip_trailing_counter, next_free_name, normalize_copy_counter,
)
from file_organizer.deepseek_client import DeepSeekClient, CATEGORIES
from file_organizer.common_words import COMMON_ENGLISH_WORDS

logger = logging.getLogger(__name__)

STATE_VERSION = 1

MUSIC_EXTS = {
    ".mp3", ".m4a", ".m4p", ".flac", ".wav", ".aac", ".ogg", ".wma",
    ".aiff", ".aif", ".opus",
}
CODE_EXTS = {
    ".py", ".js", ".ts", ".jsx", ".tsx", ".rb", ".php", ".java", ".c",
    ".cpp", ".h", ".hpp", ".rs", ".go", ".swift", ".kt", ".kts", ".sh",
    ".bash", ".zsh", ".fish", ".ex", ".exs", ".erl", ".hrl", ".clj",
    ".cljs", ".hs", ".nim", ".zig", ".sql", ".css", ".scss", ".sass",
    ".less", ".json", ".xml", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".conf", ".dockerfile", ".lock", ".gradle", ".r", ".rmd", ".ipynb",
    ".el", ".lisp", ".scm", ".lua", ".pl", ".pm", ".asm", ".vbs", ".ps1",
    ".vb", ".cs", ".f", ".f90", ".jl", ".dart", ".groovy", ".m", ".mm",
}
DOC_EXTS = {
    ".pdf", ".doc", ".docx", ".odt", ".rtf", ".pages", ".rtfd",
    ".xls", ".xlsx", ".ods", ".ppt", ".pptx", ".odp", ".csv", ".tsv",
}
ARCHIVE_EXTS = {
    ".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar", ".dmg", ".iso",
    ".pkg", ".deb", ".rpm", ".gpx", ".kml", ".kmz", ".torrent", ".apk",
}

# router.misc_folders kinds: which extensions each kind matches.
# "data" is special — files with no extension at all (binary blobs).
_MISC_KINDS = {
    "code": CODE_EXTS | HTML_EXTS,
    "documents": DOC_EXTS | TEXT_EXTS | OFFICE_EXTS | {".pdf"},
    "images": IMAGE_EXTS,
    "videos": VIDEO_EXTS,
    "music": MUSIC_EXTS,
    "archives": ARCHIVE_EXTS,
    "data": None,
}

# In-progress download suffixes — never route these.
_IN_PROGRESS_SUFFIXES = (
    ".crdownload", ".part", ".download", ".tmp", ".temp", ".partial",
)

# ── content rename ────────────────────────────────────────────────────
# Stems that look auto-generated (digits only, camera counters, WhatsApp
# media, timestamp screenshots, …). Only these are ever renamed from OCR
# text; anything with a human-made name is left alone.
_GENERIC_STEM_PATTERNS = [
    re.compile(r"^\d{1,8}$"),                          # 4665
    re.compile(r"^img[-_]\d{8,}[-_]wa\d+$", re.I),     # IMG-20240219-WA0000
    re.compile(r"^screenshot[-_]?[0-9_-]+$", re.I),    # Screenshot_20250831…
    re.compile(r"^dscn?\d{4,}$", re.I),                # DSC01234 / DCN…
    re.compile(r"^received_\d+$", re.I),               # received_1061…
    re.compile(r"^messenger_creation_[0-9a-f-]+$", re.I),
    re.compile(r"^file_[0-9a-f]{16,}$", re.I),         # file_0000…bde4
    re.compile(r"^photo(-|_)?\d*$", re.I),             # photo, photo-2
    re.compile(r"^\d{1,8}\s*\(#.*#\)$"),              # 5079 (# Edit conflict … #)
    re.compile(r"^latest([-_ ]?\d*)?$", re.I),         # latest, latest_16
    re.compile(r"^unnamed([-_ ]?\d*)?$", re.I),        # unnamed, unnamed_2
]

# File types whose CONTENT can supply a better name: images via OCR,
# text/PDF/office via plain extraction. Code files are excluded — their
# first line is source, not a name.
_RENAME_EXTS = (IMAGE_EXTS | TEXT_EXTS | HTML_EXTS | OFFICE_EXTS
                | DOC_EXTS) - CODE_EXTS

# Words that never START a name built from OCR text.
_NAME_STOPWORDS = {
    "the", "a", "an", "of", "and", "to", "in", "on", "at", "is", "are",
    "with", "for", "from", "by", "or", "it", "as", "be",
    "this", "that", "not", "but", "if", "so", "https", "http", "www",
    "com", "png", "jpg", "jpeg",
}

# The ~4500 most frequent English words, lowercased — slugs skip them so
# the words that carry meaning ('genocide', 'jessesingal') survive.
_COMMON_LOWER = {w.lower() for w in COMMON_ENGLISH_WORDS}

# Filler the 4500-word list misses: connectives, interjections and URL
# fragments that would otherwise leak into filenames.
_EXTRA_FILLER = {
    "because", "really", "com", "www", "https", "http", "co", "uk",
    "org", "net",
}


def _html_title(path: Path) -> str:
    """The <title> of a saved HTML page, or '' when absent."""
    try:
        head = path.read_text(encoding="utf-8", errors="ignore")[:200000]
    except OSError:
        return ""
    m = re.search(r"<title[^>]*>(.*?)</title>", head, re.I | re.S)
    if not m:
        return ""
    return re.sub(r"\s+", " ", m.group(1)).strip()


def _name_from_text(text: str, max_len: int = 48) -> str:
    """A lowercase slug from the most meaningful words of OCR/extracted
    text.

    Word order is the text order; the slug stops before it would exceed
    max_len characters. Digit-only and one-letter tokens (OCR noise like
    '17:54', 'A', '2') are dropped, as are the ~4500 most common English
    words ('because', 'really', …) and a leading stopword.
    """
    if not text:
        return ""
    words = []
    for token in re.split(r"[^A-Za-z0-9']+", text):
        t = token.replace("'", "").lower()
        if not t or t.isdigit() or len(t) == 1:
            continue
        if not re.search(r"[a-z]", t):
            continue
        if t in _COMMON_LOWER or t in _EXTRA_FILLER:
            continue
        if not words and t in _NAME_STOPWORDS:
            continue
        words.append(t)
    parts = []
    length = 0
    for t in words:
        add = len(t) + (1 if parts else 0)
        if parts and length + add > max_len:
            break
        parts.append(t)
        length += add
    return "-".join(parts)

# ── keyword tiers ─────────────────────────────────────────────────────
# STRONG words/phrases: one hit decides. WEAK: need two distinct hits.
# Phrases with spaces are matched as substrings of the (lowercased) text;
# single words are matched on word boundaries. "ml"/"war" live in the weak
# tier so a stray letter pair can't decide on its own; "ai"/"training"
# proved too common in everyday prose and count for nothing.

_POLITICAL_STRONG_WORDS = [
    "gaza", "palestine", "palestinian", "israel", "israeli", "hamas",
    "hezbollah", "iran", "iraq", "syria", "afghanistan", "taliban",
    "ukraine", "ukrainian", "russia", "russian", "putin", "zelensky",
    "zelenskyy", "kremlin", "moscow", "nato", "trump", "biden", "harris",
    "musk", "starmer", "sunak", "corbyn", "farage", "macron", "scholz",
    "merkel", "assad", "saddam", "hussein", "gaddafi", "qaddafi",
    "osama", "qaeda", "isis", "houthi", "houthis", "yemen", "lebanon",
    "kurdish", "kurdistan", "kurds", "armenia", "azerbaijan", "chechnya",
    "serbia", "kosovo", "bosnia", "milosevic", "tito", "yugoslavia",
    "brexit", "tory", "tories", "maga", "wikileaks", "assange", "snowden",
    "epstein", "mossad", "cia", "fbi", "kgb", "nsa", "mi6", "genocide",
    "apartheid", "zionism", "zionist", "antisemitism", "anti-semitism",
    "fascism", "fascist", "communism", "communist", "marxism", "marxist",
    "antiracism", "anti-racism", "hatecrimes", "hate-crimes", "woke",
    "censorship", "propaganda", "geopolitics", "geopolitical", "diplomacy",
    "diplomat", "ceasefire", "sanctions", "election", "elections",
    "referendum", "congress", "senate", "parliament", "presidency",
    "presidential", "protest", "protests", "uprising", "coup",
    "revolution", "whistleblower", "espionage", "spying",
    # Indigenous rights / asylum politics (e.g. Australian history).
    "aborigine", "aboriginal", "aborigines", "indigenous",
    "manus", "nauru",
]
_POLITICAL_STRONG_PHRASES = [
    "prime minister", "secretary of state", "foreign affairs",
    "foreign policy", "state department", "white house", "downing street",
    "war crime", "war crimes", "human rights", "hate crime", "hate speech",
    "climate crisis", "net zero", "extinction rebellion", "supreme court",
    "un security council", "election interference", "border wall",
    "gun control", "vaccine mandate",
    "boat people", "asylum seeker", "asylum seekers",
    "stolen generation", "stolen generations", "native title",
    "detention centre", "detention center",
]
_POLITICAL_WEAK_WORDS = [
    "war", "wars", "politics", "political", "politician", "government",
    "policy", "policies", "freedom", "liberty", "rights", "ideology",
    "democracy", "dictatorship", "authoritarian", "totalitarian",
    "soviet", "pentagon", "military", "army", "navy", "troops", "soldiers",
    "invasion", "bombing", "airstrike", "missiles", "hostage", "captives",
    "torture", "corruption", "scandal", "lobbying", "campaign", "mayor",
    "governor", "lawmaker", "legislation", "abortion", "feminism",
    "feminist", "gender", "diversity", "carbon", "emissions", "pandemic",
    "lockdown", "vaccine", "vaccines", "constitution", "amendment",
    "citizenship", "immigrant", "immigration", "refugee", "refugees",
    "asylum", "candidate", "candidates", "ballot", "electorate",
    "diplomatic", "negotiations", "treaty", "alliance", "coalition",
]

_ML_STRONG_WORDS = [
    "tensorflow", "pytorch", "keras", "scikit", "sklearn", "neural",
    "transformer", "transformers", "llm", "llms", "gpt", "chatgpt",
    "deepseek", "llama", "mistral", "alphafold", "bert", "openai",
    "anthropic", "deepmind", "midjourney", "dall-e", "dalle", "jupyter",
    "kaggle", "rnn", "cnn", "lstm", "gan", "perceptron", "backprop",
    "autograd", "finetune", "fine-tune", "fine-tuning", "pretrained",
    "pre-trained", "embeddings", "cuda", "pytorch", "mlops",
]
_ML_STRONG_PHRASES = [
    "machine learning", "deep learning", "neural network", "neural net",
    "language model", "large language model", "reinforcement learning",
    "supervised learning", "unsupervised learning", "gradient descent",
    "stable diffusion", "computer vision", "hugging face", "model weights",
    "training data", "data science", "generative ai", "artificial intelligence",
]
# "ai" and "training" were dropped from the weak tier: they appear in
# everyday prose (a diary can mention an "ai friend" and a "training"
# day) and must never decide — not even as a pair.
_ML_WEAK_WORDS = [
    "ml", "gpu", "nvidia", "inference", "attention", "tokens",
    "tokenizer", "diffusion", "gemini", "claude", "copilot", "notebook",
    "pandas", "numpy", "matplotlib", "dataset", "datasets",
    "weights", "neuron", "neurons", "classifier", "prediction",
]

_DEV_STRONG_WORDS = [
    "rails", "django", "flask", "elixir", "erlang", "node", "javascript",
    "typescript", "react", "vue", "kotlin", "xcode", "docker", "kubernetes",
    "postgres", "mysql", "sqlite", "redis", "nginx", "github", "bitbucket",
    "gitlab", "devops", "webpack", "npm", "laravel", "rubygems",
    "gemfile", "backend", "frontend", "database", "deployment", "debugging",
    "refactoring", "codebase", "sass", "tailwind", "rust", "golang",
    "swiftui", "android", "ios", "mobile", "cli", "rest", "graphql",
    "socket", "websocket", "api", "apis", "sdk", "framework", "library",
    "compiler", "interpreter", "debugger", "profiler", "container",
    "microservice", "serverless", "terraform", "ansible", "jenkins",
]
_DEV_STRONG_PHRASES = [
    "ruby on rails", "web app", "web development", "software development",
    "app development", "version control", "unit test", "integration test",
    "continuous integration", "design pattern", "data structure",
    "operating system", "linux kernel", "command line", "source code",
]

# Media files whose NAME says they're pictures of documents.
_DOCNAME_WORDS = [
    "receipt", "invoice", "ticket", "e-ticket", "certificate", "cert",
    "letter", "form", "resume", "cv", "contract", "agreement", "statement",
    "payslip", "insurance", "prescription", "appointment", "passport",
    "visa", "licence", "license", "permit", "deed", "identity", "id-card",
    "idcard", "registration", "confirmation", "booking", "itinerary",
]

# Words found in OCR'd text of media that mean the picture/video is really
# a document — a property listing, a bill, a form. One hit decides.
_DOC_CONTENT_WORDS = [
    "apartment", "apartments", "condominium", "condo", "realtor",
    "real estate", "property", "properties", "listing", "listings",
    "for sale", "for rent", "for lease", "rental", "landlord", "landlady",
    "tenant", "tenancy", "lease", "leasehold", "mortgage", "deposit",
    "bedroom", "bedrooms", "ensuite", "furnished", "unfurnished",
    "floorplan", "floor plan", "square feet", "sq ft", "sqft", "sqm",
    "price guide", "auction", "inspection", "strata", "estate agent",
    "letting", "sublet", "shared house", "housemate", "flatmate",
]

# ── year helpers ─────────────────────────────────────────────────────
# A year comes from (1) the filename, (2) extracted text/OCR. Files with
# no readable year stay flat in their category target — mtime is never
# used (a file created in 2026 can show a 2019 document, and the wrong
# year would mislabel the folder).
_LEADING_8DIGIT = re.compile(r"^(\d{8})(?:\D|$)")
_LEADING_2DIGIT_YEAR = re.compile(
    r"^(\d{1,2})[-_.](\d{1,2})[-_.](\d{2})(?:\D|$)"
)
_FULL_DATE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})[-_.](\d{1,2})[-_.](\d{1,2})(?!\d)"
)
_BARE_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")


def _valid_ymd(y: int, m: int, d: int) -> bool:
    return 1970 <= y <= 2100 and 1 <= m <= 12 and 1 <= d <= 31


def _year_from_name(name: str) -> Optional[str]:
    """Year read from a filename, or None. Handles YYYYMMDD prefixes,
    YYYY-MM-DD dates, bare years (Gaza 2024_…) and DD-MM-YY style
    leading dates (01-06-18-vienna-… -> 2018)."""
    if not isinstance(name, str) or not name:
        return None
    m = _LEADING_8DIGIT.match(name)
    if m:
        y, mo, d = int(m.group(1)[:4]), int(m.group(1)[4:6]), \
            int(m.group(1)[6:8])
        if _valid_ymd(y, mo, d):
            return str(y)
    m = _LEADING_2DIGIT_YEAR.match(name)
    if m:
        a, b, yy = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= a <= 31 and 1 <= b <= 12:
            y = 2000 + yy if yy <= (time.localtime().tm_year % 100) \
                else 1900 + yy
            return str(y)
    m = _FULL_DATE.search(name)
    if m and _valid_ymd(int(m.group(1)), int(m.group(2)), int(m.group(3))):
        return m.group(1)
    m = _BARE_YEAR.search(name)
    if m:
        y = int(m.group(1))
        if 1970 <= y <= 2100:
            return str(y)
    return None


def _year_from_text(text: str) -> Optional[str]:
    """Year read from extracted text/OCR, or None."""
    if not isinstance(text, str) or not text:
        return None
    m = _FULL_DATE.search(text)
    if m and _valid_ymd(int(m.group(1)), int(m.group(2)), int(m.group(3))):
        return m.group(1)
    m = _BARE_YEAR.search(text)
    if m:
        y = int(m.group(1))
        if 1970 <= y <= 2100:
            return str(y)
    return None


_MONTH_NAME_DATE = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
    r"\s+(\d{1,2}),?\s+((?:19|20)\d{2})\b",
    re.I,
)
_BARE_8DIGIT_DATE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})(0[1-9]|1[0-2])([0-2]\d|3[01])(?!\d)"
)
_MONTH_NUM = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
              "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}


def _date_prefix(text: str) -> str:
    """'YYYYMMDD' from the first full date in extracted text, or ''.

    Covers 2025-10-06, 20251006 and 'Oct 6, 2025'. Used to prefix a
    renamed file whose own name carries no date, so the year pass can
    sort it into <root>/<year>/.
    """
    if not isinstance(text, str):
        return ""
    m = _FULL_DATE.search(text)
    if m and _valid_ymd(int(m.group(1)), int(m.group(2)), int(m.group(3))):
        return f"{m.group(1)}{int(m.group(2)):02d}{int(m.group(3)):02d}"
    m = _BARE_8DIGIT_DATE.search(text)
    if m and _valid_ymd(int(m.group(1)), int(m.group(2)), int(m.group(3))):
        return f"{m.group(1)}{m.group(2)}{m.group(3)}"
    m = _MONTH_NAME_DATE.search(text)
    if m:
        y = int(m.group(3))
        mo = _MONTH_NUM[m.group(1)[:3].lower()]
        d = int(m.group(2))
        if _valid_ymd(y, mo, d):
            return f"{y}{mo:02d}{d:02d}"
    return ""

# Vision scene-classifier labels (extract.swift) that suggest a political
# photo/video even when there is no readable text in it. Matched as
# substrings of the lowercased label, e.g. "military_uniform 0.82".
_POLITICAL_SCENE_WORDS = [
    "military", "soldier", "tank", "warplane", "warship", "weapon",
    "firearm", "gun", "missile", "army", "naval", "uniform", "camouflage",
    "camo", "riot", "protest", "demonstration", "crowd", "march",
    "parade", "police", "flag", "banner", "candidate", "podium",
    "election", "rally", "government", "capitol", "parliament", "un",
]


def _lower_stem(name: str) -> str:
    """Stem of a filename, lowercased, separators and camelCase split."""
    stem = re.sub(r"[-_.,;:!?()\[\]{}]+", " ", name).lower()
    stem = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", stem)  # camelCase
    return stem


def _suffix(name: str) -> str:
    """Extension of a filename, ignoring a trailing ' (N)' copy counter:
    '01 Unnamed Track 1.m4a (1)' → '.m4a' (pathlib would say '.m4a (1)')."""
    return Path(strip_trailing_counter(name)).suffix.lower()


class Router:
    """Classifies files into the configured categories and moves them."""

    def __init__(self, config, deepseek: Optional[DeepSeekClient] = None,
                 extractor: Optional[Extractor] = None):
        self.config = config
        raw = config.raw_config.get("router") or {}
        self.enabled = bool(raw.get("enabled", False))
        self.action = raw.get("action", "move")
        if self.action not in ("move", "copy"):
            self.action = "move"

        # Targets: config only — nothing is hardcoded. The KEYS of
        # target_folders ARE the categories: users add, remove or rename
        # them as they like. A category with an empty path is disabled,
        # and _apply_entry reports a decision with no target as "no
        # target folder configured" instead of moving the file
        # somewhere surprising.
        resolved_targets = raw.get("target_folders") or {}
        self.targets = {}
        for cat, val in resolved_targets.items():
            cat = str(cat).strip().lower()
            if not cat:
                continue
            self.targets[cat] = Path(
                config._resolve_path(val) if val else ""
            ).expanduser()
        # Categories that really have a home. Built-in recognition
        # (keyword tiers, scene labels, extension fast paths) only runs
        # for categories in this set — a file that would land in an
        # unconfigured bucket goes to misc instead.
        self._active = {
            cat for cat, t in self.targets.items()
            if str(t) not in ("", ".")
        }

        self.route_roots = [
            Path(config._resolve_path(p)).expanduser()
            for p in (raw.get("route_roots") or [])
        ]
        self.watch_folders = [
            Path(config._resolve_path(p)).expanduser()
            for p in (raw.get("watch_folders") or [])
        ]
        self.watch_on_cycles = bool(raw.get("watch_on_cycles", True))

        # Content-rename roots: the folders 'rename-by-content' sweeps
        # for generic-named files. Defaults to the pictures, political
        # and documents targets.
        rename_raw = raw.get("rename_folders")
        if rename_raw:
            self.rename_folders = [
                Path(config._resolve_path(p)).expanduser()
                for p in rename_raw
            ]
        else:
            self.rename_folders = [
                self.targets.get(c)
                for c in ("pictures", "political", "documents")
                if self.targets.get(c)
                and str(self.targets.get(c)) not in ("", ".")
            ]

        # Year-sort roots: 'tidy' moves dated files from these folders
        # into <root>/<year>/. Defaults to the political, pictures,
        # videos and documents targets.
        yr_raw = raw.get("year_folders")
        if yr_raw:
            self.year_folders = [
                Path(config._resolve_path(p)).expanduser() for p in yr_raw
            ]
        else:
            self.year_folders = [
                self.targets.get(c)
                for c in ("political", "pictures", "videos", "documents")
                if self.targets.get(c)
                and str(self.targets.get(c)) not in ("", ".")
            ]

        # Tidy excludes: './organize tidy' never touches these folders
        # (or anything inside them). They also gate the rename and
        # year passes.
        tidy_cfg = self.config.raw_config.get("tidy") or {}
        excl_raw = tidy_cfg.get("exclude_folders") or []
        self.tidy_excludes = [
            Path(config._resolve_path(p)).expanduser().resolve()
            for p in excl_raw
        ]

        def _tidy_excluded(root: Path) -> bool:
            rr = root.expanduser().resolve()
            return any(e == rr or e in rr.parents
                       for e in self.tidy_excludes)

        self.rename_folders = [
            r for r in self.rename_folders if not _tidy_excluded(r)
        ]
        self.year_folders = [
            r for r in self.year_folders if not _tidy_excluded(r)
        ]

        # Misc folders: config-defined parking spots for loose files
        # (see router.misc_folders in config_template.yaml). Each entry
        # is {folder, kinds, patterns}; an entry with neither kinds nor
        # patterns is the catch-all — the router's unknown-file bucket,
        # which the misc sweep never moves files INTO.
        misc_cfg = raw.get("misc_folders") or []
        known_kinds = set(_MISC_KINDS)
        self.misc_folders: list = []
        for entry in misc_cfg:
            if not isinstance(entry, dict) or not entry.get("folder"):
                continue
            folder_p = Path(
                config._resolve_path(entry["folder"])
            ).expanduser().resolve()
            # Note: tidy.exclude_folders does NOT apply here. A misc
            # folder is an explicit opt-in destination — excluding e.g.
            # MAIN_DRIVE/dev from tidy must not stop the user from
            # parking loose files in MAIN_DRIVE/dev/misc.
            kinds = [k for k in (entry.get("kinds") or [])
                     if isinstance(k, str)]
            for k in kinds:
                if k not in known_kinds:
                    logger.warning(
                        "router misc_folders: unknown kind %r in %s — "
                        "ignored (known: %s)",
                        k, entry["folder"], ", ".join(sorted(known_kinds)),
                    )
            kinds = [k for k in kinds if k in known_kinds]
            patterns = [p for p in (entry.get("patterns") or [])
                        if isinstance(p, str)]
            self.misc_folders.append({
                "folder": folder_p,
                "kinds": kinds,
                "patterns": patterns,
                "catch_all": not kinds and not patterns,
            })

        # Precompute resolved paths so _excluded stays cheap per file.
        # Empty targets are skipped: Path("").resolve() is the CWD, which
        # would make every file under it look "already placed".
        self._resolved_targets = {}
        for cat, target in self.targets.items():
            if str(target) in ("", "."):
                continue
            try:
                self._resolved_targets[cat] = target.resolve()
            except OSError:
                self._resolved_targets[cat] = target
        self._sweep_roots = set()
        for root in self.route_roots + self.watch_folders:
            try:
                self._sweep_roots.add(root.resolve())
            except OSError:
                self._sweep_roots.add(root)

        # DeepSeek is offered only the categories that really have a
        # home (built-ins first, then user-defined ones in config order),
        # so the model never proposes a bucket the router can't fill.
        self.ds_categories = [
            c for c in CATEGORIES if c in self._active
        ] + [
            c for c in self.targets
            if c not in CATEGORIES and c in self._active
        ]

        ds_cfg = raw.get("deepseek") or {}
        self.ds_enabled = bool(ds_cfg.get("enabled", True))
        self.ds_media_enabled = bool(ds_cfg.get("media_enabled", False))
        # AI naming: when a rename-by-content candidate needs a name,
        # ask DeepSeek — images from the Vision scene labels, text files
        # from their own text.
        self.ai_names = bool(ds_cfg.get("ai_names", False))
        self.min_confidence = float(ds_cfg.get("min_confidence", 0.6))
        self.batch_size = int(ds_cfg.get("batch_size", 20) or 20)
        self.max_ds_calls = int(ds_cfg.get("max_calls_per_run", 50) or 0)
        self.max_chars = int(ds_cfg.get("max_chars_per_file", 1500) or 1500)
        if deepseek is not None:
            self.ds = deepseek
        elif self.ds_enabled:
            self.ds = DeepSeekClient(
                api_key_path=config._resolve_path(
                    ds_cfg.get("api_key_path", "") or ""
                ),
                model=ds_cfg.get("model", "deepseek-chat"),
                timeout_seconds=int(ds_cfg.get("timeout_seconds", 90) or 90),
                categories=self.ds_categories or None,
            )
        else:
            self.ds = None

        ocr_cfg = raw.get("ocr") or {}
        self.ocr_enabled = bool(ocr_cfg.get("enabled", True))
        self.ocr_budget = int(ocr_cfg.get("budget_per_run", 300) or 0)

        self.max_extract_bytes = int(raw.get("max_extract_bytes", 262144))
        self.min_file_size = int(raw.get("min_file_size", 16) or 0)
        self.max_file_size = int(raw.get("max_file_size", 262144000))
        if extractor is not None:
            self.extractor = extractor
        else:
            self.extractor = Extractor(max_extract_bytes=self.max_extract_bytes)

        # Keywords: built-in tiers + config additions. Built-in tiers
        # only decide when their category is active (configured with a
        # real folder) — the call sites gate on self._active — so a file
        # is never classified into a bucket with no home.
        kw = raw.get("keywords") or {}
        self._kw = {
            "political": self._compile(
                _POLITICAL_STRONG_WORDS + list(kw.get("political", [])),
                _POLITICAL_STRONG_PHRASES,
                _POLITICAL_WEAK_WORDS,
            ),
            "ml": self._compile(
                _ML_STRONG_WORDS + list(kw.get("ml", []))
                + list(kw.get("ml_development", [])),
                _ML_STRONG_PHRASES,
                _ML_WEAK_WORDS,
            ),
            "development": self._compile(
                _DEV_STRONG_WORDS + list(kw.get("development", [])),
                _DEV_STRONG_PHRASES,
                [],
            ),
        }
        # User-defined categories: router.keywords.<name> is a list of
        # words or short phrases. One hit in a filename or the extracted
        # text decides the file goes there. Only categories with a real
        # home are armed (an armed category with no target would turn
        # every match into an error entry).
        self._custom_kw = {}
        for name, words in kw.items():
            name = str(name).strip().lower()
            if (not name
                    or name in ("political", "ml", "development",
                                "ml_development")
                    or name not in self._active):
                continue
            spec = self._compile_custom(words)
            if spec["strong_words"] or spec["strong_phrases"]:
                self._custom_kw[name] = spec
        self._docname_re = [re.compile(rf"\b{re.escape(w)}\b", re.I)
                            for w in _DOCNAME_WORDS]
        self._doc_content_re = [
            re.compile(rf"\b{re.escape(w)}\b", re.I)
            for w in _DOC_CONTENT_WORDS
        ]

        # Year subfolders (e.g. ~/Pictures/2018, ~/pol/2019): on by
        # default for the dated buckets. The year comes from the name or
        # the content — never mtime (a file made in 2026 can show a
        # 2019 document, and the wrong year would mislabel the folder).
        self.year_subfolders = bool(raw.get("year_subfolders", True))
        year_cats = raw.get("year_subfolder_categories")
        self.year_cats = set(
            list(year_cats) if isinstance(year_cats, list)
            else ["political", "pictures", "videos", "documents"]
        )
        self._organized_root_cache: Optional[Path] = None

        # State.
        state_path = raw.get("state_file") or ""
        if state_path:
            self.state_path = Path(config._resolve_path(state_path)).expanduser()
        else:
            self.state_path = find_project_root() / "router_state.json"
        self.state = self._load_state()
        self._project_root = find_project_root()

        # Per-run bookkeeping.
        self._ds_calls = 0
        self._ocr_used = 0
        self._ocr_queue: list = []      # (path, entry)
        self._text_queue: list = []     # (path, entry) with extracted text
        self._ds_queue: list = []       # (path, entry, text, meta)
        self.stats = self._empty_stats()
        self._warned_perms: set = set()

    # ── keywords ─────────────────────────────────────────────────────

    @staticmethod
    def _compile(strong_words, strong_phrases, weak_words):
        return {
            "strong_words": [re.compile(rf"\b{re.escape(w)}\b", re.I)
                             for w in strong_words if w],
            "strong_phrases": [p.lower() for p in strong_phrases if p],
            "weak_words": [re.compile(rf"\b{re.escape(w)}\b", re.I)
                           for w in weak_words if w],
        }

    @staticmethod
    def _compile_custom(words) -> dict:
        """A user-defined category spec: entries with spaces are phrases
        (substring match), single words match on word boundaries."""
        strong, phrases = [], []
        for w in words or []:
            w = str(w).strip().lower()
            if not w:
                continue
            (phrases if " " in w else strong).append(w)
        return Router._compile(strong, phrases, [])

    def _scene_signal(self, classifications: str) -> tuple[bool, list]:
        """(hit?, labels) — do the Vision scene labels look political?"""
        if not classifications:
            return False, []
        lower = classifications.lower()
        hits = [w for w in _POLITICAL_SCENE_WORDS if w in lower]
        return bool(hits), hits

    @staticmethod
    def _signal_spec(spec: dict, stem_text: str) -> tuple[bool, list]:
        """(hit?, matched tokens) — one strong hit or two weak hits."""
        text = stem_text.lower()
        hits = []
        for rx in spec["strong_words"]:
            if rx.search(text):
                hits.append(rx.pattern)
        for phrase in spec["strong_phrases"]:
            if phrase in text:
                hits.append(phrase)
        if hits:
            return True, hits
        weak = []
        for rx in spec["weak_words"]:
            if rx.search(text):
                weak.append(rx.pattern)
        if len(set(weak)) >= 2:
            return True, weak
        return False, hits + weak

    def _signal(self, stem_text: str, key: str) -> tuple[bool, list]:
        """(hit?, matched tokens) — one strong hit or two weak hits."""
        return self._signal_spec(self._kw[key], stem_text)

    def _custom_category(self, stem_text: str) -> tuple:
        """(category, tokens) for the first user-defined category whose
        keywords match, or (None, [])."""
        for cat, spec in self._custom_kw.items():
            hit, tokens = self._signal_spec(spec, stem_text)
            if hit:
                return cat, tokens
        return None, []

    # ── state ────────────────────────────────────────────────────────

    def _load_state(self) -> dict:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"version": STATE_VERSION, "entries": {}}
        if not isinstance(data, dict):
            return {"version": STATE_VERSION, "entries": {}}
        return {
            "version": STATE_VERSION,
            "entries": data.get("entries") if isinstance(
                data.get("entries"), dict) else {},
        }

    def _save_state(self) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
            tmp.replace(self.state_path)
        except OSError as e:
            logger.warning("router: could not save state %s: %s",
                           self.state_path, e)

    # ── scanning / exclusion ─────────────────────────────────────────

    def _excluded(self, p: Path) -> str:
        """Return a skip reason, or '' when the file may be routed."""
        if p.is_symlink():
            return "symlink"
        name = p.name
        if name.startswith("."):
            return "hidden"
        lower = name.lower()
        if lower.endswith(_IN_PROGRESS_SUFFIXES):
            return "in-progress download"
        for pat in self.config.raw_config.get("exclude_patterns", []):
            if fnmatch.fnmatch(name, pat):
                return f"excluded ({pat})"
        # Content sniff: a key file with an innocent name (notes.txt
        # containing 'sk-…') is never routed anywhere. Small text-ish
        # files only, so the check is cheap.
        if file_contains_secret(p):
            return "credential file"
        try:
            resolved = p.resolve()
        except OSError:
            return "unresolvable"
        # Transient program state under the sweep roots (e.g. the
        # phone-pull temp staging '.tmp_pull') is never routed.
        for r in self._sweep_roots:
            try:
                rel = resolved.parent.relative_to(r)
            except ValueError:
                continue
            if any(part.startswith(".") for part in rel.parts):
                return "hidden"
        in_sweep = resolved in self._sweep_roots or any(
            r in resolved.parents for r in self._sweep_roots)
        for cat, target in self.targets.items():
            t = self._resolved_targets.get(cat)
            if t is None or t not in resolved.parents:
                continue
            if in_sweep:
                # A target bucket that doubles as a sweep root is the
                # inbox (e.g. ~/misc routes into the other buckets).
                # Files there are candidates; _apply_entry keeps them
                # put when the decision lands in the same bucket.
                continue
            return f"already in {cat} ({target})"
        if (self._project_root in resolved.parents
                or resolved == self._project_root):
            return "inside file_organizer"
        return ""

    def _collect(self, roots: list) -> list:
        out = []
        for root in roots:
            if not root.exists():
                if str(root) not in self._warned_perms:
                    logger.warning("router: root missing or unreadable: %s",
                                   root)
                    self._warned_perms.add(str(root))
                continue
            try:
                for p in root.rglob("*"):
                    if not p.is_file():
                        continue
                    reason = self._excluded(p)
                    if reason:
                        continue
                    out.append(p)
            except PermissionError:
                if str(root) not in self._warned_perms:
                    logger.warning(
                        "router: no permission to read %s — grant Full "
                        "Disk Access to your terminal and re-run", root)
                    self._warned_perms.add(str(root))
        out.sort(key=lambda p: (p.stat().st_size if p.exists() else 0))
        return out

    # ── decisions ────────────────────────────────────────────────────

    def _empty_stats(self) -> dict:
        return {
            "scanned": 0, "decided": 0, "moved": 0, "copied": 0,
            "duplicates": 0, "collisions": 0, "errors": 0, "skipped": 0,
            "ocr_used": 0, "deepseek_calls": 0,
            "copies_found": 0, "copies_deleted": 0,
            "by_category": {c: 0 for c in self.targets},
            "by_source": {"extension": 0, "filename": 0, "content": 0,
                          "deepseek": 0, "fallback": 0},
        }

    def _entry(self, p: Path) -> dict:
        """Get or create the state entry for p (keyed by origin path)."""
        key = str(p)
        entry = self.state["entries"].get(key)
        if not isinstance(entry, dict):
            entry = {}
            # Store it immediately: later phases (OCR, DeepSeek) mutate
            # the entry in place, so an un-stored dict would be an orphan
            # and their updates (e.g. the content year) would be lost.
            self.state["entries"][key] = entry
        try:
            st = p.stat()
            size, mtime = st.st_size, st.st_mtime_ns
        except OSError:
            size, mtime = 0, 0
        entry.setdefault("name", p.name)
        entry.setdefault("origin", key)
        entry["size"] = size
        entry["mtime_ns"] = mtime
        return entry

    def _decide(self, p: Path, category: str, confidence: float,
                source: str, reason: str, text_hits: list) -> dict:
        entry = self._entry(p)
        # Remember a previous applied destination: when a stale entry is
        # re-decided (e.g. into a year subfolder), the superseded copy at
        # the old destination is removed after the move.
        if (entry.get("dest") and entry.get("status") in (
                "moved", "copied", "duplicate_kept")
                and not entry.get("prev_dest")):
            entry["prev_dest"] = entry["dest"]
        # A truthy content year survives; otherwise (re)read the name so a
        # re-decided file never keeps a stale/absent year.
        entry["year"] = entry.get("year") or _year_from_name(p.name)
        entry.update({
            "category": category, "confidence": round(confidence, 3),
            "source": source, "reason": reason[:200],
            "decided_at": time.time(),
            "status": "pending", "applied": False, "dest": "",
        })
        self.state["entries"][str(p)] = entry
        return entry

    def _already_applied(self, p: Path) -> bool:
        entry = self.state["entries"].get(str(p))
        if not isinstance(entry, dict):
            return False
        if entry.get("applied") and entry.get("status") in (
            "moved", "copied", "duplicate_kept", "duplicate_deleted",
        ):
            # The file is back at its origin (restored by hand, by a sync
            # peer, or by an old undo) — the decision is stale, so re-decide
            # it with the current rules instead of honouring it.
            return not Path(entry.get("origin", "")).exists()
        return False

    def _already_decided(self, p: Path) -> bool:
        """True when state holds a decision for p and the file hasn't
        changed since — re-runs then skip it without re-extracting.

        Files whose name still ends in a trailing ' (N)' copy counter are
        always re-decided: decisions made before the counter fix left them
        as misc/already_there, and the stripped extension changes that.
        """
        entry = self.state["entries"].get(str(p))
        if not isinstance(entry, dict) or not entry.get("category"):
            return False
        # An applied decision whose file is back at its origin must be
        # re-decided with the current rules (_already_applied only skips
        # it when the origin is truly empty again).
        if entry.get("applied") and entry.get("status") in (
                "moved", "copied", "duplicate_kept", "duplicate_deleted"):
            return False
        if strip_trailing_counter(p.name) != p.name:
            return False
        try:
            st = p.stat()
        except OSError:
            return False
        return (entry.get("size") == st.st_size and
                entry.get("mtime_ns") == st.st_mtime_ns)

    # ── phase 1: extension + filename ────────────────────────────────

    def _phase1(self, p: Path) -> Optional[dict]:
        """Cheap decisions. Returns the decision entry, or None when the
        file needs content extraction / DeepSeek."""
        ext = _suffix(p.name)
        stem_text = _lower_stem(p.stem)
        self.stats["scanned"] += 1
        active = self._active

        if ext in MUSIC_EXTS:
            if "music" in active:
                return self._decide(p, "music", 1.0, "extension",
                                    "audio file", [])
            return self._decide(p, *self._fallback(p, "audio file"), [])

        is_media = ext in IMAGE_EXTS or ext in VIDEO_EXTS
        is_code = ext in CODE_EXTS

        if is_media:
            # Media: only political names (or doc-like names) matter here.
            if "political" in active:
                pol, hits = self._signal(stem_text, "political")
                if pol:
                    return self._decide(p, "political", 0.9, "filename",
                                        "political name: " +
                                        ", ".join(hits[:4]), hits)
            custom, chits = self._custom_category(stem_text)
            if custom:
                return self._decide(p, custom, 0.9, "filename",
                                    "custom category: " +
                                    ", ".join(chits[:4]), chits)
            if "documents" in active and any(
                    rx.search(stem_text) for rx in self._docname_re):
                return self._decide(p, "documents", 0.8, "filename",
                                    "picture of a document (name)", [])
            return None  # -> OCR queue, else fallback pictures

        if is_code:
            if "ml_development" in active:
                ml, hits = self._signal(stem_text, "ml")
                if ml:
                    return self._decide(p, "ml_development", 0.9,
                                        "filename",
                                        "ML name: " + ", ".join(hits[:4]),
                                        hits)
            if "development" in active:
                dev, dhits = self._signal(stem_text, "development")
                if dev:
                    return self._decide(p, "development", 0.9, "filename",
                                        "dev name: " +
                                        ", ".join(dhits[:4]), dhits)
            custom, chits = self._custom_category(stem_text)
            if custom:
                return self._decide(p, custom, 0.9, "filename",
                                    "custom category: " +
                                    ", ".join(chits[:4]), chits)
            if "development" in active:
                return self._decide(p, "development", 0.7, "extension",
                                    "code file", [])
            return self._decide(p, *self._fallback(p, "code file"), [])

        # Text-bearing files.
        if "political" in active:
            pol, hits = self._signal(stem_text, "political")
            if pol:
                return self._decide(p, "political", 0.9, "filename",
                                    "political name: " +
                                    ", ".join(hits[:4]), hits)
        if "ml_development" in active:
            ml, hits = self._signal(stem_text, "ml")
            if ml:
                return self._decide(p, "ml_development", 0.9, "filename",
                                    "ML name: " + ", ".join(hits[:4]), hits)
        if "development" in active:
            dev, hits = self._signal(stem_text, "development")
            if dev:
                return self._decide(p, "development", 0.9, "filename",
                                    "dev name: " + ", ".join(hits[:4]), hits)
        custom, chits = self._custom_category(stem_text)
        if custom:
            return self._decide(p, custom, 0.9, "filename",
                                "custom category: " +
                                ", ".join(chits[:4]), chits)

        if p.stat().st_size > self.max_file_size:
            # Too big for content extraction: decide by extension only.
            return self._decide(p, *self._fallback(p, "too large for "
                                                   "content analysis"), [])
        return None

    # ── phase 2: content extraction ──────────────────────────────────

    def _phase2(self, p: Path, entry: dict) -> Optional[dict]:
        """Extract text where cheap/needed; queue OCR + DeepSeek."""
        ext = _suffix(p.name)

        if ext in IMAGE_EXTS or ext in VIDEO_EXTS:
            # Media is never read as bytes: Vision scene labels can decide
            # even for tiny files, so the min_file_size guard doesn't apply.
            if self.ocr_enabled and self._ocr_used < self.ocr_budget:
                self._ocr_queue.append((p, entry))
                return None
            return self._decide(
                p, *self._fallback(p, "media (OCR off or budget spent)"),
                [])

        if p.stat().st_size < self.min_file_size:
            return self._decide(p, *self._fallback(p, "tiny file"), [])

        if ext == ".pdf":
            # PDF text extraction is cheap on macOS (PDFKit); OCR only for
            # scanned PDFs — counted against the OCR budget.
            data = self.extractor.extract(p)
            if data["text"]:
                return self._content_decision(p, entry, data["text"])
            if self.ocr_enabled and self._ocr_used < self.ocr_budget:
                self._ocr_queue.append((p, entry))
                return None
            return self._decide(
                p, *self._fallback(p, "no readable text in PDF"), [])

        if ext in TEXT_EXTS or ext in HTML_EXTS or ext in OFFICE_EXTS:
            data = self.extractor.extract(p)
            return self._content_decision(p, entry, data["text"])

        return self._decide(p, *self._fallback(p, "no content to read"), [])

    def _content_decision(self, p: Path, entry: dict,
                          text: str) -> Optional[dict]:
        """Keyword signals on extracted text; else queue for DeepSeek."""
        sample = " ".join(text.split())[: self.max_chars]
        if sample and not entry.get("year"):
            yr = _year_from_text(sample)
            if yr:
                entry["year"] = yr
        if sample:
            if "political" in self._active:
                pol, hits = self._signal(sample, "political")
                if pol:
                    return self._decide(p, "political", 0.85, "content",
                                        "political content: " +
                                        ", ".join(hits[:4]), hits)
            if "ml_development" in self._active:
                ml, hits = self._signal(sample, "ml")
                if ml:
                    return self._decide(p, "ml_development", 0.85,
                                        "content",
                                        "ML content: " +
                                        ", ".join(hits[:4]), hits)
            if "development" in self._active:
                dev, hits = self._signal(sample, "development")
                if dev:
                    return self._decide(p, "development", 0.85, "content",
                                        "dev content: " +
                                        ", ".join(hits[:4]), hits)
            custom, chits = self._custom_category(sample)
            if custom:
                return self._decide(p, custom, 0.85, "content",
                                    "custom category content: " +
                                    ", ".join(chits[:4]), chits)
        # Undecided: DeepSeek if it has something to look at.
        if (sample and self.ds is not None and self.ds.api_key
                and self.ds_categories):
            self._ds_queue.append((p, entry, sample, {}))
            return None
        return self._decide(p, *self._fallback(p, "no signal in content"),
                            [])

    def _phase2_ocr(self) -> None:
        """OCR budgeted media/PDFs; political signals decide, the rest
        fall back by type. Whatever the budget didn't cover is settled
        by local rules so no file stays unclassified."""
        processed = 0
        for p, entry in self._ocr_queue:
            if self._ocr_used >= self.ocr_budget:
                break
            self._ocr_used += 1
            processed += 1
            data = self.extractor.extract(p)
            text = " ".join(data["text"].split())[: self.max_chars]
            if text and not entry.get("year"):
                yr = _year_from_text(text)
                if yr:
                    entry["year"] = yr
            if "political" in self._active:
                pol, hits = self._signal(text, "political")
                if pol:
                    self._decide(p, "political", 0.85, "content",
                                 "OCR political text: " +
                                 ", ".join(hits[:4]), hits)
                    continue
                # Scene labels: a political-looking photo/video with no
                # text.
                scene, labels = self._scene_signal(
                    str(data.get("meta", {}).get("classifications", ""))
                )
                if scene and _suffix(p.name) in IMAGE_EXTS | VIDEO_EXTS:
                    self._decide(p, "political", 0.7, "content",
                                 "political scene: " +
                                 ", ".join(labels[:4]), labels)
                    continue
            if "ml_development" in self._active:
                ml, hits = self._signal(text, "ml")
                if ml and _suffix(p.name) == ".pdf":
                    self._decide(p, "ml_development", 0.85, "content",
                                 "OCR ML text: " + ", ".join(hits[:4]),
                                 hits)
                    continue
            # Document-looking media: OCR text like a property listing,
            # form, bill or receipt means the picture/video is really a
            # document (e.g. an apartment-listing photo -> Documents).
            doc_hits = [w for w, rx in zip(_DOC_CONTENT_WORDS,
                                            self._doc_content_re)
                        if rx.search(text.lower())]
            if ("documents" in self._active and doc_hits
                    and _suffix(p.name) in IMAGE_EXTS | VIDEO_EXTS):
                self._decide(p, "documents", 0.7, "content",
                             "document text in media: "
                             + ", ".join(doc_hits[:4]), doc_hits)
                continue
            # User-defined category keywords in the OCR text.
            custom, chits = self._custom_category(text)
            if custom:
                self._decide(p, custom, 0.85, "content",
                             "custom category in OCR text: " +
                             ", ".join(chits[:4]), chits)
                continue
            # Media with anything for DeepSeek to read when enabled —
            # OCR text, or at least Vision scene labels.
            if (self.ds_media_enabled and self.ds is not None
                    and self.ds.api_key and self.ds_categories
                    and (text or str(data.get("meta", {})
                                     .get("classifications", "")))):
                self._ds_queue.append((p, entry, text, data.get("meta", {})))
                continue
            self._decide(p, *self._fallback(p, "no signal in OCR text"), [])
        for p, entry in self._ocr_queue[processed:]:
            self._decide(p, *self._fallback(p, "OCR budget exhausted"), [])

    # ── phase 4: DeepSeek batches ────────────────────────────────────

    def _phase3_deepseek(self) -> None:
        if not self._ds_queue or self.ds is None:
            return
        processed = 0
        for i in range(0, len(self._ds_queue), self.batch_size):
            if self._ds_calls >= self.max_ds_calls:
                logger.info("router: DeepSeek budget reached "
                            "(%d calls); remainder decided by rules",
                            self.max_ds_calls)
                break
            batch = self._ds_queue[i:i + self.batch_size]
            self._ds_calls += 1
            items = []
            for p, _, text, meta in batch:
                kind = ("media" if _suffix(p.name)
                        in IMAGE_EXTS | VIDEO_EXTS else "file")
                scene = str(meta.get("classifications", "")) if meta else ""
                combined = text
                if scene:
                    combined = (f"[scene labels: {scene}] " + text).strip()
                items.append({"name": p.name, "kind": kind,
                              "text": combined})
            results = self.ds.classify_batch(items)
            for j, (p, entry, text, _meta) in enumerate(batch):
                if text and not entry.get("year"):
                    yr = _year_from_text(text)
                    if yr:
                        entry["year"] = yr
                res = results[j] if j < len(results) else {}
                # Media extension wins between the two media buckets:
                # an mp4 cannot be a picture and a jpg cannot be a video,
                # whatever the model said.
                if res.get("category") == "pictures" and \
                        _suffix(p.name) in VIDEO_EXTS:
                    res = dict(res, category="videos")
                elif res.get("category") == "videos" and \
                        _suffix(p.name) in IMAGE_EXTS:
                    res = dict(res, category="pictures")
                if (res.get("category")
                        and res.get("category") in self.targets
                        and res.get("confidence", 0) >= self.min_confidence):
                    self._decide(
                        p, res["category"], res["confidence"],
                        "deepseek", res.get("reason", ""), [])
                else:
                    self._decide(
                        p, *self._fallback(p, "DeepSeek unsure or failed"),
                        [])
            processed = i + len(batch)
        # Whatever the budget left undecided is settled by local rules so
        # no file stays unclassified.
        for p, entry, _text, _meta in self._ds_queue[processed:]:
            self._decide(p, *self._fallback(p, "DeepSeek budget exhausted"),
                         [])

    # ── phase 5: fallback ────────────────────────────────────────────

    def _fallback(self, p: Path, reason: str) -> tuple[str, float, str, str]:
        ext = _suffix(p.name)
        note = f" ({reason})" if reason else ""
        if ext in MUSIC_EXTS:
            cat, why = "music", "audio extension"
        elif ext in VIDEO_EXTS:
            cat, why = "videos", "video without political signal"
        elif ext in IMAGE_EXTS:
            cat, why = "pictures", "media without political signal"
        elif ext in CODE_EXTS:
            cat, why = "development", "code extension"
        elif (ext in DOC_EXTS or ext in TEXT_EXTS or ext in HTML_EXTS
                or ext == ".pdf"):
            cat, why = "documents", "document extension"
        else:
            return "misc", 0.6, "fallback", f"{reason or 'unknown type'}"
        if cat not in self._active:
            # The bucket has no configured home: the file belongs in the
            # 'anything else' bucket (misc) — which _apply_entry reports
            # as an error when misc has no home either.
            return ("misc", 0.6, "fallback",
                    f"{why} (no '{cat}' category configured){note}")
        return cat, 0.6, "fallback", why + note

    # ── apply (move/copy) ────────────────────────────────────────────

    def _files_equal(self, a: Path, b: Path) -> bool:
        try:
            if a.stat().st_size != b.stat().st_size:
                return False
            ha, hb = hashlib.sha256(), hashlib.sha256()
            for fa, fb in ((a, ha), (b, hb)):
                with open(fa, "rb") as f:
                    for chunk in iter(lambda: f.read(1 << 20), b""):
                        fb.update(chunk)
                        if fa.stat().st_size > (64 << 20):
                            break  # compare first 64 MB only
            return ha.digest() == hb.digest()
        except OSError:
            return False

    def _apply_entry(self, entry: dict) -> None:
        # run() only sends pending/undone/error entries here; applied
        # ones (moved, copied, already_there, duplicate_kept) never are.
        if entry.get("applied"):
            return
        p = Path(entry["origin"])
        if not p.exists() or p.is_symlink():
            entry["status"] = "gone"
            return
        category = entry.get("category", "misc")
        target = self.targets.get(category)
        if not target or str(target) in ("", "."):
            entry["status"] = "error"
            entry["reason"] = "no target folder configured"
            return
        target = self._year_target(target, category, entry)

        # The user's rule: a trailing ' (N)' after the extension is never
        # kept — the file becomes base_N.ext ('foo.m4a (1)' →
        # 'foo_1.m4a'), and a taken name (a DIFFERENT file) falls forward
        # to the next free number just before the extension.
        dest_name = normalize_copy_counter(entry.get("name", p.name))
        dest = target / dest_name
        if dest == p:
            entry["status"] = "already_there"
            entry["applied"] = True
            return
        if dest.exists():
            if dest.stat().st_size == p.stat().st_size and \
                    self._files_equal(dest, p):
                # Same content is already sorted: delete the incoming
                # copy — the file in the sorted folder survives.
                try:
                    p.unlink(missing_ok=True)
                except OSError as e:
                    logger.error("router: could not delete duplicate %s: %s",
                                 p, e)
                    entry["status"] = "error"
                    entry["reason"] = str(e)[:200]
                    self.stats["errors"] += 1
                    return
                logger.info("router: deleted duplicate (same content as %s): "
                            "%s", dest, p)
                entry["status"] = "duplicate_deleted"
                entry["applied"] = True
                entry["dest"] = str(dest)
                self.stats["duplicates"] += 1
                return
            # A DIFFERENT file already has this name: keep the original
            # and give the incoming file the next free '_N' name before
            # the extension (foo.m4a → foo_1.m4a, foo_2.m4a, …).
            dest = target / next_free_name(target, dest_name)
            logger.info(
                "router: kept %s — different content; saving %s as %s",
                target / dest_name, p.name, dest.name,
            )
            self.stats["collisions"] += 1
        elif dest_name != p.name:
            logger.info("router: normalising trailing copy counter: %s → %s",
                        p.name, dest_name)
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if self.action == "copy":
                shutil.copy2(p, dest)
            else:
                shutil.move(str(p), str(dest))
        except OSError as e:
            logger.error("router: could not move %s -> %s: %s", p, dest, e)
            entry["status"] = "error"
            entry["reason"] = str(e)[:200]
            self.stats["errors"] += 1
            return
        entry["applied"] = True
        entry["dest"] = str(dest)
        entry["name"] = dest.name
        entry["status"] = "moved" if self.action == "move" else "copied"
        self.stats["moved" if self.action == "move" else "copied"] += 1
        self.stats["by_category"][category] = \
            self.stats["by_category"].get(category, 0) + 1
        entry["links"] = self._create_links(dest)
        # A superseded copy at the previous destination (an old flat
        # decision re-routed into a year subfolder) is a duplicate now —
        # delete it, keeping the newly sorted copy.
        prev = entry.get("prev_dest") or ""
        prev_path = Path(prev) if prev else None
        if (prev_path and prev_path != dest and prev_path.exists()
                and prev_path.stat().st_size == dest.stat().st_size
                and self._files_equal(prev_path, dest)):
            try:
                prev_path.unlink(missing_ok=True)
                logger.info("router: deleted superseded copy %s (now "
                            "%s)", prev_path, dest)
                self.stats["duplicates"] += 1
            except OSError as e:
                logger.warning("router: could not delete superseded copy "
                               "%s: %s", prev_path, e)
        logger.info("router: %s -> %s (%s)", p.name, dest,
                    entry.get("reason") or entry.get("source", ""))

    # ── destination helpers ──────────────────────────────────────────

    def _year_target(self, target: Path, category: str, entry: dict) -> Path:
        """The category target, plus the year subfolder when one applies."""
        if not (self.year_subfolders and category in self.year_cats):
            return target
        year = entry.get("year")
        if year:
            return target / str(year)
        return target

    def dest_for(self, entry: dict) -> Path:
        """Where an entry will land: category target, plus the year
        subfolder when one applies. Used by `route` previews."""
        category = entry.get("category", "misc")
        target = self.targets.get(category) or Path("")
        name = normalize_copy_counter(entry.get("name", "?"))
        return self._year_target(target, category, entry) / name

    def _organized_root(self) -> Path:
        """The organized/ link farm root (same default as Organizer)."""
        if self._organized_root_cache is not None:
            return self._organized_root_cache
        raw = self.config.raw_config.get("output_base") or ""
        if raw in ("", "organized", "~/organized"):
            self._organized_root_cache = find_project_root() / "organized"
        else:
            self._organized_root_cache = Path(
                os.path.expanduser(self.config._resolve_path(raw))
            )
        return self._organized_root_cache

    # Words that never become organized/ link buckets.
    _LINK_STOPWORDS = {
        "with", "from", "have", "this", "that", "these", "those", "what",
        "when", "they", "their", "were", "will", "about", "into", "over",
        "after", "before", "between", "through", "during", "above", "below",
        "file", "files", "image", "images", "photo", "photos", "video",
        "audio", "screenshot", "download", "original", "copy", "final",
        "draft", "version", "screen", "document", "picture", "pictures",
        "edited", "combined", "merged", "fixed", "added", "removed",
        "updated", "year", "today", "month", "week", "size", "full",
        "large", "small", "page", "email", "title", "name", "content",
        "text", "data",
    }

    def _link_keywords(self, name: str) -> list:
        """Keyword buckets for a file's organized/ links, from its final
        name (e.g. 01-06-18-vienna-camping-… → vienna, camping, neue, …)."""
        words = re.findall(r"[a-z]{4,}", _lower_stem(name))
        seen = set()
        out = []
        for w in words:
            if w in seen or w in self._LINK_STOPWORDS:
                continue
            seen.add(w)
            out.append(w)
        return out

    def _create_links(self, dest: Path) -> list:
        """Soft links in organized/<keyword>/ pointing at the file's final
        location. Returns the created link paths (recorded in the entry so
        route-undo can remove them again)."""
        max_links = int(
            self.config.raw_config.get("max_soft_links_per_file", 6) or 6
        )
        created = []
        for kw in self._link_keywords(dest.name)[:max_links]:
            link = self._organized_root() / kw / dest.name
            try:
                link.parent.mkdir(parents=True, exist_ok=True)
                if link.is_symlink():
                    link.unlink()
                elif link.exists():
                    continue
                link.symlink_to(dest)
                created.append(str(link))
            except OSError as e:
                logger.warning("router: could not link %s -> %s: %s",
                               link, dest, e)
        return created

    # ── public API ───────────────────────────────────────────────────

    def _plan_copies(self, files: list) -> set:
        """Paths that are redundant download copies (foo_1, foo (1), …,
        and trailing ' (N)' names like foo.m4a (1)) of a plain-named file
        with IDENTICAL content in the same folder. Uses the same planners
        as ./organize auto so behaviour matches."""
        copies = set()
        for directory in {p.parent for p in files}:
            try:
                for action in plan_download_copies(directory):
                    # Only identical-content copies are 'copies' to skip
                    # during routing; differing ones are renames the
                    # organizer applies, not files to bypass.
                    if action.kind == "delete":
                        copies.add(str(action.path))
                for action in plan_trailing_counter_fixes(directory):
                    if action.kind == "delete":
                        copies.add(str(action.path))
            except Exception as e:  # the planner must never break routing
                logger.warning(
                    "router: download-copy check failed for %s: %s",
                    directory, e)
        return copies

    def run(self, roots: Optional[list] = None, apply: bool = False,
            limit: Optional[int] = None, watch_only: bool = False) -> dict:
        """One routing pass. Returns stats. Safe: nothing moves unless
        apply=True."""
        if not self.enabled:
            logger.info("router: disabled in config")
            return self._empty_stats()
        roots = roots or (self.watch_folders if watch_only else self.route_roots)
        self.stats = self._empty_stats()
        self._ocr_used = 0
        self._ds_calls = 0

        collected = self._collect(roots)
        copies = self._plan_copies(collected)
        self.stats["copies_found"] = len(copies)

        undecided = []
        for p in collected:
            if str(p) in copies:
                # Never route a redundant download copy; on apply it is
                # deleted like ./organize auto does (identical content
                # was already verified by the planner).
                if apply:
                    try:
                        p.unlink(missing_ok=True)
                        self.stats["copies_deleted"] += 1
                        logger.info("router: deleted download copy %s", p)
                    except OSError as e:
                        logger.error(
                            "router: could not delete copy %s: %s", p, e)
                continue
            if self._already_applied(p) or self._already_decided(p):
                continue
            decision = self._phase1(p)
            if decision is None:
                undecided.append(p)
            if limit and self.stats["scanned"] >= limit:
                break

        # Phase 2: content extraction for undecided files.
        self._ocr_queue = []
        self._text_queue = []
        self._ds_queue = []
        for p in undecided:
            entry = self._entry(p)
            self._phase2(p, entry)

        self._phase2_ocr()
        self._phase3_deepseek()
        self.stats["ocr_used"] = self._ocr_used
        self.stats["deepseek_calls"] = self._ds_calls

        # Apply moves when apply=True: pending decisions from this and
        # earlier dry-runs, moves that route-undo put back (undone),
        # earlier failures (error) so a retry can succeed, and old
        # "collision" entries — under the new rule those are moved as
        # '_N' names instead of being left behind.
        if apply:
            for key, entry in list(self.state["entries"].items()):
                if entry.get("status") in (
                        "pending", "undone", "error", "collision") \
                        and not entry.get("applied"):
                    self._apply_entry(entry)

        self.stats["decided"] = sum(
            1 for e in self.state["entries"].values()
            if e.get("category") and e.get("status") not in (
                "gone", "already_there")
        )
        self._save_state()
        logger.debug("router stats: %s", self.stats)
        return self.stats

    def watch_pass(self, apply: bool = False) -> dict:
        """Route new files in watch_folders (Downloads/Desktop)."""
        if not self.watch_folders:
            return self._empty_stats()
        return self.run(roots=self.watch_folders, apply=apply,
                        watch_only=True)

    def _decided_homes(self) -> dict:
        """Index of applied router decisions by (size, base name) for
        files the router placed in a real category home (not misc).

        The sweep must never undo those placements: when a loose file
        matches a decision by name and size, the sweep re-homes it to
        the decided destination (or leaves it alone when an identical
        copy is already there) instead of parking it in a misc folder.
        """
        idx: dict = {}
        for entry in self.state["entries"].values():
            if not isinstance(entry, dict):
                continue
            if not entry.get("applied") or not entry.get("dest"):
                continue
            category = entry.get("category")
            if not category or category == "misc":
                continue
            name = entry.get("name") or \
                Path(str(entry.get("origin", ""))).name
            if not name:
                continue
            try:
                size = int(entry.get("size"))
            except (TypeError, ValueError):
                continue
            if size < 0:
                continue
            idx.setdefault((size, strip_trailing_counter(name)),
                           []).append(entry)
        return idx

    def _sweep_decided(self, p: Path, decided: dict, stats: dict,
                       apply: bool) -> bool:
        """Honour an existing router decision for a loose file.

        Returns True when the sweep handled p, so the misc-folder
        parking logic below must leave it alone: p already sits at its
        decided home, an identical copy already does, or p was moved to
        the decided home.
        """
        exact = self.state["entries"].get(str(p))
        if isinstance(exact, dict):
            category = exact.get("category")
            if category and category != "misc":
                dest = exact.get("dest")
                if exact.get("applied") and dest:
                    if Path(dest) == p:
                        stats["kept_home"] += 1
                        stats["skips"].append(
                            f"{p} (already at its router home)")
                        return True
                else:
                    # The main pass owns this exact file and will apply
                    # the decision itself — parking it here would yank
                    # it out from under the router.
                    stats["left_for_router"] += 1
                    stats["skips"].append(
                        f"{p} (router decision pending)")
                    return True

        try:
            size = p.stat().st_size
        except OSError:
            return False
        for entry in decided.get((size, strip_trailing_counter(p.name)),
                                 ()):
            dest = Path(entry["dest"])
            if dest == p:
                stats["kept_home"] += 1
                stats["skips"].append(
                    f"{p} (already at its router home)")
                return True
            if dest.exists():
                try:
                    if dest.stat().st_size == size:
                        # An identical copy already lives at the decided
                        # home (e.g. re-materialised by a sync) — the
                        # sweep must not park a duplicate in misc.
                        stats["kept_home"] += 1
                        stats["skips"].append(
                            f"{p} (copy already at {dest})")
                        return True
                except OSError:
                    pass
            stats["eligible"] += 1
            target = dest
            if target.exists():
                target = dest.parent / next_free_name(dest.parent,
                                                      dest.name)
            if not apply:
                stats["moves"].append(f"{p} -> {target}")
            else:
                try:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(str(p), str(target))
                    stats["rehomed"] += 1
                    stats["moves"].append(f"{p} -> {target}")
                    logger.info("router misc: rehomed to router "
                                "home %s -> %s", p, target)
                except OSError as e:
                    logger.error(
                        "router misc: rehome %s -> %s failed: %s",
                        p, target, e)
                    stats["skipped"] += 1
            return True
        return False

    def misc_pass(self, apply: bool = False) -> dict:
        """Sweep loose files into the configured router.misc_folders.

        Files sitting DIRECTLY inside a TOP-LEVEL category root
        (target_folders values that are not inside another root) or a
        misc-folder root move into the first misc folder whose
        kinds/patterns match them. Subfolders are never touched (they
        are intentional organization) — including category roots nested
        inside another root, like an ml target living under the
        development target. Nothing ever moves into the catch-all entry
        (no kinds and no patterns). Idempotent: a file already inside
        its matching misc folder stays. Safe: nothing moves unless
        apply=True.

        The sweep never undoes a router decision: a loose file the
        router already placed at its category home stays there, and a
        stray copy of a decided file is re-homed to the decided
        destination (or left alone when an identical copy is already
        there) instead of being parked in a misc folder.
        """
        stats = {"scanned": 0, "eligible": 0, "moved": 0,
                 "rehomed": 0, "kept_home": 0, "left_for_router": 0,
                 "skipped": 0, "moves": [], "skips": []}
        if not self.misc_folders:
            logger.info("router misc: no misc_folders configured — set "
                        "router.misc_folders in config.yaml")
            return stats
        movers = [m for m in self.misc_folders if not m["catch_all"]]
        if not movers:
            return stats

        decided = self._decided_homes()

        sources = {m["folder"] for m in self.misc_folders}
        for target in self.targets.values():
            if target and str(target) not in ("", "."):
                sources.add(Path(target).expanduser().resolve())
        # Only TOP-LEVEL roots are swept: a root nested inside another
        # root (e.g. an ml target under the development target) is
        # deliberate organization — its loose files stay.
        roots = sorted(sources, key=lambda p: str(p))
        kept: list = []
        for r in roots:
            if any(r != o and o in r.parents for o in sources):
                continue
            kept.append(r)

        for root in kept:
            if not root.is_dir():
                continue
            try:
                entries = sorted(root.iterdir(),
                                 key=lambda p: p.name.lower())
            except OSError:
                continue
            for p in entries:
                if not p.is_file() or p.is_symlink():
                    continue
                if p.name.startswith("."):
                    continue
                stats["scanned"] += 1
                if _suffix(p.name) in _IN_PROGRESS_SUFFIXES:
                    continue
                if self._sweep_decided(p, decided, stats, apply):
                    continue
                dest = self._misc_dest(p)
                if dest is None or dest == p.parent:
                    continue
                stats["eligible"] += 1
                target = dest / p.name
                if target.exists():
                    target = dest / next_free_name(dest, p.name)
                if not apply:
                    stats["moves"].append(f"{p} -> {target}")
                    continue
                try:
                    dest.mkdir(parents=True, exist_ok=True)
                    os.replace(str(p), str(target))
                    stats["moved"] += 1
                    stats["moves"].append(f"{p} -> {target}")
                    logger.info("router misc: %s -> %s", p, target)
                except OSError as e:
                    logger.error("router misc: move %s -> %s failed: %s",
                                 p, target, e)
                    stats["skipped"] += 1
        return stats

    def _misc_dest(self, p: Path) -> "Optional[Path]":
        """First non-catch-all misc folder matching this file's kind or
        name patterns, or None when no misc folder wants it."""
        ext = _suffix(p.name)
        for m in self.misc_folders:
            if m["catch_all"]:
                continue
            hit = False
            for kind in m["kinds"]:
                exts = _MISC_KINDS[kind]
                if exts is None:
                    if not ext:
                        hit = True
                        break
                elif ext in exts:
                    hit = True
                    break
            if not hit:
                for pat in m["patterns"]:
                    if fnmatch.fnmatchcase(p.name, pat):
                        hit = True
                        break
            if hit:
                return m["folder"]
        return None

    def rename_pass(self, apply: bool = False) -> dict:
        """Rename generic-named images from their OCR text.

        Only auto-generated names (4665.jpg, IMG-…, Screenshot_…, DSC…)
        are candidates, and only when the OCR text yields a usable slug.
        Safe: nothing is renamed unless apply=True. Idempotent: renamed
        files no longer match the generic patterns, so re-runs move on
        to the next batch until the OCR budget is spent.
        """
        stats = {
            "scanned": 0, "eligible": 0, "renamed": 0, "ocr_used": 0,
            "skipped": 0, "renames": [],
        }
        # AI naming shares the DeepSeek per-run call budget with
        # classification; the rename pass counts from zero itself.
        self._ds_calls = 0
        if not self.rename_folders:
            logger.info("router rename: no rename_folders — set "
                        "router.rename_folders in config.yaml "
                        "(defaults to the pictures target)")
            return stats
        files: list = []
        for root in self.rename_folders:
            if not root.exists():
                logger.warning("router rename: root missing: %s", root)
                continue
            try:
                for p in root.rglob("*"):
                    if not p.is_file() or p.is_symlink():
                        continue
                    if p.name.startswith("."):
                        continue
                    if _suffix(p.name) not in _RENAME_EXTS:
                        continue
                    try:
                        parts = p.relative_to(root).parts[:-1]
                    except ValueError:
                        continue
                    # Never rename inside dot-dirs or photo libraries
                    # (renaming Photos library internals corrupts it).
                    if any(part.startswith(".")
                           or part.endswith(".photoslibrary")
                           for part in parts):
                        continue
                    files.append(p)
            except PermissionError:
                logger.warning("router rename: no permission to read %s "
                               "— grant Full Disk Access to your terminal",
                               root)
        files.sort(key=lambda p: (str(p.parent), p.name.lower()))
        stats["scanned"] = len(files)
        for p in files:
            if not any(rx.fullmatch(p.stem)
                       for rx in _GENERIC_STEM_PATTERNS):
                continue
            stats["eligible"] += 1
            # Skip files we already know have no readable text (same
            # size + mtime) so every tidy run doesn't re-OCR them.
            ent = self.state["entries"].get(str(p))
            try:
                st = p.stat()
            except OSError:
                st = None
            if (st is not None
                    and isinstance(ent, dict)
                    and ent.get("rename_skipped") in ("no_text", "no_name")
                    and ent.get("mtime_ns") == st.st_mtime_ns
                    and ent.get("size") == st.st_size):
                stats["skipped"] += 1
                continue
            ext = _suffix(p.name)
            if ext in IMAGE_EXTS:
                if not self.ocr_enabled or self._ocr_used >= self.ocr_budget:
                    stats["skipped"] += 1
                    continue
                self._ocr_used += 1
                stats["ocr_used"] += 1
            try:
                data = self.extractor.extract(p)
                text = data.get("text", "")
            except Exception as e:
                logger.warning("router rename: extract %s failed: %s", p, e)
                text = ""
            if ext in HTML_EXTS:
                # Saved articles: the <title> is the real name; pages
                # without one (ad frames, dumps) are left alone.
                text = _html_title(p)
            slug = _name_from_text(text)
            # Text files with AI naming enabled: DeepSeek reads the text
            # itself and picks a much better name than first-words
            # slugging. Images keep OCR-first behaviour (labels only
            # rescue them when no slug emerged).
            if (ext in TEXT_EXTS and self.ai_names
                    and self.ds is not None and self.ds.api_key
                    and self._ds_calls < self.max_ds_calls
                    and len(text.split()) >= 8):
                self._ds_calls += 1
                try:
                    ai_name = self.ds.name_image("", text or "")
                except Exception as e:
                    logger.warning(
                        "router rename: AI naming %s failed: %s", p, e)
                    ai_name = ""
                ai_slug = _name_from_text(ai_name or "")
                if len(ai_slug) >= 4 and re.search(r"[a-z]", ai_slug):
                    slug = ai_slug
            if len(slug) < 4 or not re.search(r"[a-z]", slug):
                # No readable text: for images with AI naming enabled,
                # ask DeepSeek for a name from the Vision scene labels.
                if (ext in IMAGE_EXTS and self.ai_names
                        and self.ds is not None and self.ds.api_key):
                    labels = str(data.get("meta", {}).get(
                        "classifications", "") or "")
                    if (not labels.strip()
                            or self._ds_calls >= self.max_ds_calls):
                        stats["skipped"] += 1
                        self._entry(p)["rename_skipped"] = "no_name"
                        continue
                    self._ds_calls += 1
                    try:
                        ai_name = self.ds.name_image(labels, text or "")
                    except Exception as e:
                        logger.warning(
                            "router rename: AI naming %s failed: %s",
                            p, e,
                        )
                        ai_name = ""
                    slug = _name_from_text(ai_name or "")
                    if len(slug) < 4 or not re.search(r"[a-z]", slug):
                        stats["skipped"] += 1
                        self._entry(p)["rename_skipped"] = "no_name"
                        continue
                else:
                    stats["skipped"] += 1
                    self._entry(p)["rename_skipped"] = "no_text"
                    continue
            # Keep a leading full date so the day isn't lost:
            # 20261121.pdf -> 20261121-<slug>.pdf (still year-sorts).
            # A full date inside the TEXT is just as good when the name
            # has none: 'Oct 6, 2025' -> 20251006-<slug>.
            mdate = _LEADING_8DIGIT.match(p.stem)
            if mdate:
                slug = f"{mdate.group(1)}-{slug}"
            else:
                prefix = _date_prefix(text)
                if prefix:
                    slug = f"{prefix}-{slug}"
            new_name = slug + ext
            if new_name.lower() == p.name.lower():
                stats["skipped"] += 1
                continue
            dest = p.with_name(new_name)
            if dest.exists():
                dest = p.with_name(next_free_name(p.parent, new_name))
            if not apply:
                stats["renames"].append(f"{p.name} -> {dest.name}")
                continue
            try:
                os.replace(str(p), str(dest))
                logger.info("router rename: %s -> %s", p, dest)
                stats["renamed"] += 1
                stats["renames"].append(f"{p.name} -> {dest.name}")
            except OSError as e:
                logger.error("router rename: %s -> %s failed: %s",
                             p, dest, e)
                stats["skipped"] += 1
        self._save_state()
        return stats

    def year_pass(self, apply: bool = False) -> dict:
        """Sort dated files into <root>/<year>/ (e.g. ~/pol/2026).

        Files directly in a year-folder root are considered, plus files
        one level down inside NON-year folders ('pol/SomeFolder/2026…').
        Files already inside a year folder are left alone. The year
        comes from the name (20260207_…, …-2024-…, 01-06-18-…), never
        from mtime.
        """
        stats = {"scanned": 0, "moved": 0, "skipped": 0, "moves": []}
        for root in self.year_folders:
            if not root.exists():
                logger.warning("router year: root missing: %s", root)
                continue
            try:
                entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
            except PermissionError:
                logger.warning("router year: no permission to read %s", root)
                continue
            for p in entries:
                if (p.is_file() and not p.is_symlink()
                        and not p.name.startswith(".")):
                    self._year_candidate(root, p, apply, stats)
                    continue
                # One level deeper: dated files inside a non-year folder.
                if (p.is_dir() and not p.is_symlink()
                        and not p.name.startswith(".")
                        and not re.fullmatch(r"\d{4}", p.name)):
                    try:
                        for f in sorted(p.iterdir(),
                                        key=lambda q: q.name.lower()):
                            if (f.is_file() and not f.is_symlink()
                                    and not f.name.startswith(".")):
                                self._year_candidate(root, f, apply, stats)
                    except PermissionError:
                        pass
        return stats

    def _year_candidate(self, root, p, apply, stats) -> None:
        stats["scanned"] += 1
        year = _year_from_name(p.name)
        if not year:
            stats["skipped"] += 1
            return
        dest_dir = root / year
        dest = dest_dir / p.name
        if dest.exists():
            if (dest.stat().st_size == p.stat().st_size
                    and self._files_equal(dest, p)):
                stats["moves"].append(
                    f"{p.name} -> delete (identical copy already "
                    f"in {year}/)")
                if apply:
                    try:
                        p.unlink(missing_ok=True)
                        logger.info(
                            "router year: deleted duplicate %s "
                            "(same as %s)", p, dest)
                    except OSError as e:
                        stats["skipped"] += 1
                        logger.error("router year: unlink %s "
                                     "failed: %s", p, e)
                return
            dest = dest_dir / next_free_name(dest_dir, p.name)
        stats["moves"].append(f"{p.name} -> {year}/{dest.name}")
        if not apply:
            return
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            os.replace(str(p), str(dest))
            stats["moved"] += 1
            logger.info("router year: %s -> %s", p, dest)
        except OSError as e:
            stats["skipped"] += 1
            logger.error("router year: %s -> %s failed: %s",
                         p, dest, e)

    def tidy_roots(self) -> list:
        """Every category target, minus tidy.exclude_folders."""
        def _excluded(root: Path) -> bool:
            rr = root.expanduser().resolve()
            return any(e == rr or e in rr.parents
                       for e in self.tidy_excludes)

        return [
            t for t in self.targets.values()
            if t and str(t) not in ("", ".") and not _excluded(t)
        ]

    def undo(self, count: Optional[int] = None) -> list:
        """Put the most recently routed files back where they came from."""
        entries = [
            (k, e) for k, e in self.state["entries"].items()
            if e.get("applied") and e.get("dest")
            and e.get("status") in ("moved", "copied")
        ]
        entries.sort(key=lambda kv: kv[1].get("decided_at", 0), reverse=True)
        if count:
            entries = entries[:count]
        undone = []
        for key, entry in entries:
            dest = Path(entry["dest"])
            origin = Path(entry["origin"])
            if not dest.exists():
                continue
            try:
                origin.parent.mkdir(parents=True, exist_ok=True)
                if origin.exists():
                    logger.warning("router undo: %s exists again — leaving "
                                   "%s in place", origin, dest)
                    continue
                shutil.move(str(dest), str(origin))
            except OSError as e:
                logger.error("router undo: %s -> %s failed: %s",
                             dest, origin, e)
                continue
            # Remove the organized/ links this move created.
            for link in entry.get("links") or []:
                lp = Path(link)
                try:
                    if lp.is_symlink():
                        lp.unlink()
                except OSError:
                    pass
            entry["links"] = []
            entry["status"] = "undone"
            entry["applied"] = False
            undone.append(f"{dest} -> {origin}")
            logger.info("router undo: %s -> %s", dest, origin)
        self._save_state()
        return undone

    def status(self) -> dict:
        """Aggregate state for `route --status`."""
        by_category = {c: 0 for c in self.targets}
        by_status = {}
        pending = 0
        for entry in self.state["entries"].values():
            cat = entry.get("category")
            if cat in by_category:
                by_category[cat] += 1
            status = entry.get("status", "?")
            by_status[status] = by_status.get(status, 0) + 1
            if status == "pending":
                pending += 1
        return {
            "state_file": str(self.state_path),
            "total_decisions": len(self.state["entries"]),
            "pending": pending,
            "by_category": by_category,
            "by_status": by_status,
            "targets": {c: str(t) for c, t in self.targets.items()},
            "watch_folders": [str(f) for f in self.watch_folders],
            "route_roots": [str(r) for r in self.route_roots],
        }
