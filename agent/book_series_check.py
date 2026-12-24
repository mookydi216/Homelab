"""Reusable check for book series metadata (Task 8A).

Reads books from a library scan + saved book metadata, proposes the right
title/author/series/number for every book, and reports duplicates and missing
volumes for known series. Pure/reporting logic: it never deletes, moves or
writes metadata.

API
---
collect(lib=None, saved=None, details_fn=None, refresh=False) -> dict
    Build the full report. ``lib`` is a media_library.Library-like object with
    ``scan(kind, force=False)`` and optionally ``find(kind, iid)`` for locating
    EPUB files. ``saved`` defaults to ``book_meta.all()``. ``details_fn`` is an
    optional callable ``(query: str) -> dict`` (e.g. book_details.details) used
    only for books that remain unresolved after file name / EPUB metadata.

summary(report) -> dict
    Counts: total, with_series, without_series, changed, duplicates,
    missing_series_volumes.

check_file(lib, path) -> dict
    Inspect one EPUB path; returns parsed OPF/filename proposal fields. Useful
    for tests and debugging.
"""

from __future__ import annotations

import re
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable
from xml.etree import ElementTree as ET

import book_meta

# Known publication orders. Numbers are canonical series positions. "no number"
# entries use number None and are not counted as missing numbered volumes.
KNOWN_ORDERS: dict[str, dict[int | None, str]] = {
    "Hitchhiker's Guide to the Galaxy": {
        1: "The Hitchhiker's Guide to the Galaxy",
        2: "The Restaurant at the End of the Universe",
        3: "Life, the Universe and Everything",
        4: "So Long, and Thanks for All the Fish",
        5: "Mostly Harmless",
        6: "And Another Thing",
        None: "Young Zaphod Plays It Safe",
    },
    "Dungeon Crawler Carl": {
        1: "Dungeon Crawler Carl",
        2: "Carl's Doomsday Scenario",
        3: "The Dungeon Anarchist's Cookbook",
        4: "The Gate of the Feral Gods",
        5: "The Butcher's Masquerade",
        6: "The Eye of the Bedlam Bride",
        7: "This Inevitable Ruin",
        8: "A Parade of Horribles",
    },
    "Murderbot Diaries": {
        1: "All Systems Red",
        2: "Artificial Condition",
        3: "Rogue Protocol",
        4: "Exit Strategy",
        5: "Network Effect",
        6: "Fugitive Telemetry",
        7: "System Collapse",
        8: "Platform Decay",
    },
}

# Series aliases / folder spellings / title clues -> canonical series name.
SERIES_ALIASES: dict[str, str] = {
    "hitchhiker's guide to the galaxy": "Hitchhiker's Guide to the Galaxy",
    "the hitchhiker's guide to the galaxy": "Hitchhiker's Guide to the Galaxy",
    "hitchhikers guide to the galaxy": "Hitchhiker's Guide to the Galaxy",
    "hhgttg": "Hitchhiker's Guide to the Galaxy",
    "dungeon crawler carl": "Dungeon Crawler Carl",
    "murderbot diaries": "Murderbot Diaries",
    "the murderbot diaries": "Murderbot Diaries",
    "murderbot": "Murderbot Diaries",
    "forgotten colony": "Forgotten Colony",
    "bobiverse": "Bobiverse",
    "bobyverse": "Bobiverse",
    # 2026-11-29 second pass: folder/file spellings that otherwise make bad series folders.
    "arthur c clarke collection rama rama": "Rama",
    "rama": "Rama",
    "the garden of rama": "Rama",
    "barrayar": "Vorkosigan Saga",
    "cetaganda": "Vorkosigan Saga",
    "vor": "Vorkosigan Saga",
    "vorkosigan": "Vorkosigan Saga",
    "vorkosigan saga": "Vorkosigan Saga",
    "miles vorkosigan": "Vorkosigan Saga",
    "books of raksura": "Books of Raksura",
    "the books of raksura": "Books of Raksura",
    "the books of the raksura": "Books of Raksura",
    "stories of the raksura": "Books of Raksura",
    "culture": "The Culture",
    "the culture": "The Culture",
    "cyberiada (the cyberiad)": "The Cyberiad",
    "cyberiada (the cyberiad": "The Cyberiad",
    "destiny s crucible": "Destiny's Crucible",
    "destiny amp 039 s crucible 6 5": "Destiny's Crucible",
    "corporation wars": "Corporation Wars",
    "the corporation wars": "Corporation Wars",
    "expeditionary force 3 5": "Expeditionary Force",
    "expeditionary force book": "Expeditionary Force",
    "hyperion": "Hyperion Cantos",
    "hyperion endymion": "Hyperion Cantos",
    "hyperion cantos": "Hyperion Cantos",
    "interference book": "Interference",
    "locke lamora": "Gentleman Bastard",
    "magic 2 0": "Magic 2.0",
    "off to be the wizard": "Magic 2.0",
    "old man s war": "Old Man's War",
    "old man s war 2": "Old Man's War",
    "old man s war 6 the end of all things": "Old Man's War",
    "old man s war universe": "Old Man's War",
    "passages volume 2 focus on the family book": "Passages",
    "return to big sky country 1 rogue stallion montana mavericks": "Montana Mavericks",
    "star trek tng 54 double helix": "Star Trek: The Next Generation",
    "the complete zero hour s": "Zero Hour",
    "thievesworld": "Thieves World",
}

# Folder/name spellings that should normalize to canonical series.
FOLDER_SERIES_FIXES = {
    "bobyverse": "Bobiverse",
}

# Known title -> (series, number, clean title). 2026-11-29 second pass over the full report:
# OPF metadata and Anna's Archive filenames regularly carry a series name but the wrong number,
# especially for books whose sequel is filed as "#1". Longer/more specific needles come first.
SERIES_TITLE_FIXES: tuple[tuple[str, str, int | float | str, str], ...] = (
    ("douglas adams 5 books set", "Hitchhiker's Guide to the Galaxy", 0,
     "The Hitchhiker's Guide to the Galaxy 1-5 (Five Novels)"),
    ("the hitchhiker guide to the galaxy five novels", "Hitchhiker's Guide to the Galaxy", 0,
     "The Hitchhiker's Guide to the Galaxy 1-5 (Five Novels)"),
    ("young zaphod plays it safe", "Hitchhiker's Guide to the Galaxy", "", "Young Zaphod Plays It Safe"),
    # "Rama II: The Sequel to Rendezvous With Rama" must match "Rama II" first.
    ("rama ii", "Rama", 2, "Rama II"),
    ("rendezvous with rama", "Rama", 1, "Rendezvous with Rama"),
    ("garden of rama", "Rama", 3, "The Garden of Rama"),
    ("rama revealed", "Rama", 4, "Rama Revealed"),
    ("hyperion cantos 4 book bundle", "Hyperion Cantos", 0, "The Hyperion Cantos 4-Book Bundle"),
    ("orphans of the helix", "Hyperion Cantos", 5, "Orphans of the Helix"),
    ("consider phlebas", "The Culture", 1, "Consider Phlebas"),
    ("player of games", "The Culture", 2, "The Player of Games"),
    ("use of weapons", "The Culture", 3, "Use of Weapons"),
    ("excession", "The Culture", 5, "Excession"),
    ("inversions", "The Culture", "", "Inversions"),
    ("look to windward", "The Culture", 7, "Look to Windward"),
    ("surface detail", "The Culture", 9, "Surface Detail"),
    ("hydrogen sonata", "The Culture", 10, "The Hydrogen Sonata"),
    ("old man s war 6 the end of all things", "Old Man's War", 6, "The End of All Things"),
    ("the end of all things", "Old Man's War", 6, "The End of All Things"),
    ("the sagan diary", "Old Man's War", "", "The Sagan Diary"),
    ("the ghost brigades", "Old Man's War", 2, "The Ghost Brigades"),
    ("the last colony", "Old Man's War", 3, "The Last Colony"),
    ("zoe s tale", "Old Man's War", 4, "Zoe's Tale"),
    ("the human division", "Old Man's War", 5, "The Human Division"),
    ("red seas under red skies", "Gentleman Bastard", 2, "Red Seas Under Red Skies"),
    ("the republic of thieves", "Gentleman Bastard", 3, "The Republic of Thieves"),
    ("lies of locke lamora", "Gentleman Bastard", 1, "The Lies of Locke Lamora"),
    ("bottled serpent", "Gentleman Bastard", "", "Locke Lamora and the Bottled Serpent"),
    ("spell or high water", "Magic 2.0", 2, "Spell or High Water"),
    ("unwelcome quest", "Magic 2.0", 3, "An Unwelcome Quest"),
    ("fight and flight", "Magic 2.0", 4, "Fight and Flight"),
    ("out of spite out of mind", "Magic 2.0", 5, "Out of Spite, Out of Mind"),
    ("vexed generation", "Magic 2.0", 6, "The Vexed Generation"),
    ("off to be the wizard", "Magic 2.0", 1, "Off to Be the Wizard"),
    ("gentleman jole and the red queen", "Vorkosigan Saga", "", "Gentleman Jole and the Red Queen"),
    ("the mountains of mourning", "Vorkosigan Saga", "", "The Mountains of Mourning"),
)

# Last-mile cleanup seen in the saved report: OPF authors sometimes contain the title or "Downloaded",
# and a few titles keep an archive prefix/number. Keys are (series, normalised title).
AUTHOR_TEXT_FIXES: dict[tuple[str, str], str] = {
    ("Books of Raksura", "the edge of worlds"): "Martha Wells",
    ("Rama", "the garden of rama"): "Arthur C. Clarke",
    ("Rama", "rama revealed"): "Arthur C. Clarke",
    ("Hyperion Cantos", "orphans of the helix"): "Dan Simmons",
    ("Murderbot Diaries", "all systems red"): "Martha Wells",
    ("Murderbot Diaries", "artificial condition"): "Martha Wells",
    ("Murderbot Diaries", "rogue protocol"): "Martha Wells",
    ("Murderbot Diaries", "fugitive telemetry"): "Martha Wells",
    ("Vorkosigan Saga", "the mountains of mourning"): "Lois McMaster Bujold",
    ("Star Trek: The Next Generation", "star trek tng 54 double helix 4 quarantine"): "John Vornholt",
    ("Star Trek: The Next Generation", "double helix 4 quarantine"): "John Vornholt",
    ("Thieves World", "thievesworld 10 aftermath"): "Various",
    ("Thieves World", "aftermath"): "Various",
    ("Thursday Next", "jasper fforde thursday next 02 lost in a good book"): "Jasper Fforde",
    ("Quantum Earth", "earthside quantum earth book 2"): "Dennis E. Taylor",
}

TITLE_TEXT_FIXES: dict[tuple[str, str], str] = {
    ("Books of Raksura", "eng martha wells the books of the raksura 04"): "The Edge of Worlds",
    ("Children of Time", "children of time 2 children of ruin"): "Children of Ruin",
    ("Old Man's War", "old man 27 s war"): "Old Man's War",
    ("Old Man's War", "old man 27s war"): "Old Man's War",
    ("Vorkosigan Saga", "cryoburn arc"): "Cryoburn",
    ("Vorkosigan Saga", "miles vorkosigan 2 the vor game"): "The Vor Game",
    ("Star Trek: The Next Generation", "star trek tng 54 double helix 4 quarantine"): "Double Helix 4: Quarantine",
    ("Thieves World", "thievesworld 10 aftermath"): "Aftermath",
    ("Thursday Next", "jasper fforde thursday next 02 lost in a good book"): "Lost in a Good Book",
    ("Quantum Earth", "earthside quantum earth book 2"): "Earthside",
}

BOX_SET_RE = re.compile(
    r"\b(complete\s+series|complete\s+collection|box(?:ed)?\s+set|\d+\s+books?\s+set|books?\s+set|books?\s+\d+\s*[-–]\s*\d+|\d+\s*[-–]\s*\d+\s*\(complete\))\b",
    re.I,
)

# Filename patterns. Keep conservative: false positives are worse than missing.
BRACKET_SERIES_RE = re.compile(
    r"^\[(?P<series>.+?)\s*[_ ]+(?P<n>\d{1,3})(?:\s*[-–]\s*[^\]]+)?\]\s*(?P<rest>.+)$"
)
# Some Anna's Archive names omit the number in brackets: [Series - Series] Title... Book 3
BRACKET_SERIES_NO_NUM_RE = re.compile(
    r"^\[(?P<series>.+?)\s*[-–]\s*(?P=series)\]\s*(?P<rest>.+)$",
    re.I,
)
BOOK_NUM_IN_TEXT_RE = re.compile(r"\bBook\s*(?P<n>\d{1,3})\b", re.I)
# "Title_ Series, Book N" or "Title - Series, Book N"
SERIES_BOOK_RE = re.compile(
    r"^(?P<title>.+?)\s*[_\-–—:,]\s*(?P<series>.+?),\s*Book\s*(?P<n>\d{1,3})\b",
    re.I,
)
PAREN_SERIES_RE = re.compile(r"\((?P<series>[^()]+?)\s*#\s*(?P<n>\d{1,3})\)")
TRAILING_NUM_RE = re.compile(r"^(?P<title>.+?)\s*\((?P<n>\d{1,3})\)\s*$")
AUTHOR_BRACES_RE = re.compile(r"\{(?P<author>[^{}]+)\}")
YEAR_RE = re.compile(r"\((?:19|20)\d{2}\)")
HTML_ENTITY_RE = re.compile(r"&(?:#39|#039|apos|quot|amp|lt|gt);|&#\d+;|&#x[0-9a-f]+;", re.I)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _text(value: Any, limit: int = 160) -> str:
    if value is None:
        return ""
    text = re.sub(r"[\x00-\x1f\x7f]", " ", str(value))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _norm_number(value: Any) -> int | float | str:
    if value is None or isinstance(value, bool) or value == "":
        return ""
    try:
        n = float(str(value).strip())
    except (TypeError, ValueError):
        return ""
    if not 0 <= n <= 9999:
        return ""
    return int(n) if n.is_integer() else round(n, 2)


def _clean_mangled(text: str) -> str:
    """Fix common mangled filename characters from Anna's Archive/LibGen names."""
    s = str(text or "")
    replacements = {
        "&_039_s": "'s",
        "&_039_": "'",
        "&#039;": "'",
        "&#39;": "'",
        "&apos;": "'",
        "&quot;": '"',
        "&amp;": "&",
        "&lt;": "<",
        "&gt;": ">",
        "_39_s": "'s",
    }
    for old, new in replacements.items():
        s = s.replace(old, new)
    # Decode remaining numeric entities conservatively.
    def _ent(m: re.Match[str]) -> str:
        ent = m.group(0)
        if ent.lower() in ("&#39;", "&#039;", "&apos;"):
            return "'"
        if ent.lower() == "&amp;":
            return "&"
        if ent.lower() == "&quot;":
            return '"'
        if ent.lower().startswith("&#x"):
            try:
                return chr(int(ent[3:-1], 16))
            except (ValueError, OverflowError):
                return ent
        if ent.startswith("&#"):
            try:
                return chr(int(ent[2:-1]))
            except (ValueError, OverflowError):
                return ent
        return ent

    s = HTML_ENTITY_RE.sub(_ent, s)
    # Underscores in names like "Carl&_039_s" became "'s" above; remaining underscores
    # often stand for spaces, but ": " is common in "Title_ Subtitle" patterns. Use a
    # conservative heuristic: " _ " or "_ " near words -> ": " only when followed by
    # capitalized word and looks like subtitle separator; otherwise space.
    s = s.replace("___", " - ")
    s = re.sub(r"(?<=\w)_(?=\w)", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


@lru_cache(maxsize=20000)   # the same known titles and names are compared for every book
def _norm_text(text: str) -> str:
    return _NON_ALNUM_RE.sub(" ", _clean_mangled(text).casefold()).strip()


def canonical_series(name: str) -> str:
    raw = _clean_mangled(name).strip(" -–—:[]()")
    if not raw:
        return ""
    return _series_names().get(_norm_text(raw), raw)


@lru_cache(maxsize=1)
def _series_names() -> dict[str, str]:
    """Every known spelling -> the series name. Keys are written for humans (apostrophes, spaces), so they are
    normalized here, or entries like "Destiny's Crucible" never match. The first entry for a spelling wins."""
    out: dict[str, str] = {}
    known = [(spelling, k) for k in KNOWN_ORDERS for spelling in (k, k.replace("The ", "", 1))]
    for spelling, series in (*SERIES_ALIASES.items(), *FOLDER_SERIES_FIXES.items(), *known):
        out.setdefault(_norm_text(spelling), series)
    return out


def _series_from_folder(folder: str) -> str:
    parts = [p for p in str(folder or "").replace("\\", "/").split("/") if p and p not in (".", "..")]
    if not parts:
        return ""
    # Prefer deepest folder that looks like a known series/fix.
    for part in reversed(parts):
        cleaned = _clean_mangled(part)
        folded = _norm_text(cleaned)
        if folded in SERIES_ALIASES or folded in {_norm_text(k) for k in FOLDER_SERIES_FIXES}:
            return canonical_series(cleaned)
    return ""


def _parse_filename(name: str) -> dict[str, Any]:
    """Extract proposed metadata from a filename/stem."""
    stem = Path(name).stem
    raw = _clean_mangled(stem)
    out: dict[str, Any] = {"title": "", "author": "", "series": "", "number": "", "reason": []}

    m_author = AUTHOR_BRACES_RE.search(raw)
    if m_author:
        out["author"] = _text(m_author.group("author"))
        out["reason"].append("author from filename")
    # Remove year and trailing archive hash clutter.
    working = AUTHOR_BRACES_RE.sub("", raw)
    working = YEAR_RE.sub("", working)
    working = re.sub(r"\s*--\s*[A-Za-z0-9]{8,}.*$", "", working)  # Anna's Archive hash tail
    working = re.sub(r"\s+", " ", working).strip(" -–—")

    m = BRACKET_SERIES_RE.match(working)
    if m:
        series = canonical_series(m.group("series"))
        title = _clean_mangled(m.group("rest")).strip(" -–—")
        # Handle duplicated bracket title "[Series N - Series N] Title" where rest may include series again.
        title = re.sub(rf"^{re.escape(_clean_mangled(m.group('series')))}\s*[_\-–—:]\s*", "", title, flags=re.I)
        out.update({"series": series, "number": _norm_number(m.group("n")), "title": _text(title)})
        out["reason"].append("series/number from bracket filename")
        return out

    m = BRACKET_SERIES_NO_NUM_RE.match(working)
    if m:
        series = canonical_series(m.group("series"))
        title = _clean_mangled(m.group("rest")).strip(" -–—")
        title = re.sub(rf"^{re.escape(_clean_mangled(m.group('series')))}\s*[_\-–—:]\s*", "", title, flags=re.I)
        num_match = BOOK_NUM_IN_TEXT_RE.search(title)
        out.update({"series": series, "number": _norm_number(num_match.group("n")) if num_match else "", "title": _text(title)})
        out["reason"].append("series from bracket filename" + ("; number from filename text" if num_match else ""))
        return out

    m = SERIES_BOOK_RE.match(working)
    if m:
        out.update({
            "title": _text(_clean_mangled(m.group("title"))),
            "series": canonical_series(m.group("series")),
            "number": _norm_number(m.group("n")),
        })
        out["reason"].append("series/number from 'Series, Book N' filename")
        return out

    m = PAREN_SERIES_RE.search(working)
    if m:
        title = PAREN_SERIES_RE.sub("", working).strip(" -–—")
        out.update({
            "title": _text(_clean_mangled(title)),
            "series": canonical_series(m.group("series")),
            "number": _norm_number(m.group("n")),
        })
        out["reason"].append("series/number from '(Series #N)' filename")
        return out

    m = TRAILING_NUM_RE.match(working)
    if m:
        title = _clean_mangled(m.group("title")).strip(" -–—")
        n = _norm_number(m.group("n"))
        # Plain "(2)" at end of filename is often a duplicate/copy marker, not a series number.
        # Only keep it when the title itself signals a known series/book context.
        if isinstance(n, int) and not BOX_SET_RE.search(title):
            out.update({"title": _text(title), "number": n, "_weak_number": True})
            out["reason"].append("trailing number from filename")
            return out

    # Fallback: clean title from stem.
    cleaned = _clean_mangled(working)
    cleaned = re.sub(r"\s*--\s*", " - ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–—")
    out["title"] = _text(cleaned)
    return out


def _opf_text(elem: ET.Element | None) -> str:
    if elem is None or elem.text is None:
        return ""
    return _text(" ".join(elem.itertext()))


def _read_epub_opf(path: Path) -> dict[str, Any]:
    """Read EPUB OPF metadata. Returns empty fields on any error."""
    out: dict[str, Any] = {"title": "", "author": "", "series": "", "number": "", "reason": []}
    try:
        with zipfile.ZipFile(path) as z:
            opf_name = None
            try:
                container = ET.fromstring(z.read("META-INF/container.xml"))
                for rootfile in container.iter():
                    if rootfile.tag.rsplit("}", 1)[-1] == "rootfile":
                        opf_name = rootfile.attrib.get("full-path")
                        if opf_name:
                            break
            except Exception:  # noqa: BLE001 - malformed container
                opf_name = None
            if not opf_name:
                opfs = [n for n in z.namelist() if n.lower().endswith(".opf")]
                opf_name = opfs[0] if opfs else None
            if not opf_name:
                return out
            root = ET.fromstring(z.read(opf_name))
    except Exception:  # noqa: BLE001 - unreadable/non-epub
        return out

    ns = {
        "dc": "http://purl.org/dc/elements/1.1/",
        "opf": "http://www.idpf.org/2007/opf",
    }
    # Title
    title = ""
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] == "title" and el.tag.startswith("{http://purl.org/dc/"):
            title = _opf_text(el)
            if title:
                break
    if not title:
        title = _opf_text(root.find(".//dc:title", ns))
    if title:
        out["title"] = _clean_mangled(title)
        out["reason"].append("title from EPUB OPF")

    # Creator/author
    authors: list[str] = []
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] == "creator" and el.tag.startswith("{http://purl.org/dc/"):
            val = _opf_text(el)
            if val:
                authors.append(_clean_mangled(val))
    if not authors:
        for el in root.findall(".//dc:creator", ns):
            val = _opf_text(el)
            if val:
                authors.append(_clean_mangled(val))
    if authors:
        out["author"] = _text(", ".join(dict.fromkeys(authors)))
        out["reason"].append("author from EPUB OPF")

    # Calibre series / belongs-to-collection
    series = ""
    number: Any = ""
    for meta in root.iter():
        if meta.tag.rsplit("}", 1)[-1] != "meta":
            continue
        attrs = {str(k).lower(): v for k, v in meta.attrib.items()}
        name = attrs.get("name", "").lower()
        prop = attrs.get("property", "").lower()
        content = attrs.get("content") or _opf_text(meta)
        if name == "calibre:series" and content:
            series = _clean_mangled(content)
        elif name == "calibre:series_index" and content:
            number = _norm_number(content)
        elif prop == "belongs-to-collection" and content:
            series = series or _clean_mangled(content)
        elif prop == "group-position" and content:
            number = number if number != "" else _norm_number(content)
        elif prop == "calibre:series" and content:
            series = series or _clean_mangled(content)

    # EPUB3 calibre-style meta: <meta refines="#id" property="..." > may be rare; also check
    # meta with property="belongs-to-collection" and id, then matching group-position refines.
    if not series or number == "":
        collection_ids: dict[str, str] = {}
        for meta in root.iter():
            if meta.tag.rsplit("}", 1)[-1] != "meta":
                continue
            attrs = {str(k).lower(): v for k, v in meta.attrib.items()}
            prop = attrs.get("property", "").lower()
            content = attrs.get("content") or _opf_text(meta)
            mid = attrs.get("id", "")
            if prop == "belongs-to-collection" and content and mid:
                collection_ids["#" + mid] = _clean_mangled(content)
        for meta in root.iter():
            if meta.tag.rsplit("}", 1)[-1] != "meta":
                continue
            attrs = {str(k).lower(): v for k, v in meta.attrib.items()}
            prop = attrs.get("property", "").lower()
            refines = attrs.get("refines", "")
            content = attrs.get("content") or _opf_text(meta)
            if prop == "group-position" and refines in collection_ids and content:
                series = series or collection_ids[refines]
                number = number if number != "" else _norm_number(content)

    if series:
        out["series"] = canonical_series(series)
        out["reason"].append("series from EPUB OPF")
    if number != "":
        out["number"] = number
        out["reason"].append("number from EPUB OPF")
    return out


def _merge_proposal(*sources: dict[str, Any]) -> dict[str, Any]:
    """Merge proposal sources in priority order (first non-empty wins per field)."""
    out = {"title": "", "author": "", "series": "", "number": "", "reasons": [], "_weak_number": False}
    for src in sources:
        for field in ("title", "author", "series"):
            val = _text(src.get(field))
            if val and not out[field]:
                out[field] = val
        num = src.get("number", "")
        if out["number"] == "" and num != "":
            out["number"] = _norm_number(num)
            out["_weak_number"] = bool(src.get("_weak_number"))
        for reason in src.get("reason") or src.get("reasons") or []:
            if reason and reason not in out["reasons"]:
                out["reasons"].append(reason)
    out["series"] = canonical_series(out["series"]) if out["series"] else ""
    return out


def _find_path(lib: Any, row: dict[str, Any]) -> Path | None:
    iid = str(row.get("id") or "")
    if not iid or lib is None:
        return None
    finder = getattr(lib, "find", None)
    if not callable(finder):
        return None
    try:
        p = finder("books", iid)
    except Exception:  # noqa: BLE001
        return None
    return Path(p) if p else None


def _title_similarity(a: str, b: str) -> float:
    aa = set(_norm_text(a).split())
    bb = set(_norm_text(b).split())
    if not aa or not bb:
        return 0.0
    return len(aa & bb) / max(1, len(aa | bb))


def _is_box_set_text(text: str) -> bool:
    t = _clean_mangled(text or "")
    return bool(BOX_SET_RE.search(t))


@lru_cache(maxsize=20000)
def _lookup_norm(text: str) -> str:
    t = _norm_text(text)
    t = re.sub(r"^\d+\s+", "", t)  # leading "1. "
    t = t.replace("hitch hikers", "hitchhikers").replace("hitchhiker s", "hitchhikers")
    t = re.sub(r"\b(the|a|an)\b", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _known_title_lookup(title: str, *, allow_loose: bool = False) -> tuple[str, int | float | str, str, str] | None:
    """Find a known series title match. Returns (series, number, canonical_title, reason)."""
    title_n = _norm_text(title)
    if not title_n:
        return None
    # Exact normalized match first.
    for known, order in KNOWN_ORDERS.items():
        for num, canonical_title in order.items():
            if title_n == _norm_text(canonical_title):
                return known, ("" if num is None else num), canonical_title, f"matched known title in {known}"
    # Normalized/typo-tolerant exact match (handles "1. The Hitch Hikers Guide to Galaxy").
    title_l = _lookup_norm(title)
    for known, order in KNOWN_ORDERS.items():
        for num, canonical_title in order.items():
            if title_l and title_l == _lookup_norm(canonical_title):
                return known, ("" if num is None else num), canonical_title, f"matched known title in {known}"
    if not allow_loose:
        return None
    best: tuple[float, int, str, int | float | str, str] | None = None
    for known, order in KNOWN_ORDERS.items():
        for num, canonical_title in order.items():
            c_norm = _norm_text(canonical_title)
            sim = _title_similarity(title_n, c_norm)
            c_l = _lookup_norm(canonical_title)
            sim = max(sim, _title_similarity(title_l, c_l))
            if sim < 0.72:
                if len(c_norm.split()) >= 4:
                    c_words = set(c_l.split())
                    t_words = set(title_l.split())
                    overlap = len(t_words & c_words) / max(1, len(c_words))
                    if overlap < 0.72:
                        continue
                    sim = max(sim, overlap - 0.03)
                else:
                    continue
            score = (sim, len(c_norm.split()), known, num, canonical_title)
            if best is None or score[:2] > best[:2]:
                best = score
    if best is None:
        return None
    _, _, known, num, canonical_title = best
    return known, ("" if num is None else num), canonical_title, f"matched known title in {known}"


def _known_series_match(series: str, title: str) -> tuple[str, int | float | str, str]:
    """If title/series clearly belongs to a known order, return canonical match."""
    series_c = canonical_series(series) if series else ""
    title_n = _norm_text(title)
    # Direct series name match.
    for known, order in KNOWN_ORDERS.items():
        if series_c == known:
            for num, canonical_title in order.items():
                c_norm = _norm_text(canonical_title)
                if title_n and (title_n == c_norm or (not _is_box_set_text(title) and (c_norm in title_n or title_n in c_norm))):
                    return known, "" if num is None else num, f"matched known order: {known}"
            return known, "", ""
    # No series but title matches a known title exactly/strongly.
    match = _known_title_lookup(title, allow_loose=not _is_box_set_text(title))
    if match:
        known, num, _, reason = match
        return known, num, reason
    # Young Zaphod special case.
    if "young zaphod plays it safe" in title_n:
        return "Hitchhiker's Guide to the Galaxy", "", "matched known Hitchhiker's short story"
    return series_c, "", ""


def _clean_title_noise(title: str, series: str = "") -> str:
    t = _clean_mangled(title or "")
    t = re.sub(r"^\s*\d+[\.\)]\s*", "", t)  # leading "1. "
    # Remove trailing "Book N" / series echoes common in OPF titles.
    if series:
        s = re.escape(_clean_mangled(series))
        t = re.sub(rf"\b{s}\s*Book\s*\d+\b", "", t, flags=re.I)
        t = re.sub(rf"\bBook\s*\d+\b\s*[:\-–—]*\s*{s}\b", "", t, flags=re.I)
    t = re.sub(r"\bBook\s*\d+\b", "", t, flags=re.I)
    # Remove stray year/publisher tails left after bracket parsing cleanup.
    t = re.sub(r"\((?:19|20)\d{2}[^)]*\)\s*$", "", t)
    t = re.sub(r"\s*[_\-–—:]+\s*\([^)]*(?:19|20)\d{2}[^)]*\)\s*$", "", t)
    t = re.sub(r"\s*[_\-–—:]+\s*$", "", t)
    t = re.sub(r"\s+", " ", t).strip(" -–—:_")
    return t


def _apply_special_cases(row: dict[str, Any], proposal: dict[str, Any], file_name: str) -> None:
    title_n = _norm_text(proposal.get("title") or row.get("title") or file_name)
    folder = str(row.get("folder") or "")
    folder_n = _norm_text(folder)
    name_n = _norm_text(file_name)
    raw_title = _clean_mangled(proposal.get("title") or row.get("title") or file_name)

    # Curated corrections from the 2026-11-29 full audit. These win over filename/OPF series
    # numbers, which are often the number of a different book in the same series.
    for needle, known_series, known_num, clean_title in SERIES_TITLE_FIXES:
        if needle in title_n or needle in name_n:
            proposal["series"] = known_series
            proposal["number"] = known_num
            proposal["title"] = clean_title
            reason = f"known series/title correction: {clean_title}"
            if reason not in proposal.get("reasons", []):
                proposal.setdefault("reasons", []).append(reason)
            return

    # Bobiverse folder spelling.
    if "bobyverse" in folder_n or "bobyverse" in name_n:
        if not proposal.get("series"):
            proposal["series"] = "Bobiverse"
            proposal["reasons"].append("Bobiverse folder spelling normalized")
        elif canonical_series(proposal["series"]) == "Bobiverse":
            proposal["series"] = "Bobiverse"

    # Forgotten Colony box set.
    if "forgotten colony" in title_n or "forgotten colony" in folder_n or "forgotten colony" in name_n:
        if BOX_SET_RE.search(_clean_mangled(file_name)) or BOX_SET_RE.search(raw_title) or (
            "complete" in title_n and "forgotten colony" in title_n
        ):
            proposal["series"] = "Forgotten Colony"
            proposal["number"] = 0
            proposal["title"] = "Forgotten Colony 1-5 (complete)"
            proposal["reasons"].append("Forgotten Colony box set normalized")
            return

    # Generic box sets: keep as box set (number 0) and do not map to a single known volume.
    if _is_box_set_text(raw_title) or _is_box_set_text(file_name):
        proposal["number"] = 0
        cleaned = _clean_title_noise(raw_title, proposal.get("series", ""))
        if cleaned:
            proposal["title"] = cleaned
        if "box set detected" not in proposal["reasons"]:
            proposal["reasons"].append("box set detected")
        return

    # Known-order series/title matching fills gaps and can correct bad OPF series/number.
    series_c = canonical_series(proposal.get("series") or "")
    if series_c in KNOWN_ORDERS:
        match = _known_title_lookup(raw_title, allow_loose=not _is_box_set_text(raw_title))
        if match and match[0] == series_c:
            _, known_num, canonical_title, reason = match
            proposal["series"] = series_c
            proposal["number"] = known_num
            if not _is_box_set_text(raw_title):
                proposal["title"] = canonical_title
            if reason and reason not in proposal["reasons"]:
                proposal["reasons"].append(reason)
        else:
            cleaned = _clean_title_noise(raw_title, series_c)
            match2 = _known_title_lookup(cleaned, allow_loose=not _is_box_set_text(cleaned))
            if match2 and match2[0] == series_c:
                _, known_num, canonical_title, reason = match2
                proposal["series"] = series_c
                proposal["number"] = known_num
                if not _is_box_set_text(cleaned):
                    proposal["title"] = canonical_title
                if reason and reason not in proposal["reasons"]:
                    proposal["reasons"].append(reason)
            else:
                known_series, known_num, reason = _known_series_match(proposal.get("series") or "", cleaned)
                if known_series:
                    proposal["series"] = known_series
                    if proposal.get("number") == "" and known_num != "":
                        proposal["number"] = known_num
                    if reason and reason not in proposal["reasons"]:
                        proposal["reasons"].append(reason)
                if proposal.get("title"):
                    proposal["title"] = _clean_title_noise(proposal["title"], proposal.get("series", ""))
    else:
        # Try filename stem too - OPF titles can be noisy/misleading.
        file_stem = _clean_mangled(Path(file_name).stem)
        raw_candidates = [raw_title, file_stem, _clean_title_noise(raw_title, series_c), _clean_title_noise(file_stem, series_c)]
        match = None
        for cand in raw_candidates:
            if not cand or _is_box_set_text(cand):
                continue
            m = _known_title_lookup(cand, allow_loose=True)
            if m:
                match = m
                break
        # Also try filename/title fragments split by '--' / separators for messy archive names.
        if not match:
            for cand in raw_candidates:
                for frag in re.split(r"\s*(?:--+|[|/;])\s*", _clean_mangled(cand)):
                    frag = frag.strip()
                    if len(frag) < 4 or _is_box_set_text(frag):
                        continue
                    m = _known_title_lookup(_clean_title_noise(frag, series_c), allow_loose=True)
                    if m:
                        match = m
                        break
                if match:
                    break
        # Last resort: look for known canonical titles as substrings in normalized text.
        if not match:
            hay = " ".join(_norm_text(c) for c in raw_candidates if c)
            for known, order in KNOWN_ORDERS.items():
                for num, canonical_title in order.items():
                    needle = _norm_text(canonical_title)
                    if needle and needle in hay and not _is_box_set_text(hay):
                        match = (known, "" if num is None else num, canonical_title, f"matched known title in {known}")
                        break
                if match:
                    break
        if match:
            known_series, known_num, canonical_title, reason = match
            proposal["series"] = known_series
            proposal["number"] = known_num
            if not _is_box_set_text(raw_title) and not _is_box_set_text(file_stem):
                proposal["title"] = canonical_title
            if reason and reason not in proposal["reasons"]:
                proposal["reasons"].append(reason)
        else:
            known_series, known_num, reason = _known_series_match(proposal.get("series") or "", _clean_title_noise(raw_title, series_c))
            if known_series:
                proposal["series"] = known_series
                if proposal.get("number") == "" and known_num != "":
                    proposal["number"] = known_num
                if reason and reason not in proposal["reasons"]:
                    proposal["reasons"].append(reason)

    # Hitchhiker's short story: no number.
    if canonical_series(proposal.get("series")) == "Hitchhiker's Guide to the Galaxy" and "young zaphod plays it safe" in _norm_text(proposal.get("title") or raw_title):
        proposal["number"] = ""
        proposal["title"] = "Young Zaphod Plays It Safe"
        if "matched known Hitchhiker's short story" not in proposal["reasons"]:
            proposal["reasons"].append("matched known Hitchhiker's short story")

    # Murderbot: Rapport is related but not in the 8-book main order.
    if canonical_series(proposal.get("series")) == "Murderbot Diaries":
        title_norm = _norm_text(proposal.get("title") or raw_title)
        if "rapport friendship solidarity communion empathy" in title_norm or title_norm == "rapport":
            proposal["number"] = ""
            proposal["title"] = "Rapport: Friendship, Solidarity, Communion, Empathy"
            if "Murderbot related work outside 8-book order" not in proposal["reasons"]:
                proposal["reasons"].append("Murderbot related work outside 8-book order")


def _current_from_row(row: dict[str, Any], saved: dict[str, Any]) -> dict[str, Any]:
    # Current values are what the app effectively shows: saved metadata over filename/folder guess.
    guess = book_meta.derived(Path(str(row.get("name") or "book")), row)
    cur = {}
    for k in ("title", "author", "series"):
        cur[k] = _text(saved.get(k)) or _text(guess.get(k)) or _text(row.get(k))
    cur["number"] = saved.get("number", "") if saved.get("number", "") != "" else guess.get("number", "")
    cur["number"] = _norm_number(cur["number"])
    # If row already has series/number (from scan enrichment), prefer saved, then row.
    if not cur["series"] and row.get("series"):
        cur["series"] = _text(row.get("series"))
    if cur["number"] == "" and row.get("number", "") != "":
        cur["number"] = _norm_number(row.get("number"))
    cur["series"] = canonical_series(cur["series"]) if cur["series"] else ""
    return cur


def _details_proposal(details_fn: Callable[[str], dict[str, Any]] | None, row: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    out = {"title": "", "author": "", "series": "", "number": "", "reason": []}
    if not callable(details_fn):
        return out
    # Only use for unresolved cases to avoid unnecessary lookups.
    if current.get("series") and current.get("number") != "":
        return out
    query = current.get("title") or row.get("title") or row.get("name") or ""
    query = _clean_mangled(str(query))
    if len(query) < 2:
        return out
    try:
        info = details_fn(query) or {}
    except Exception:  # noqa: BLE001 - optional lookup
        return out
    if not isinstance(info, dict):
        return out
    if info.get("title"):
        out["title"] = _text(info.get("title"))
    if info.get("author"):
        out["author"] = _text(info.get("author"))
    cats = info.get("categories") or []
    # book_details Open Library path puts subjects in categories; series-like subjects are rare,
    # but some sources include "Series Name" or "series:...". Be conservative.
    for cat in cats:
        c = _clean_mangled(str(cat))
        low = c.casefold()
        if low.startswith("series:"):
            out["series"] = canonical_series(c.split(":", 1)[1])
            out["reason"].append("series from details lookup")
            break
        if canonical_series(c) in KNOWN_ORDERS or canonical_series(c) in ("Forgotten Colony", "Bobiverse"):
            out["series"] = canonical_series(c)
            out["reason"].append("series from details lookup")
            break
    if any(out.get(k) for k in ("title", "author", "series", "number")):
        out["reason"].append("details lookup")
    return out


def _final_text_fixes(proposal: dict[str, Any]) -> None:
    """Small hand-checked corrections that are safer keyed by the finished series/title pair."""
    series = canonical_series(str(proposal.get("series") or ""))
    title_key = _norm_text(proposal.get("title") or "")
    pair = (series, title_key)
    if pair in TITLE_TEXT_FIXES:
        proposal["title"] = TITLE_TEXT_FIXES[pair]
        proposal.setdefault("reasons", []).append("title corrected from audited report")
        pair = (series, _norm_text(proposal["title"]))
    if pair in AUTHOR_TEXT_FIXES:
        proposal["author"] = AUTHOR_TEXT_FIXES[pair]
        proposal.setdefault("reasons", []).append("author corrected from audited report")
    elif series == "Murderbot Diaries" and _norm_text(proposal.get("author") or "") in ("", "unknown", "downloaded"):
        proposal["author"] = "Martha Wells"
        proposal.setdefault("reasons", []).append("author corrected from audited report")


def check_file(lib: Any, path: str | Path) -> dict[str, Any]:
    """Inspect one EPUB/file path and return filename+OPF proposal fields."""
    p = Path(path)
    fname = p.name
    proposal = _merge_proposal(_read_epub_opf(p), _parse_filename(fname))
    _apply_special_cases({"title": proposal.get("title", ""), "folder": str(p.parent)}, proposal, fname)
    proposal.setdefault("reasons", [])
    proposal["file"] = fname
    proposal["path"] = str(p)
    return proposal


def collect(lib: Any = None, saved: dict[str, dict[str, Any]] | None = None,
            details_fn: Callable[[str], dict[str, Any]] | None = None, refresh: bool = False) -> dict[str, Any]:
    """Build a full report for all books in the library.

    Returns a dict with keys: ``rows``, ``duplicates``, ``missing``, ``summary``.
    Each row has: id, file, folder, current, proposed, reason, changed.
    """
    if saved is None:
        saved = book_meta.all()
    rows_in: list[dict[str, Any]] = []
    if lib is not None and hasattr(lib, "scan"):
        rows_in = list(lib.scan("books", bool(refresh)) or [])

    report_rows: list[dict[str, Any]] = []
    for row in rows_in:
        iid = str(row.get("id") or "")
        file_name = str(row.get("name") or row.get("title") or iid)
        saved_row = saved.get(iid, {}) if isinstance(saved, dict) else {}
        current = _current_from_row(row, saved_row if isinstance(saved_row, dict) else {})

        fname_prop = _parse_filename(file_name)
        opf_prop = {"title": "", "author": "", "series": "", "number": "", "reason": []}
        path = _find_path(lib, row)
        ext = str(row.get("ext") or Path(file_name).suffix.lstrip(".")).lower()
        if path and ext == "epub":
            opf_prop = _read_epub_opf(path)

        # Folder can give a series hint (Bobiverse/bobyverse, known series folders).
        folder_series = _series_from_folder(str(row.get("folder") or ""))
        folder_prop = {"series": folder_series, "reason": ["series from folder"] if folder_series else []}

        # OPF metadata is authoritative when present; filename fills gaps (series/number patterns,
        # author braces, mangled cleanup). Folder gives series hint.
        proposal = _merge_proposal(opf_prop, fname_prop, folder_prop)
        _apply_special_cases(row, proposal, file_name)

        # Optional details lookup only when still unresolved.
        unresolved = not proposal.get("series") or proposal.get("number") == ""
        if unresolved:
            details_prop = _details_proposal(details_fn, row, {**current, **{k: proposal.get(k) or current.get(k) for k in current}})
            proposal = _merge_proposal(proposal, details_prop)
            _apply_special_cases(row, proposal, file_name)

        # Fill any missing proposed fields with current values so proposal is complete.
        final_prop = {
            "title": _text(proposal.get("title") or current.get("title") or row.get("title") or ""),
            "author": _text(proposal.get("author") or current.get("author") or ""),
            "series": canonical_series(proposal.get("series") or current.get("series") or ""),
            "number": _norm_number(proposal.get("number") if proposal.get("number") != "" else current.get("number", "")),
        }
        special = {**final_prop, "reasons": list(proposal.get("reasons", [])), "_weak_number": bool(proposal.get("_weak_number"))}
        _apply_special_cases(row, special, file_name)
        final_prop["title"] = _text(special.get("title") or final_prop["title"])
        final_prop["author"] = _text(special.get("author") or final_prop["author"])
        final_prop["series"] = canonical_series(special.get("series") or final_prop["series"])
        final_prop["number"] = _norm_number(special.get("number", final_prop["number"]))
        _final_text_fixes(final_prop)
        # A plain trailing "(2)" is usually a duplicate-copy marker; keep it only when we
        # have series context or it matches current/saved metadata/known order.
        if special.get("_weak_number"):
            cur_num = _norm_number(current.get("number", ""))
            saved_num = _norm_number((saved_row or {}).get("number", "")) if isinstance(saved_row, dict) else ""
            known_series, known_num, _ = _known_series_match(final_prop.get("series", ""), final_prop.get("title", ""))
            preferred = ""
            if known_series and known_num != "":
                preferred = known_num
            elif saved_num != "":
                preferred = saved_num
            elif cur_num != "":
                preferred = cur_num
            if preferred != "":
                if _norm_number(preferred) != _norm_number(final_prop.get("number", "")):
                    final_prop["number"] = _norm_number(preferred)
                    reasons = [r for r in proposal.get("reasons", []) if r != "trailing number from filename"]
                    proposal["reasons"] = reasons
            elif not final_prop.get("series"):
                final_prop["number"] = ""
                reasons = [r for r in proposal.get("reasons", []) if r != "trailing number from filename"]
                proposal["reasons"] = reasons
        reasons = list(proposal.get("reasons", []))
        for r in special.get("reasons", []):
            if r not in reasons:
                reasons.append(r)

        changed = any(_text(current.get(k)) != _text(final_prop.get(k)) for k in ("title", "author", "series")) or \
            _norm_number(current.get("number", "")) != _norm_number(final_prop.get("number", ""))
        reason = "; ".join(reasons) if reasons else ("no change" if not changed else "normalized metadata")

        report_rows.append({
            "id": iid,
            "file": file_name,
            "folder": str(row.get("folder") or ""),
            "ext": ext,
            "size": int(row.get("size") or 0),
            "audio_size": int(row.get("audio_size") or 0),
            "current": current,
            "proposed": final_prop,
            "reason": reason,
            "changed": changed,
        })

    duplicates = _find_duplicates(report_rows)
    missing = _missing_volumes(report_rows)
    report = {"rows": report_rows, "duplicates": duplicates, "missing": missing}
    report["summary"] = summary(report)
    return report


def _title_match(a: str, b: str) -> bool:
    an = _norm_text(a)
    bn = _norm_text(b)
    if not an or not bn:
        return False
    if an == bn:
        return True
    sim = _title_similarity(an, bn)
    if sim >= 0.84:
        return True
    # Containment helps with minor subtitle noise, but avoid short accidental matches.
    shorter, longer = (an, bn) if len(an) <= len(bn) else (bn, an)
    return len(shorter.split()) >= 3 and shorter in longer


def _dup_key(row: dict[str, Any]) -> tuple[str, str, str] | None:
    p = row.get("proposed") or {}
    series = canonical_series(p.get("series") or "")
    num = _norm_number(p.get("number", ""))
    title_n = _norm_text(p.get("title") or "")
    # Do not group by series+number alone: explicit different titles may be anthology/subseries
    # entries (e.g. Culture #5 Excession vs #6 Inversions misfiled as #5 in some sources).
    # We still group obvious same-work duplicates by checking titles in _find_duplicates.
    if series and num != "" and title_n:
        return ("series-num-candidate", _norm_text(series), str(num))
    if title_n:
        author_n = _norm_text(p.get("author") or "")
        return ("title", title_n, author_n)
    return None


def _keep_score(row: dict[str, Any]) -> tuple[int, int, int]:
    ext = str(row.get("ext") or "").lower()
    has_audio = 1 if int(row.get("audio_size") or 0) > 0 else 0
    is_epub = 1 if ext == "epub" else 0
    size = int(row.get("size") or 0)
    return (has_audio, is_epub, size)


def _find_duplicates(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    candidates: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for row in rows:
        key = _dup_key(row)
        if key is None:
            continue
        candidates.setdefault(key, []).append(row)

    groups: list[tuple[tuple[str, str, str], list[dict[str, Any]]]] = []
    for key, group in candidates.items():
        if len(group) < 2:
            continue
        if key[0] == "series-num-candidate":
            # Only group rows whose titles refer to the same work.
            remaining = list(group)
            while remaining:
                base = remaining.pop(0)
                cluster = [base]
                keep_rest = []
                base_title = str((base.get("proposed") or {}).get("title") or "")
                for other in remaining:
                    other_title = str((other.get("proposed") or {}).get("title") or "")
                    if _title_match(base_title, other_title):
                        cluster.append(other)
                    else:
                        keep_rest.append(other)
                remaining = keep_rest
                if len(cluster) >= 2:
                    groups.append((("series", key[1], key[2]), cluster))
        else:
            groups.append((key, group))

    out = []
    for key, group in groups:
        ranked = sorted(group, key=_keep_score, reverse=True)
        keep = ranked[0]
        dup_rows = []
        for row in ranked:
            dup_rows.append({
                "id": row["id"],
                "file": row["file"],
                "folder": row.get("folder", ""),
                "ext": row.get("ext", ""),
                "size": row.get("size", 0),
                "audio_size": row.get("audio_size", 0),
                "series": (row.get("proposed") or {}).get("series", ""),
                "number": (row.get("proposed") or {}).get("number", ""),
                "title": (row.get("proposed") or {}).get("title", ""),
            })
        out.append({
            "key": {"kind": key[0], "series_or_title": key[1], "number_or_author": key[2]},
            "series": (keep.get("proposed") or {}).get("series", ""),
            "number": (keep.get("proposed") or {}).get("number", ""),
            "title": (keep.get("proposed") or {}).get("title", ""),
            "ids": [r["id"] for r in ranked],
            "rows": dup_rows,
            "suggest_keep": keep["id"],
            "suggest_keep_reason": "audio attached > EPUB > larger file",
        })
    out.sort(key=lambda d: (_norm_text(str(d.get("series") or d.get("title") or "")), str(d.get("number") or "")))
    return out


def _missing_volumes(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    present: dict[str, set[int]] = {}
    for row in rows:
        p = row.get("proposed") or {}
        series = canonical_series(p.get("series") or "")
        if series not in KNOWN_ORDERS:
            continue
        num = _norm_number(p.get("number", ""))
        if isinstance(num, int):
            present.setdefault(series, set()).add(num)
    out = []
    for series, order in KNOWN_ORDERS.items():
        have = present.get(series, set())
        if not have:
            continue
        expected = [n for n in order.keys() if isinstance(n, int)]
        missing_nums = [n for n in expected if n not in have]
        if missing_nums:
            out.append({
                "series": series,
                "have": sorted(have),
                "missing_numbers": missing_nums,
                "missing_titles": [{"number": n, "title": order[n]} for n in missing_nums],
            })
    out.sort(key=lambda r: r["series"])
    return out


def summary(report: dict[str, Any] | None) -> dict[str, Any]:
    """Counts for a collect() report."""
    report = report or {}
    rows = report.get("rows") or []
    duplicates = report.get("duplicates") or []
    missing = report.get("missing") or []
    with_series = sum(1 for r in rows if _text(((r.get("proposed") or {}).get("series"))))
    changed = sum(1 for r in rows if r.get("changed"))
    missing_vols = sum(len(m.get("missing_numbers") or []) for m in missing)
    return {
        "total": len(rows),
        "with_series": with_series,
        "without_series": len(rows) - with_series,
        "changed": changed,
        "duplicates": len(duplicates),
        "missing_series_volumes": missing_vols,
    }
