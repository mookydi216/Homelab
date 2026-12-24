"""Files finished torrents into the library, the way Jellyfin likes it:

  movies -> ~/Movies/<Title> (<Year>)/<Title> (<Year>).<ext>   (+ subtitles beside it: <Title> (<Year>).<lang>.srt)
  music  -> ~/Music/<Artist>/<Album>/<the files>
  books  -> ~/Books/<Author>/<Title>/<the files>   (e-books and audiobooks)
  series -> ~/Videos/TV Shows/<Show>/Season NN/<the files>   (2026-11-26: season packs; no TV library needed yet)

Each file is HARD-LINKED (same disk: no extra space, and qBittorrent keeps seeding the original); a copy is made only
when the two folders are on different disks. Nothing is ever moved or deleted. The parser is conservative: a movie needs
a title and a year, music an "Artist - Album" name or tags, a book an "Author - Title" name or its own metadata; anything
it is not sure about stays in Downloads and becomes an alert with "sort as movie / music / book" buttons. A clear
season/episode name (including `S01-S03` packs) is filed into `~/Videos/TV Shows` automatically; otherwise the alert
also offers "Move to series" (owner report 2026-11-26).
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import threading
import time
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable

import jsonfile

VIDEO = {".mkv", ".mp4", ".m4v", ".avi", ".mov", ".webm", ".wmv", ".ts", ".mpg", ".mpeg"}
AUDIO = {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".wma", ".alac", ".aiff"}
AUDIOBOOK = {".m4b"}                  # always a book
BOOK_AUDIO = {".m4a"}                 # music by default (same container as m4b) - a book only when it says so, see
                                      # looks_like_audiobook(): an .m4a audiobook must not be filed as an album
AUDIOBOOK_HINT = re.compile(r"audiobook|audio[\W_]*book|unabridged|narrat|\bread\b[\W_]*by|"
                            r"\bbooks?\s*\d+\b|\bbox[\W_]*set\b|\bcomplete[\W_]*series\b|"
                            r"\bcollected[\W_]*editions?\b|\blibrivox\b", re.I)
LONG_FILE = 45 * 60                   # seconds: one lone .m4a this long is a book, never a track
LONG_AVG = 15 * 60                    # seconds: average per file, for a multi-chapter .m4a audiobook
BOOK = {".epub", ".pdf", ".mobi", ".azw3", ".azw", ".fb2", ".djvu", ".cbz", ".cbr"}
SUBS = {".srt", ".ass", ".ssa", ".sub", ".idx", ".vtt"}
COVER = {".jpg", ".jpeg", ".png"}
SKIP_NAME = re.compile(r"(^|[\W_])(sample|trailer|rarbg|etrg)([\W_]|$)", re.I)
BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
KINDS = ("movie", "music", "book", "game")   # 2026-12-17: PC games (owner) -> ~/Games/PC
GAME_EXT = {".exe", ".msi", ".bin", ".cab", ".pak", ".pck", ".dll"}
GAME_NAME = re.compile(r"\b(fitgirl|dodi|elamigos|gog|repack|codex|plaza|skidrow|tenoke|rune|flt|razor1911|empress|setup)\b", re.I)
SORT_KINDS = KINDS + ("series",)   # "Move to series" is a manual choice too (2026-11-26)
# A show can be named "Lost in Space (2018) S01-S03 REPACK ..." or "Seasons 1-3". These patterns only fire
# when the season marker is explicit, so a film with a year in its name is never routed to TV Shows.
_SEASON_RANGE = re.compile(r"^(.*?)[\s._-]+[sS](\d{1,2})\s*[-–—]\s*[sS]?(\d{1,2})(?:[\s._-]|$)", re.I)
_SEASON_WORDS = re.compile(r"^(.*?)[\s._-]+(?:complete\s+)?seasons?\s*(\d{1,2})\s*[-–—]\s*(\d{1,2})(?:[\s._-]|$)", re.I)
_SEASON_SET = re.compile(r"^(.*?)[\s._-]+[sS](\d{1,2})(?:[\s._-][sS]?(\d{1,2}))(?:[\s._-][sS]?(\d{1,2}))?(?:[\s._-]|$)", re.I)
_SEASON_ONE = re.compile(r"^(.*?)[\s._-]+(?:complete\s+)?season\s*(\d{1,2})(?:[\s._-]|$)", re.I)
_EP_BARE = re.compile(r"^[sS](\d{1,2})[eE](\d{1,3})(?:[\s._-]|$)")
# Offline-library files (Kiwix ZIMs, maps, disk images): not movies/music/books - linked into ~/Vault/<folder> instead
# of raising "couldn't sort" (2026-11-15).
VAULT_EXT = {".zim": "kiwix", ".pbf": "maps", ".pmtiles": "maps", ".mbtiles": "maps", ".iso": "isos", ".img": "isos",
             ".gguf": "ai-models", ".bsp": "astronomy"}
LANGS = {"en": "en", "eng": "en", "english": "en", "pt": "pt", "por": "pt", "portuguese": "pt", "pt-br": "pt-BR", "ptbr": "pt-BR",
         "brazilian": "pt-BR", "pob": "pt-BR", "es": "es", "spa": "es", "spanish": "es", "fr": "fr", "fre": "fr", "french": "fr",
         "de": "de", "deu": "de", "ger": "de", "german": "de", "it": "it", "ita": "it", "italian": "it",
         "nl": "nl", "nld": "nl", "dutch": "nl", "da": "da", "dan": "da", "danish": "da",
         "sv": "sv", "swe": "sv", "swedish": "sv", "no": "no", "nor": "no", "norwegian": "no",
         "fi": "fi", "fin": "fi", "finnish": "fi", "pl": "pl", "pol": "pl", "polish": "pl",
         "ru": "ru", "rus": "ru", "russian": "ru", "ja": "ja", "jpn": "ja", "japanese": "ja",
         "ko": "ko", "kor": "ko", "korean": "ko", "zh": "zh", "chi": "zh", "chinese": "zh"}



# qBittorrent categories owned by an app that imports its downloads itself (set in each app's download client).
MANAGED_CATEGORIES = {"radarr": "Radarr", "sonarr": "Sonarr", "tv-sonarr": "Sonarr", "lidarr": "Lidarr"}


def managed_by(category: str) -> str:
    """The app that files this category's downloads itself ("" = the sorter files it)."""
    c = category.strip().lower()
    if c.startswith("lazylibrarian"):
        return "LazyLibrarian"
    return MANAGED_CATEGORIES.get(c, "")


class Unsure(Exception):
    """Not confident enough to file it by itself."""


def safe(name: str) -> str:
    name = BAD_CHARS.sub(" ", str(name)).strip(" .")
    return re.sub(r"\s+", " ", name)[:150] or "Unknown"


def _clean(s: str) -> str:
    s = re.sub(r"[\[(][^\])]*[\])]", " ", s)
    s = re.sub(r"[._]+", " ", s)
    return re.sub(r"\s+", " ", s).strip(" -")


# ---------------------------------------------------------------------------- guessing
def guess_movie(name: str) -> tuple[str, int]:
    """(title, year) or Unsure. guessit when installed, checked against a plain 'Title (Year)' / 'Title.Year.' reading."""
    stem = Path(name).stem if Path(name).suffix.lower() in VIDEO else name
    m = re.search(r"^(.*?)[\s._\[(]+((?:19|20)\d\d)(?:[\s._\])]|$)", stem)
    rx_title = _clean(m.group(1)) if m else ""
    rx_year = int(m.group(2)) if m else 0
    try:
        import guessit  # type: ignore

        g = guessit.guessit(stem)
        if g.get("type") == "episode":
            raise Unsure("a TV episode (no TV library yet)")
        title, year = str(g.get("title") or ""), int(g.get("year") or 0)
        # guessit drops "Part Two" and the like: when its title is only the start of the plain reading, take the longer one
        if rx_title and rx_title.lower().startswith(title.lower()) and len(rx_title.split()) <= 10:
            title = rx_title
    except ImportError:
        title, year = rx_title, rx_year
        if re.search(r"\bS\d{1,2}E\d{1,3}\b", stem, re.I):
            raise Unsure("a TV episode (no TV library yet)") from None
    if not title or not year or not (1900 <= year <= time.localtime().tm_year + 1):
        raise Unsure("no clear title and year in the name")
    return safe(title), year


def guess_episode(name: str) -> dict[str, Any] | None:
    """Read a show / season / episode from a file or torrent name.

    `{"show", "season", "episode"}` for one episode, `{"show", "seasons": [1,2,3]}` for a season pack.
    A bare `S01E01.mkv` inside a named torrent has no show of its own; `{"show": "", ...}` still gives
    the season so the pack can be split into Jellyfin's `Season NN` folders (2026-11-26).
    """
    stem = Path(name).stem if Path(name).suffix.lower() in VIDEO | SUBS else str(name)
    for rx in (_SEASON_RANGE, _SEASON_WORDS, _SEASON_SET):
        m = rx.search(stem)
        if not m:
            continue
        show = _clean(m.group(1))
        if not show:
            return None
        nums = [int(x) for x in m.groups()[1:] if x]
        lo, hi = nums[0], nums[-1]
        if not (1 <= lo <= 99 and lo <= hi <= 99 and hi - lo <= 30):
            continue
        return {"show": safe(show), "seasons": list(range(lo, hi + 1))}
    m = _SEASON_ONE.search(stem)
    if m and _clean(m.group(1)):
        return {"show": safe(_clean(m.group(1))), "seasons": [int(m.group(2))]}
    m = re.search(r"^(.*?)[\s._-]+[sS](\d{1,2})[\s._-]*[eE](\d{1,3})(?:[\s._-]|$)", stem)
    if m:
        show = _clean(m.group(1))
        if not show:
            return None
        return {"show": safe(show), "season": int(m.group(2)), "episode": int(m.group(3))}
    m = _EP_BARE.search(stem)
    if m:
        return {"show": "", "season": int(m.group(1)), "episode": int(m.group(2))}
    return None


def looks_like_series(name: str) -> bool:
    """A clear season/episode marker - the only thing that routes a download to TV Shows by itself."""
    return guess_episode(name) is not None


_PROBE_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}


def _format_info(path: Path) -> dict[str, Any]:
    """ffprobe's `format` for one file (duration, tags, ...) through ffprobe: {} when it is not there or cannot say.

    Review DL-06: cached by (path, size, mtime) so a re-sort pass does not probe the same file again, and a
    10 s cap (was 30 s) so one slow USB read cannot hold the whole sorter for minutes."""
    exe = shutil.which("ffprobe")
    if not exe:
        return {}
    try:
        st = path.stat()
        key = (str(path), st.st_size, int(st.st_mtime))
    except OSError:
        return {}
    hit = _PROBE_CACHE.get(key)
    if hit is not None:
        return hit
    try:
        r = subprocess.run([exe, "-v", "quiet", "-print_format", "json", "-show_format", str(path)], capture_output=True, text=True, timeout=10, check=False)
        out = json.loads(r.stdout or "{}").get("format") or {}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}
    if len(_PROBE_CACHE) > 4000:
        _PROBE_CACHE.clear()
    _PROBE_CACHE[key] = out
    return out


def _tags(path: Path) -> dict[str, str]:
    """Audio/video container tags through ffprobe (artist, album, title, ...), lower-case keys."""
    return {k.lower(): str(v) for k, v in (_format_info(path).get("tags") or {}).items()}


def _sidecar_meta(files: list[Path]) -> tuple[str, str]:
    """Internet Archive downloads ship a `<name>_meta.xml` with <creator>/<title>. Owner report 2026-11-21:
    "Voyager1: no artist and album in the tags or the name" — the tags and folder really were empty, but this
    sidecar has creator=NASA and title=Voyager 1. Read it as the last local source before giving up."""
    for f in files[:3]:
        try:
            for path in sorted((f.parent).glob("*_meta.xml"))[:2]:
                if path.stat().st_size > 2_000_000:
                    continue
                root = ET.parse(path).getroot()
                creator = (root.findtext("creator") or "").strip()
                title = (root.findtext("title") or "").strip()
                if creator and title:
                    return safe(creator), safe(title)
        except (OSError, ET.ParseError, ValueError):
            continue
    return "", ""


def guess_music(name: str, files: list[Path]) -> tuple[str, str]:
    """(artist, album) from tags, folder name, or the download's own metadata sidecar."""
    for f in files[:3]:
        t = _tags(f)
        artist, album = t.get("album_artist") or t.get("albumartist") or t.get("artist"), t.get("album")
        if artist and album:
            return safe(artist), safe(album)
    m = re.match(r"^\s*(.+?)\s+-\s+(.+?)\s*$", _clean(name))
    if m and m.group(1) and m.group(2):
        return safe(m.group(1)), safe(m.group(2))
    artist, album = _sidecar_meta(files)
    if artist and album:
        return artist, album
    raise Unsure("no artist and album in the tags or the name")


def _epub_meta(path: Path) -> tuple[str, str]:
    try:
        with zipfile.ZipFile(path) as z:
            opf = next((n for n in z.namelist() if n.endswith(".opf")), None)
            if not opf:
                return "", ""
            text = z.read(opf).decode("utf-8", "replace")
    except (OSError, zipfile.BadZipFile, KeyError):
        return "", ""
    title = re.search(r"<dc:title[^>]*>(.*?)</dc:title>", text, re.S)
    author = re.search(r"<dc:creator[^>]*>(.*?)</dc:creator>", text, re.S)
    import html
    return (html.unescape(author.group(1).strip()) if author else "", html.unescape(title.group(1).strip()) if title else "")


def guess_book(name: str, files: list[Path]) -> tuple[str, str]:
    """(author, title) from the e-book's own metadata (EPUB) or an audiobook's tags, else an 'Author - Title' name."""
    for f in files[:3]:
        if f.suffix.lower() == ".epub":
            a, t = _epub_meta(f)
            if a and t:
                return safe(a), safe(t)
        if f.suffix.lower() in AUDIOBOOK | AUDIO:
            tg = _tags(f)
            a, t = tg.get("artist") or tg.get("album_artist") or tg.get("composer"), tg.get("album") or tg.get("title")
            if a and t:
                return safe(a), safe(t)
    m = re.match(r"^\s*(.+?)\s+-\s+(.+?)\s*$", _clean(Path(name).stem if Path(name).suffix.lower() in BOOK | AUDIOBOOK | BOOK_AUDIO else name))
    if m:
        return safe(m.group(1)), safe(m.group(2))
    raise Unsure("no author and title in the book or the name")


def looks_like_audiobook(files: list[Path]) -> bool:
    """Is a download of .m4a/.m4b files an audiobook rather than an album (owner request, 2026-11-20: "add m4a audio
    compatibility for ebooks")? .m4a is the same container as .m4b, so it is music by default: it becomes a book when
    the torrent's name or the file's tags say "audiobook / unabridged / narrated / read by", or when it is that long -
    one file of 45+ minutes, or chapters averaging 15+ minutes (a track never is). ffprobe is asked at most twice."""
    audio = [f for f in files if f.suffix.lower() in AUDIOBOOK | BOOK_AUDIO]
    if not audio:
        return False
    if any(f.suffix.lower() in AUDIOBOOK for f in audio):
        return True
    if AUDIOBOOK_HINT.search(" ".join(f.name for f in files)):
        return True
    probe = [_format_info(f) for f in audio[:3]]
    if any(AUDIOBOOK_HINT.search(" ".join(str(v) for v in (p.get("tags") or {}).values())) for p in probe):
        return True
    durs = [float(p.get("duration") or 0) for p in probe if float(p.get("duration") or 0) > 0]
    if not durs:
        return False
    if len(audio) == 1:
        return durs[0] >= LONG_FILE
    return sum(durs) / len(durs) >= LONG_AVG


def kind_of_files(files: list[Path]) -> str:
    """What the content looks like: movie | music | book | '' (mixed / unknown)."""
    exts = [f.suffix.lower() for f in files]
    if any(e in AUDIOBOOK for e in exts) or (exts and all(e in BOOK | COVER | {".txt", ".nfo", ".opf"} for e in exts) and any(e in BOOK for e in exts)):
        return "book"
    vids = [f for f in files if f.suffix.lower() in VIDEO and not SKIP_NAME.search(f.name)]
    if len(vids) == 1:
        return "movie"
    if any(e in AUDIO for e in exts) and not vids:
        return "book" if looks_like_audiobook(files) else "music"   # an .m4a audiobook, not an album
    if any(e in {".exe", ".msi"} for e in exts) or any(GAME_NAME.search(f.name) for f in files):
        return "game"   # 2026-12-17: an installer / repack / game folder
    return ""


# ---------------------------------------------------------------------------- linking
def link(src: Path, dst: Path) -> str:
    """Hard link (or, across disks, copy) src to dst; never overwrites. Returns "linked" / "copied" / "exists"."""
    if dst.exists():
        try:
            return "exists" if os.path.samefile(src, dst) or dst.stat().st_size == src.stat().st_size else "exists-different"
        except OSError:
            return "exists-different"
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dst)
        return "linked"
    except OSError:
        tmp = dst.with_name(f".{dst.name[:200]}.part")        # half a copy under the real name would count as "exists" later
        try:
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)
        finally:
            tmp.unlink(missing_ok=True)
        return "copied"


def _sub_lang(name: str) -> str:
    parts = re.split(r"[.\s_\-\[\]()]+", Path(name).stem.lower())
    return next((LANGS[p] for p in reversed(parts) if p in LANGS), "")


def plan(kind: str, name: str, files: list[Path], base: Path, lib: dict[str, Path], over: dict[str, Any] | None = None) -> list[tuple[Path, Path]]:
    """(source, destination) pairs for one finished download. `over` = names the owner typed (title, year, artist, ...)."""
    over = {k: v for k, v in (over or {}).items() if v not in (None, "")}
    out: list[tuple[Path, Path]] = []
    if kind == "series":
        # 2026-11-26: season packs get their own folder tree, without renaming the files (the original stays
        # where qBittorrent put it, so seeding goes on). Jellyfin can read a series folder before a TV library exists.
        info = guess_episode(name)
        if not info and files:
            info = guess_episode(files[0].name)
        if not info and not over.get("title"):
            raise Unsure("no clear show name in the name")
        info = info or {}
        show = safe(over.get("title") or info.get("show") or _clean(name))
        seasons = [int(x) for x in (over.get("seasons") or []) if str(x).isdigit()]
        if not seasons:
            seasons = info.get("seasons") or ([info["season"]] if info.get("season") else [])
        if not seasons:
            seasons = [1]
        root = lib.get("series") or Path.home() / "Videos" / "TV Shows"
        show_root = root / show
        for f in files:
            if SKIP_NAME.search(f.name) or f.suffix.lower() in {".nfo", ".url", ".txt", ".exe", ".lnk"}:
                continue
            ep = guess_episode(f.name)
            season = ((ep.get("seasons") or [ep.get("season")])[0] if ep else None) or seasons[0]
            rel = f.relative_to(base) if base in f.parents else Path(f.name)
            parts = rel.parts[1:] if len(rel.parts) > 1 else rel.parts  # drop the torrent's own top folder
            # Release packs often wrap each season in "Lost in Space (2018) S01/" or "Season 01/".
            # Drop that wrapper so Jellyfin sees Show/Season NN/episode.mkv (2026-11-26).
            if len(parts) > 1 and (re.match(r"(?i)^season\s*\d{1,2}$", parts[0]) or
                                   re.search(r"(?i)(?:^|[\s._-])s\d{1,2}(?:$|[\s._-])", parts[0])):
                parts = parts[1:]
            extras = next((p for p in parts if re.match(r"(?i)^(featurettes|extras)$", p)), "")
            if extras:
                folder = show_root / extras
                parts = tuple(p for p in parts if p != extras)
            else:
                folder = show_root / f"Season {int(season):02d}"
            out.append((f, folder.joinpath(*parts)))
        if not out:
            raise Unsure("no media files in it")
        return out
    if kind == "movie":
        vids = [f for f in files if f.suffix.lower() in VIDEO and not SKIP_NAME.search(f.name)]
        if not vids:
            raise Unsure("no video file in it")
        main = max(vids, key=lambda f: f.stat().st_size)
        try:
            title, year = guess_movie(name)
        except Unsure:
            if not over.get("title"):
                try:
                    title, year = guess_movie(main.name)
                except Unsure:
                    if not over.get("force"):
                        raise
                    import guessit  # type: ignore
                    title, year = safe(str(guessit.guessit(_clean(name)).get("title") or _clean(name))), 0
            else:
                title, year = "", 0
        title, year = safe(over.get("title") or title), int(over.get("year") or year or 0)
        label = f"{title} ({year})" if year else title
        folder = lib["movie"] / label
        out.append((main, folder / f"{label}{main.suffix.lower()}"))
        for s in (f for f in files if f.suffix.lower() in SUBS):
            lang = _sub_lang(s.name)
            dst = folder / (f"{label}.{lang}{s.suffix.lower()}" if lang else f"{label}{s.suffix.lower()}")
            n = 2
            while any(d == dst for _, d in out):
                dst = folder / f"{label}.{lang or 'sub'}{n}{s.suffix.lower()}"
                n += 1
            out.append((s, dst))
        return out
    if kind == "music":
        try:
            artist, album = guess_music(name, [f for f in files if f.suffix.lower() in AUDIO])
        except Unsure:
            if not (over.get("artist") or over.get("album") or over.get("force")):
                raise
            artist, album = "Unknown Artist", safe(_clean(name))
        dest = lib["music"] / safe(over.get("artist") or artist) / safe(over.get("album") or album)
    elif kind == "book":
        try:
            author, title = guess_book(name, [f for f in files if f.suffix.lower() in BOOK | AUDIOBOOK | AUDIO])
        except Unsure:
            if not (over.get("author") or over.get("title") or over.get("force")):
                raise
            author, title = "Unknown Author", safe(_clean(Path(name).stem))
        dest = lib["book"] / safe(over.get("author") or author) / safe(over.get("title") or title)
    elif kind == "game":
        # every file, .exe included, in the game's own folder (installers and repacks need them all)
        raw = re.sub(r"\s+v?\d+(?:\.\d+){1,}.*$", "", re.sub(r"\s*[\[(].*$", "", name)).strip()   # no "[FitGirl]", no "v1.24.12"
        title = _clean(raw) or _clean(name)
        dest = lib["game"] / safe(over.get("title") or title)
        for f in files:
            rel = f.relative_to(base) if base in f.parents else Path(f.name)
            parts = rel.parts[1:] if len(rel.parts) > 1 else rel.parts
            out.append((f, dest.joinpath(*parts)))
        return out
    else:
        raise Unsure("unknown kind")
    for f in files:
        if SKIP_NAME.search(f.name) or f.suffix.lower() in {".nfo", ".url", ".txt", ".exe", ".lnk"}:
            continue
        rel = f.relative_to(base) if base in f.parents else Path(f.name)
        parts = rel.parts[1:] if len(rel.parts) > 1 else rel.parts  # drop the torrent's own top folder
        out.append((f, dest.joinpath(*parts)))
    return out


# ---------------------------------------------------------------------------- the sorter
class Sorter:
    """Remembers what it filed (downloads-sorted.json) so each finished torrent is looked at once."""

    def __init__(self, state: str | os.PathLike[str], lib: Callable[[], dict[str, Path]], path_map: dict[str, str]) -> None:
        self.path = Path(state)
        self.lib = lib
        self.map = {k.rstrip("/"): os.path.expanduser(v) for k, v in path_map.items()}
        self.data: dict[str, Any] = jsonfile.load(self.path, {}) or {}
        self.data.setdefault("enabled", True)
        self.data.setdefault("items", {})
        if not isinstance(self.data["items"], dict):   # a truncated/hand-edited file must not crash the loop
            self.data["items"] = {}
        self._lock = threading.RLock()

    def _save(self) -> None:
        """Write a consistent snapshot. Disk I/O happens outside the lock; callers never hold it over ffprobe."""
        with self._lock:
            snapshot = copy.deepcopy(self.data)
        jsonfile.save(self.path, snapshot, indent=1, private=False)

    def _record(self, rec: dict[str, Any]) -> dict[str, Any]:
        """Publish one record under the lock, then save a snapshot outside it."""
        with self._lock:
            self.data.setdefault("items", {})[str(rec["hash"])] = rec
        self._save()
        return rec

    @property
    def enabled(self) -> bool:
        with self._lock:
            return bool(self.data.get("enabled", True))

    def set_enabled(self, on: bool) -> None:
        with self._lock:
            self.data["enabled"] = bool(on)
        self._save()

    def host_path(self, p: str) -> Path:
        """A path as qBittorrent (in Docker) sees it -> the same file on this server."""
        p = p.rstrip("/")
        for c, h in sorted(self.map.items(), key=lambda x: -len(x[0])):
            if p == c or p.startswith(c + "/"):
                return Path(h + p[len(c):])
        return Path(p)

    def _files(self, t: dict[str, Any], names: list[str]) -> tuple[Path, list[Path]]:
        base = self.host_path(t.get("save_path") or "")
        files = [base / n for n in names]
        return base, [f for f in files if f.is_file()]

    def handle(self, t: dict[str, Any], names: list[str], kind: str = "", over: dict[str, Any] | None = None) -> dict[str, Any]:
        """File one finished torrent (`t` = qBittorrent's info row, `names` = its file list). Returns the record."""
        h = t["hash"]
        rec: dict[str, Any] = {"hash": h, "name": t.get("name", ""), "t": int(time.time()), "category": t.get("category", "")}
        base, files = self._files(t, names)
        app = managed_by(str(t.get("category", "")))
        if app:
            # Radarr / Sonarr / Lidarr / LazyLibrarian import their own downloads (renamed) into the library -
            # filing them here too made a second copy (seen 2026-11-15: two Spider-Man folders in ~/Movies)
            rec.update(state="in_library", why=f"{app} imports it into the library itself")
            return self._record(rec)
        if not files:
            rec.update(state="unsure", why="its files are not where qBittorrent says (check [downloads] path_map)")
        else:
            cat = {"movies": "movie", "movie": "movie", "tv": "movie", "anime": "movie", "music": "music",
                   "books": "book", "book": "book", "audiobooks": "book",
                   "pc-games": "game", "games": "game", "game": "game"}.get(
                str(t.get("category", "")).lower(), "")
            # 2026-11-26: an explicit season marker (S01-S03, Season 2, S01E05) files itself into TV Shows.
            # A category alone never triggers this: "anime" also holds films. A manual `kind` always wins.
            ep = looks_like_series(t.get("name", "")) or (looks_like_series(files[0].name) if files else False)
            if not kind and cat in ("", "tv", "anime") and ep:
                kind = "series"
                rec["series"] = guess_episode(t.get("name", "")) or guess_episode(files[0].name)
            kind = kind or cat or kind_of_files(files)
            rec["kind"] = kind
            lib = self.lib()
            vault = {VAULT_EXT.get(f.suffix.lower()) for f in files}
            if not kind and len(vault) == 1 and None not in vault:
                dest_dir = Path.home() / "Vault" / vault.pop()
                done = []
                for f in files:
                    d = dest_dir / f.name
                    try:
                        dest_dir.mkdir(parents=True, exist_ok=True)
                        if not d.exists():
                            os.link(f, d)   # same disk: a hard link, no extra space; seeding continues
                        done.append({"from": str(f), "to": str(d), "how": "hardlink"})
                    except OSError as e:
                        done.append({"from": str(f), "to": str(d), "how": f"failed: {e}"})
                bad = [d["how"] for d in done if d["how"].startswith("failed")]
                rec.update(kind="vault", files=done, dest=str(dest_dir))
                if bad:
                    rec.update(state="error", why=f"{len(bad)} of {len(done)} files did not go to the Vault ({bad[0][8:]})"[:200])
                else:
                    rec.update(state="sorted", why="offline Vault file")
            elif not kind:
                rec.update(state="unsure", why="couldn't tell whether it is a movie, music, a book or a game")
            elif not lib.get(kind):
                rec.update(state="unsure", why=f"there is no {kind} library folder")
            elif any(r.resolve() in files[0].resolve().parents for r in lib.values() if r):
                # qBittorrent saved it straight into a library folder: links would show it twice there
                rec.update(state="in_library", why="it was downloaded straight into the library (category save path)")
            else:
                try:
                    pairs = plan(kind, t.get("name", ""), files, base, lib, over)
                    done = [{"from": str(s), "to": str(d), "how": link(s, d)} for s, d in pairs]
                    rec.update(state="sorted", files=done, dest=str(Path(done[0]["to"]).parent) if done else "")
                except Unsure as e:
                    rec.update(state="unsure", why=str(e))
                except OSError as e:
                    rec.update(state="error", why=str(e)[:200])
        if rec.get("state") in ("unsure", "error"):
            # DL-05: a failed sort is retryable after a bounded exponential backoff, or at once via forget().
            with self._lock:
                old = self.data.get("items", {}).get(h) or {}
            try:
                n = min(5, int(old.get("attempts") or 0) + 1)
            except (TypeError, ValueError):
                n = 1
            rec["attempts"] = n
            rec["next_try"] = time.time() + min(3600.0, 60.0 * (2 ** (n - 1)))
        else:
            rec["attempts"] = 0
            rec.pop("next_try", None)
        return self._record(rec)

    def seen(self, h: str) -> bool:
        """Sorted/ignored downloads are done; unsure/error ones are eligible again after their backoff."""
        with self._lock:
            rec = self.data.get("items", {}).get(h) or {}
            if not rec or rec.get("ignored"):
                return bool(rec)
            if rec.get("state") in ("sorted", "in_library"):
                return True
            try:
                return time.time() < float(rec.get("next_try") or 0)
            except (TypeError, ValueError):
                return False   # an old record without backoff metadata is retried on the next pass

    def forget(self, h: str) -> None:
        with self._lock:
            self.data.setdefault("items", {}).pop(h, None)
        self._save()

    def items(self, want: Callable[[dict[str, Any]], bool] | None = None) -> list[dict[str, Any]]:
        """Copies of the records (all, or those `want` accepts), newest first."""
        with self._lock:
            rows = [r for r in self.data.get("items", {}).values() if want is None or want(r)]
            return copy.deepcopy(sorted(rows, key=lambda r: -r.get("t", 0)))

    def since(self, t: float) -> list[dict[str, Any]]:
        return self.items(lambda r: r.get("state") == "sorted" and r.get("t", 0) >= t)

    def alerts(self) -> list[dict[str, Any]]:
        out = []
        for r in self.items(lambda r: r.get("state") in ("unsure", "error") and not r.get("ignored")):
            tv = bool(r.get("series")) or "TV episode" in str(r.get("why", "")) or looks_like_series(r.get("name", ""))
            kinds = (("series",) + KINDS) if tv else KINDS
            out.append({"id": f"sort:{r['hash'][:12]}", "x": f"Couldn't sort “{r['name']}”: {r.get('why', '')}",
                        "actions": [{"label": "Move to series" if k == "series" else f"Sort as {k}",
                                     "method": "POST", "path": f"/v1/downloads/{r['hash']}/sort", "body": {"kind": k}}
                                    for k in kinds] + [{"label": "Leave it", "method": "POST", "path": f"/v1/downloads/{r['hash']}/ignore", "body": {}}]})
        return out

    def ignore(self, h: str) -> bool:
        with self._lock:
            r = self.data.setdefault("items", {}).get(h)
            if not r:
                return False
            r["ignored"] = True
        self._save()
        return True

    def run_once(self, qbit: Any, on_sorted: Callable[[list[dict[str, Any]]], None] | None = None) -> list[dict[str, Any]]:  # noqa: ANN401
        """Look at every finished torrent not seen yet."""
        new = []
        for t in qbit.torrents():
            if not t.get("done") or self.seen(t["hash"]):
                continue
            names = [f["name"] for f in qbit.files(t["hash"])]
            new.append(self.handle(t, names))
        if on_sorted and any(r["state"] == "sorted" for r in new):
            on_sorted(new)
        return new
