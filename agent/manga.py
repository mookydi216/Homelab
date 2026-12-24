"""Manga auto-follower and downloader (owner request, 2026-11-20).

The owner picks a series from the phone's Manga page. The agent searches MangaDex's public API, saves the
chosen series in `manga.json`, downloads chapters as CBZ files into the Books library (so they open in the
phone's reader and the books app), and periodically checks for new chapters. New chapters are listed on the
phone's Manga page only: the owner asked for no "New chapter" notifications, so alerts() returns nothing.

No account, no bundled source list: the API address is configurable under [manga] and defaults to MangaDex.
Nothing here ever writes to a phone; the agent only stores CBZs in its own library folder.

  GET /v1/manga/search?q=...       -> [{id, title, alt, cover, year, status, chapters, synopsis}]
  GET /v1/manga/{id}/chapters     -> [{id, chapter, title, lang, date, pages, have, iid}]
  POST /v1/manga/follow           -> follow + download every chapter in the background (limit 0 = all)
  POST /v1/manga/unfollow         -> stop following (keeps downloaded chapters)
  POST /v1/manga/{id}/download    -> download one chapter on demand
  POST /v1/manga/{id}/check       -> check this series now
  GET/POST /v1/manga/settings
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import http.client
import io
import json
import os
import re
import secrets
import shutil
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import lru_cache
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as _xml_escape

import jsonfile
import manga_sources
from server_config import CONFIG_PATH

STATE = CONFIG_PATH.parent / "manga.json"
# Reading places are kept per account in books-state/<account>/state.json (see routes_library). The language
# migration copies pos / prefs.read / marks from the old chapter id to the new English one.
BOOKS_STATE = CONFIG_PATH.parent / "books-state"
DEFAULT_API = "https://api.mangadex.org"
UA = "Homelab-Manga/1.1"
RECENT_FOR = 7 * 24 * 3600      # the phone's "New this week" page shows anything downloaded in the past week
REQUEST_GAP = 0.25              # MangaDex allows ~5 requests/second; be polite
# A shared token bucket keeps that polite rate even when several pages download at once. Spacing the START
# of each request (instead of sleeping independently in each worker) lets downloads overlap in flight, which
# is what actually makes a long chapter import fast without tripping MangaDex's rate limit.
# 2026-12-22 (owner: more downloads at once, by internet speed): one bucket PER SITE. A single shared one held every
# site together to 4 pages a second, so more workers changed nothing. MangaDex keeps its own fixed limit; another site
# starts at SITE_GAP and is slowed down when it answers "too many requests", then slowly sped up again.
SITE_GAP = 0.12
SITE_GAP_MAX = 2.0
_rate_lock = threading.Lock()
_rate_next: dict[str, float] = {}
_rate_gap: dict[str, float] = {}


def _rate_key(url: str = "") -> str:
    host = (urllib.parse.urlsplit(url).hostname or "").lower() if url else ""
    return "mangadex" if not host or "mangadex" in host else ".".join(host.split(".")[-2:])


def _throttle(url: str = "") -> None:
    key = _rate_key(url)
    with _rate_lock:
        gap = REQUEST_GAP if key == "mangadex" else _rate_gap.get(key, SITE_GAP)
        now = time.monotonic()
        at = max(now, _rate_next.get(key, 0.0))
        _rate_next[key] = at + gap
    if at > now:
        time.sleep(at - now)      # outside the lock: a wait for one site never holds up another


def _site_answered(url: str, busy: bool) -> None:
    key = _rate_key(url)
    if key == "mangadex":
        return
    with _rate_lock:
        gap = _rate_gap.get(key, SITE_GAP)
        _rate_gap[key] = min(SITE_GAP_MAX, gap * 2) if busy else max(SITE_GAP, gap * 0.98)


# 2026-12-22 (owner): downloads, page fetches and new-chapter checks scale to the machine instead of fixed 2/6.
# The base comes from the CPU count; a one-time write-speed probe of the manga drive nudges it (a slow spinning
# disk gets fewer parallel series so it is not thrashed, a fast SSD more). config.toml [manga] can pin any of them:
# download_concurrency / page_workers / check_concurrency (0 or absent = auto). MangaDex's ~5 req/s limit still
# holds through _throttle, and searches already fan out across every catalog, so this only widens downloads/checks.
_CPU = os.cpu_count() or 2
_TUNE_LOCK = threading.Lock()


def _cfg_num(key: str) -> int:
    try:
        import server_app
        return max(0, int((server_app.CFG.get("manga") or {}).get(key) or 0))
    except Exception:  # noqa: BLE001 - config not loaded yet, or a bad value: fall back to auto
        return 0


_TUNE: dict[str, Any] = {"series": max(2, min(6, _CPU // 2)), "pages": max(6, min(12, _CPU * 2)),
                         "checks": max(3, min(12, _CPU)), "cpu": _CPU, "disk_mbs": 0.0, "probed": False}


def _tuned(key: str, setting: str) -> int:
    pinned = _cfg_num(setting)
    with _TUNE_LOCK:
        return min(16, pinned) if pinned else int(_TUNE[key])


def _dl_series() -> int:
    return _tuned("series", "download_concurrency")


def _page_workers() -> int:
    return _tuned("pages", "page_workers")


def _check_workers() -> int:
    return _tuned("checks", "check_concurrency")


def _probe_tune() -> None:
    """Run once, off the request path: measure the manga drive's write speed and move parallelism inside its clamps.
    Anything pinned in config is left exactly as set. Any failure leaves the CPU-based defaults in place."""
    with _TUNE_LOCK:
        if _TUNE["probed"]:
            return
        _TUNE["probed"] = True
    mbs = 0.0
    try:
        d = directory()
        d.mkdir(parents=True, exist_ok=True)
        blob = os.urandom(16 * 1024 * 1024)
        p = d / f".speedtest-{os.getpid()}.tmp"
        try:
            t0 = time.monotonic()
            with open(p, "wb") as fh:
                fh.write(blob)
                fh.flush()
                os.fsync(fh.fileno())
            mbs = 16.0 / max(1e-3, time.monotonic() - t0)
        finally:
            p.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001 - a probe failure must never stop downloads
        return
    with _TUNE_LOCK:
        _TUNE["disk_mbs"] = round(mbs, 1)
        _TUNE["series"] = min(_TUNE["series"], 2 if mbs < 40 else 4 if mbs < 150 else 6)
        _TUNE["pages"] = min(_TUNE["pages"], 8 if mbs < 40 else 12)
    _dl_sem.set_limit(_dl_series())


def _tune_soon() -> None:
    """Kick the one-time probe on its own thread the first time a download runs; cheap and idempotent."""
    if not _TUNE["probed"]:
        threading.Thread(target=_probe_tune, name="manga-tune", daemon=True).start()


class _Gate:
    """A semaphore whose capacity can change while it is in use, so the write-speed probe can widen or narrow how
    many series download at once without a restart. Used only as a context manager (`with _dl_sem:`)."""

    def __init__(self, n: int) -> None:
        self._cv = threading.Condition()
        self.limit = max(1, int(n))
        self.active = 0

    def set_limit(self, n: int) -> None:
        with self._cv:
            self.limit = max(1, min(16, int(n)))
            self._cv.notify_all()

    def acquire(self) -> None:
        with self._cv:
            while self.active >= self.limit:
                self._cv.wait()
            self.active += 1

    def release(self) -> None:
        with self._cv:
            self.active -= 1
            self._cv.notify()

    def __enter__(self) -> "_Gate":
        self.acquire()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.release()

_lock = threading.RLock()


def _catchup_default() -> dict[str, Any]:
    """Fresh, complete progress record. Old or half-written state is normalized before every use."""
    return {"enabled": True, "done": False, "running": False, "current": "", "completed": [], "pending": [],
            "next": [], "last_error": "", "low_disk": "", "updated": 0.0, "failures": {}, "next_at": 0.0,
            "fetched": 0}


_st: dict[str, Any] = {}
try:
    _st = json.loads(STATE.read_text(encoding="utf-8"))
except (OSError, ValueError):
    pass
_st.setdefault("following", {})   # manga id -> {title, cover, added, chapters: [id], files: {id: {name, iid}}}
_st.setdefault("likes", {})       # "<source>:<id>" -> {title, cover, source, url, status, note, added}
                                  # Saved series ONLY - this list never creates a download or a follow.
_st.setdefault("recent", {})      # "<manga>:<chapter>" -> {title, chapter, name, at}
_st.setdefault("last_check", 0)
_st.setdefault("last_error", "")
_st.setdefault("catchup", _catchup_default())   # periodic all-chapters catch-up; corrupt fields are normalized below


class MangaError(Exception):
    """A friendly error surfaced to the phone."""


class MangaNotFound(MangaError):
    """The source says this item no longer exists (a deleted chapter or series).

    A missing chapter is not a source outage: skip it and keep checking the rest of the series.
    """


class _Unfollowed(MangaError):
    """The series was removed or merged while its chapters were being fetched: stop, and never follow it again."""


def _initial_chapters(value: Any) -> int:
    """How many chapters to grab when following. 0 (the default) means every chapter; a positive
    number is a cap. Accepts the word "all" from older configs without blowing up.
    """
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


# --------------------------------------------------------------------------- settings
def settings() -> dict[str, Any]:
    import server_app
    cfg = dict(server_app.CFG.get("manga") or {})
    return {
        "enabled": cfg.get("enabled", True) is not False,
        "api": str(cfg.get("api") or DEFAULT_API).rstrip("/"),
        # Owner 2026-11-29: manga downloads are English-only. Old configs may still say "ru"; ignore them so a
        # stale setting cannot pull another language, without deleting anything already on disk.
        "language": "en",
        "check_minutes": max(15, _safe_int(cfg.get("check_minutes"), 30) or 30),   # 2026-12-02 (C1): new chapters as soon as possible
        # Owner request 2026-11-21: download ALL chapters, not just the first 30. 0 = no cap.
        "initial_chapters": _initial_chapters(cfg.get("initial_chapters", 0)),
        "data_saver": bool(cfg.get("data_saver", True)),
        # 2026-12-06 (owner): skip the "Mature content warning" pages and show 18+ series in search. Off = hide them.
        "mature": _mature(cfg),
        "directory": str(cfg.get("directory") or ""),
        "last_check": _st.get("last_check", 0),
        "last_error": _st.get("last_error", ""),
    }


def _mature(cfg: dict[str, Any]) -> bool:
    on = cfg.get("mature", True) is not False
    manga_sources.MATURE = on
    return on


def _ratings() -> list[str]:
    return ["safe", "suggestive", "erotica"] if settings()["mature"] else ["safe", "suggestive"]


def pace(now: float | None = None) -> dict[str, Any]:
    """2026-12-02 (C1): "~40 chapters/week - 3 new in Slime": chapters saved in the last 7 days, and the busiest series."""
    now = time.time() if now is None else now
    counts: dict[str, int] = {}
    for sr in downloaded().get("series") or []:
        n = sum(1 for c in sr.get("items") or [] if now - float(c.get("mtime") or 0) <= 7 * 86400)
        if n:
            counts[str(sr.get("title") or "")] = n
    top = sorted(counts.items(), key=lambda kv: -kv[1])[:3]
    total = sum(counts.values())
    text = f"~{total} chapters this week" + ("".join(f" · {n} new in {t}" for t, n in top[:2]) if top else "")
    return {"week": total, "top": [{"title": t, "new": n} for t, n in top], "text": text}


def _save() -> None:
    jsonfile.write(STATE, json.dumps(_st), private=True)


def directory() -> Path:
    """Where CBZs go: [manga].directory, else the first Books root + /Manga.

    Create it on first use so the dedicated Manga library is available straight away, even on an
    install whose config.toml predates the separate Manga tab.
    """
    s = settings()
    if s["directory"]:
        path = Path(os.path.expanduser(s["directory"]))
    else:
        import server_app
        roots = list((server_app.CFG.get("library") or {}).get("books") or [])
        path = Path(os.path.expanduser(str(roots[0]))) / "Manga" if roots else CONFIG_PATH.parent / "Manga"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return path


def _safe_int(value: Any, default: int = 0) -> int:
    """MangaDex occasionally sends null/strings for counts; one bad value must not 500 a chapter list."""
    try:
        if value is None or isinstance(value, bool):
            return default
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _get(path: str, params: dict[str, Any] | None = None, timeout: float = 20.0) -> dict[str, Any]:
    """One API call. 404 means 'gone', 429/5xx get a short backoff, everything else is an outage."""
    q = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
    url = settings()["api"] + path + ("?" + urllib.parse.urlencode(q, doseq=True) if q else "")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    for attempt in range(3):
        _throttle()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - configurable https API
                return json.loads(r.read(4 * 1024 * 1024))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise MangaNotFound(f"the manga source answered 404 ({path})") from None
            if e.code in (408, 429, 500, 502, 503, 504) and attempt < 2:
                try:
                    wait = min(8.0, max(0.5, float(e.headers.get("Retry-After") or 0)))
                except (TypeError, ValueError):
                    wait = 0.5 * (2 ** attempt)
                time.sleep(wait)
                continue
            raise MangaError(f"the manga source answered {e.code} ({path})") from None
        except (OSError, ValueError, http.client.HTTPException) as e:
            if attempt < 2:
                time.sleep(0.5 * (2 ** attempt))
                continue
            raise MangaError("the manga source isn't answering (check the internet connection)") from e
    raise MangaError("the manga source isn't answering (check the internet connection)")


def _title(m: dict[str, Any]) -> str:
    a = m.get("attributes") or {}
    for key in ("en", "en-ro", "ja-ro", "ja"):
        t = (a.get("title") or {}).get(key)
        if t:
            return str(t)
    for alt in a.get("altTitles") or []:
        for v in alt.values():
            if v:
                return str(v)
    return "Untitled"


def english_title(m: dict[str, Any]) -> str:
    """The English name when MangaDex has one (often only among the alternative titles), else ""."""
    a = m.get("attributes") or {}
    if (a.get("title") or {}).get("en"):
        return str(a["title"]["en"])
    for alt in a.get("altTitles") or []:
        if alt.get("en"):
            return str(alt["en"])
    return ""


def shown_names(m: dict[str, Any]) -> tuple[str, str]:
    """(name on top, English name under it), like MangaDex (owner 2026-12-22). Only for showing; `title` stays what
    follows, folders and matching use. MangaDex files the main name under "en" whether it is English or romaji: it is
    English when an "en" alternative repeats it, and then the romaji name goes on top."""
    a = m.get("attributes") or {}
    t = a.get("title") or {}
    ro = str(a.get("originalLanguage") or "ja") + "-ro"

    def same(x: str, y: str) -> bool:
        return [c for c in x.casefold() if c.isalnum()] == [c for c in y.casefold() if c.isalnum()]

    def alt(lang: str) -> list[str]:
        return [str(x[lang]) for x in a.get("altTitles") or [] if x.get(lang)]
    main = str(t.get(ro) or t.get("en") or next((v for v in t.values() if v), ""))
    english = alt("en")
    romaji = next((x for x in alt(ro) if not same(x, main)), "")
    if not t.get(ro) and romaji and any(same(x, main) for x in english):
        return romaji, main
    return main, next((x for x in english if not same(x, main)), "")


def fill_english_titles() -> int:
    """Look up the English name of every followed series once (2026-11-23: tiles showed romaji names)."""
    n = 0
    for mid, e in list(_st["following"].items()):
        if manga_sources.is_external(mid) or (e.get("title_en") is not None and "title_en" in e):
            continue
        try:
            en = english_title(_get("/manga/" + mid).get("data") or {})
        except (MangaError, OSError, ValueError):
            continue
        with _lock:
            e["title_en"] = en if en and en != e.get("title") else ""
            n += 1
    with _lock:
        _save()
    return n


def _cover(m: dict[str, Any]) -> str:
    mid = str(m.get("id") or "")
    for rel in m.get("relationships") or []:
        if rel.get("type") == "cover_art":
            fn = (rel.get("attributes") or {}).get("fileName")
            if fn:
                # 512px: sharp enough for a shelf card, still small enough to cache on the phone.
                return f"https://uploads.mangadex.org/covers/{mid}/{fn}.512.jpg"
    return ""


def _row(m: dict[str, Any]) -> dict[str, Any]:
    """One card shared by search and recommendations."""
    a = m.get("attributes") or {}
    top, under = shown_names(m)
    return {
        "id": str(m.get("id") or ""), "title": _title(m), "title_top": top, "title_sub": under, "cover": _cover(m),
        "year": a.get("year") or "", "status": a.get("status") or "",
        "chapters": a.get("lastChapter") or "",
        "synopsis": str((a.get("description") or {}).get("en") or "")[:300],
        # 2026-12-17: every other name, so search shows a series once even when a site uses its Japanese name
        "names": list(dict.fromkeys([str(v) for v in (a.get("title") or {}).values()] +
                                    [str(v) for alt in a.get("altTitles") or [] for v in alt.values()]))[:20],
    }


def _mdx_search(q: str, limit: int) -> list[dict[str, Any]]:
    data = _get("/manga", {
        "title": q, "limit": min(30, max(1, limit)),
        "includes[]": ["cover_art"],
        "order[relevance]": "desc",
        "contentRating[]": _ratings(),
    }, timeout=10.0)
    return [r for r in (_row(m) for m in data.get("data") or []) if not manga_sources.junk_title(r.get("title") or "")]


def search(query: str, limit: int = 20, mangadex: bool = True, extra: bool = True) -> list[dict[str, Any]]:
    """MangaDex and the extra catalogs at the same time (2026-12-06: they ran one after another and took 6-30 s).

    Owner 2026-11-29: MangaDex has no downloadable chapters for some licensed series (e.g. No Game No Life), so an
    extra catalog's row comes first when its title is the search itself; otherwise MangaDex (rich details, covers)
    leads and the other catalogs follow. A source outage only removes its own rows.
    The phone asks with mangadex=0 when it searched MangaDex itself (2026-12-06: search goes through the phone)."""
    q = re.sub(r"\s+", " ", str(query or "")).strip()[:100]
    if len(q) < 2:
        return []
    settings()   # applies the mature switch to the extra catalogs
    lim = max(1, limit)
    f_mdx = manga_sources._POOL.submit(_mdx_search, q, lim) if mangadex else None
    f_ext = manga_sources._POOL.submit(manga_sources.search, q, lim) if extra else None
    rows: list[dict[str, Any]] = []
    ext: list[dict[str, Any]] = []
    if f_ext is not None:
        try:
            ext = f_ext.result(timeout=manga_sources.SEARCH_TIMEOUT + 6)
        except Exception:  # noqa: BLE001 - timeouts and site errors only drop the extra rows
            ext = []
    if f_mdx is not None:
        try:
            rows = f_mdx.result(timeout=15)
        except Exception:  # noqa: BLE001
            if not ext:
                raise MangaError("the manga sources aren't answering (check the internet connection)") from None
    exact = [r for r in ext if manga_sources.relevance(q, str(r.get("title") or "")) >= 2]
    rest = [r for r in ext if r not in exact]
    seen: set[str] = set()
    out = []
    for r in exact + rows + rest:          # the same series from two places shows once (the first one wins)
        keys = {k for k in (manga_sources.norm_title(n) for n in [r.get("title") or ""] + list(r.get("names") or [])) if k}
        if keys & seen:
            continue
        seen |= keys
        out.append(r)
    return manga_sources.drop_same_covers(out[:lim + 6])[:lim]


def _image(url: str) -> bytes | None:
    """Fetch a cover from MangaDex's own upload host, never an arbitrary address."""
    u = urllib.parse.urlsplit(str(url or ""))
    if u.scheme != "https" or (u.hostname or "") not in ("uploads.mangadex.org", "cdn.mangadex.org"):
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "image/jpeg,image/png"})
        with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 - host allowlisted
            raw = r.read()
        return raw if raw and len(raw) < 8 * 1024 * 1024 else None
    except (OSError, ValueError, http.client.HTTPException):
        return None


def comic_type(lang: Any) -> str:  # noqa: ANN401
    """Manga / Manhwa / Manhua from the language it was first written in."""
    return {"ja": "Manga", "ko": "Manhwa", "zh": "Manhua", "zh-hk": "Manhua"}.get(str(lang or "").lower(), "Comic" if lang else "")


def details(manga_id: str) -> dict[str, Any]:
    """Full detail card: cover, chapter count, rating, followers, tags, description, author."""
    mid = str(manga_id or "")
    if manga_sources.is_external(mid):
        try:
            return manga_sources.details(mid)
        except (manga_sources.SourceError, OSError, ValueError) as e:
            raise MangaError(str(e)) from None
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", mid):
        raise MangaError("that series id isn't valid")
    data = _get("/manga/" + mid, {"includes[]": ["cover_art", "author", "artist"]}).get("data") or {}
    row = _row(data)
    a = data.get("attributes") or {}
    stats: dict[str, Any] = {}
    try:
        s = _get("/statistics/manga/" + mid).get("statistics") or {}
        stats = s.get(mid) or {}
    except (MangaError, OSError, ValueError):  # statistics are a bonus, not a blocker
        pass
    names: list[str] = []
    genres: list[str] = []
    for tag in a.get("tags") or []:
        n = ((tag.get("attributes") or {}).get("name") or {}).get("en")
        if n:
            names.append(str(n))
            _TAG_IDS[str(n)] = str(tag.get("id") or "")
            if (tag.get("attributes") or {}).get("group") == "genre":
                genres.append(str(n))
    creators = []
    for rel in data.get("relationships") or []:
        if rel.get("type") in ("author", "artist"):
            n = (rel.get("attributes") or {}).get("name")
            if n:
                creators.append(str(n))
    rating = ((stats.get("rating") or {}).get("average")) or 0
    row.update({
        "alt": [str(v) for alt in a.get("altTitles") or [] for v in alt.values() if v][:6],
        "tags": names[:12],
        # 2026-12-23 (owner: one manga page, laid out like Atsu): genres first and brighter, the other tags after them
        "genres": genres, "themes": [n for n in names if n not in genres], "type": comic_type(a.get("originalLanguage")),
        "author": ", ".join(dict.fromkeys(creators))[:160],
        "rating": float(rating) if rating else 0.0,
        "follows": int(stats.get("follows") or 0),
        "total_chapters": (stats.get("chapter") or {}).get("total") if isinstance(stats.get("chapter"), dict) else (a.get("lastChapter") or ""),
        "languages": sorted({str(x) for x in a.get("availableTranslatedLanguages") or [] if x}),
        # Defensive: a legacy per-series "ru" marker must not report/downloads another language as active.
        "language": settings()["language"],
    })
    return row


def set_language(manga_id: str, lang: str) -> dict[str, Any]:
    """English-only (owner 2026-11-29). Keep the endpoint for old clients but refuse other languages.

    Nothing already downloaded is removed or renamed: a legacy "[ru]" folder stays readable, it just stops
    receiving new chapters in that language.
    """
    mid = str(manga_id or "")
    lang = str(lang or "").strip().lower()
    if lang != "en":
        raise MangaError("Manga downloads are English-only")
    with _lock:
        entry = _st["following"].get(mid)
        if not entry:
            raise MangaError("follow the series first")
        # Clear a legacy non-en per-series marker/title suffix, but preserve saved chapters/files.
        base = re.sub(r"\s*\[[a-z-]+\]$", "", entry.get("title") or mid)
        entry["language"] = "en"
        entry["title"] = base
        _save()
    return {"ok": True, "folder": entry["title"], "language": "en"}


_REC_CACHE: dict[str, Any] = {"t": 0.0, "key": "", "items": []}
_TAG_IDS: dict[str, str] = {}     # tag name -> MangaDex id (its search only takes ids); learned in details()


def recommend(limit: int = 12, titles: list[str] | None = None) -> list[dict[str, Any]]:
    """Suggest series like the ones the owner follows *and reads*: their MangaDex tags drive the search.

    `titles` are series the phone has marked read (its own reading history, never stored here). Followed
    series are always used; the phone's read titles are resolved through search and add more tag signals.
    """
    now = time.time()
    seeds = [str(t).strip()[:120] for t in (titles or []) if str(t).strip()][:6]
    key = str(limit) + "|" + "|".join(sorted(t.lower() for t in seeds))
    if _REC_CACHE["items"] and _REC_CACHE.get("key") == key and now - _REC_CACHE["t"] < 30 * 60:
        return _REC_CACHE["items"][:max(1, limit)]
    counts: dict[str, int] = {}
    reasons: list[str] = []
    for mid in list(_st["following"])[:8]:
        try:
            d = details(mid)
            for tag in d.get("tags") or []:
                counts[tag] = counts.get(tag, 0) + 1
            if d.get("title"):
                reasons.append(str(d["title"]))
        except (MangaError, OSError, ValueError):
            continue
    for title in seeds:
        try:
            hits = search(title, 1)
            if not hits:
                continue
            d = details(hits[0]["id"])
            for tag in d.get("tags") or []:
                counts[tag] = counts.get(tag, 0) + 1
            reasons.append(title)
        except (MangaError, OSError, ValueError):
            continue
    top = [t for t, _ in sorted(counts.items(), key=lambda kv: -kv[1])[:3]]
    popular: dict[str, Any] = {
        "limit": min(30, max(12, limit)), "includes[]": ["cover_art"],
        "order[followedCount]": "desc", "contentRating[]": ["safe", "suggestive"],
    }

    def ask(params: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            return [_row(m) for m in (_get("/manga", params).get("data") or [])]
        except (MangaError, OSError, ValueError):
            return []

    tag_ids = [_TAG_IDS[t] for t in top if _TAG_IDS.get(t)]
    rows = ask({**popular, "includedTags[]": tag_ids}) if tag_ids else []
    why = "Because you like " + ", ".join(reasons[:2] or top[:2])
    if not rows:      # no usable tags, or nothing has all of them: still show something useful
        rows, why = ask(popular), "Popular on MangaDex"
    rows = [r for r in rows if r["id"] not in _st["following"]][:max(1, limit)]
    for r in rows:
        r["why"] = why
    _REC_CACHE.update(t=now, key=key, items=rows)
    return rows


# Owner request 2026-11-21: chapter lists were slow to appear. A short-lived per-series cache means tapping
# back into a series (or the phone reloading its shelf) does not repeat several MangaDex round trips. It is
# invalidated as soon as a chapter is downloaded, so a freshly saved chapter shows up immediately.
_FEED_CACHE: dict[tuple[str, str, int, int], tuple[float, list[dict[str, Any]]]] = {}
_FEED_TTL = 60.0
# Owner 2026-11-29: no language fallback. If English has no downloadable chapters, say so and download nothing.
# Notes are cached with the feed (same key, same TTL). The name map stays for defensive labels on old saved files.
_FEED_NOTES: dict[tuple[str, str, int, int], str] = {}
_LANG_NAMES = {"en": "English", "ja": "Japanese", "es-la": "Spanish", "pt-br": "Portuguese", "fr": "French",
               "ru": "Russian", "id": "Indonesian", "vi": "Vietnamese", "de": "German", "it": "Italian",
               "ko": "Korean", "zh": "Chinese", "cs": "Czech", "hu": "Hungarian", "he": "Hebrew", "ar": "Arabic"}

# API-10: the Manga shelf and the per-series chapter list both walk the same CBZ folders. Cache each folder's
# stats briefly, keyed by the folder's mtime so a file arriving outside the agent is still seen promptly.
_DISK_CACHE: dict[str, tuple[int, float, list[dict[str, Any]]]] = {}
_DISK_LOCK = threading.Lock()
_DISK_TTL = 30.0
_SHELF_CACHE: tuple[float, dict[str, Any]] = (0.0, {})
_SHELF_REFRESHING = False
_SHELF_LOCK = threading.Lock()
_SHELF_COLD = threading.Lock()


def _feed_rows(mid: str, lang: str, want: int, offset: int = 0,
               background_if_cold: bool = False) -> list[dict[str, Any]]:
    """Page through MangaDex's feed (100 per call). want <= 0 means every chapter the series has."""
    key = (mid, lang, want, offset)
    hit = _FEED_CACHE.get(key)
    if hit:
        age = time.monotonic() - hit[0]
        if age < _FEED_TTL:
            return hit[1]
        if age < _FEED_STALE_MAX:   # review C7 (2026-11-24): answer now, ask MangaDex again in the background
            _refresh_feed(key, mid, lang, want, offset)
            return hit[1]
    if background_if_cold:
        # Owner report 2026-11-27: opening a chapter used to block the phone for 10-20 s on a cold feed.
        # Show the saved chapters at once and fill the online list in the background for the next open.
        _refresh_feed(key, mid, lang, want, offset)
        return []
    return _feed_fetch(key, mid, lang, want, offset)


_FEED_STALE_MAX = 6 * 3600.0
_FEED_REFRESHING: set[tuple[str, str, int, int]] = set()


def _refresh_feed(key: tuple[str, str, int, int], mid: str, lang: str, want: int, offset: int) -> None:
    with _lock:
        if key in _FEED_REFRESHING:
            return
        _FEED_REFRESHING.add(key)

    def refresh() -> None:
        try:
            _feed_fetch(key, mid, lang, want, offset)
        except Exception:  # noqa: BLE001 - the old list stays; the next open tries again
            pass
        finally:
            with _lock:
                _FEED_REFRESHING.discard(key)

    threading.Thread(target=refresh, name="manga-feed", daemon=True).start()


def _paged_feed(key: tuple[str, str, int, int], mid: str, lang: str, want: int, offset: int) -> list[dict[str, Any]]:
    """Page through MangaDex once. No fallback here - the caller decides what an empty feed means."""
    rows: list[dict[str, Any]] = []
    pos = max(0, offset)
    while True:
        take = 100 if want <= 0 else min(100, want - len(rows))
        if take <= 0:
            break
        params: dict[str, Any] = {
            "limit": take, "offset": pos, "order[chapter]": "desc", "includes[]": ["manga"],
            # 2026-11-23 (owner: every Immoral Guild chapter was only a "read it on the publisher's site" card):
            # external chapters have no pages on MangaDex - leave them out instead of saving that card
            "includeExternalUrl": 0,
        }
        if lang:
            params["translatedLanguage[]"] = [x.strip() for x in lang.split(",") if x.strip()]
        page = _get(f"/manga/{mid}/feed", params)
        batch = page.get("data") or []
        rows.extend(batch)
        total = _safe_int(page.get("total"))
        pos += len(batch)
        if want > 0 and len(rows) >= want:
            break
        if not batch or len(batch) < take or (total and pos >= total) or total <= 0:
            break
    _FEED_CACHE[key] = (time.monotonic(), rows)
    return rows


def _feed_fetch(key: tuple[str, str, int, int], mid: str, lang: str, want: int, offset: int) -> list[dict[str, Any]]:
    try:
        rows = _paged_feed(key, mid, lang, want, offset)
    except MangaError as e:
        # An outage is not "zero chapters". Keep the old list if there is one; otherwise explain it.
        _FEED_NOTES[key] = str(e)
        return list((_FEED_CACHE.get(key) or (0.0, []))[1])
    note = ""
    if lang and not rows:
        # Owner 2026-11-29: English only. Other languages are never queried or downloaded. An empty list is an
        # honest answer ("no downloadable English chapters") rather than a reason to switch languages.
        have = _LANG_NAMES.get(lang.strip(), lang.strip() or "this language")
        note = (f"No downloadable {have} chapters on MangaDex "
                "(only external links or chapters in other languages).")
    _FEED_NOTES[key] = note
    return rows


def chapter_note(mid: str, limit: int = 0, offset: int = 0) -> str:
    """Why the English chapter list is empty, for the phone."""
    mid = str(mid or "")
    if manga_sources.is_external(mid):
        return ""
    lang = settings()["language"]   # English-only; ignore a legacy per-series language marker
    key = (mid, lang, limit, offset)
    note = _FEED_NOTES.get(key, "")
    if note:
        return note
    if key in _FEED_CACHE:
        return ""
    return "Loading chapter list from MangaDex…" if key in _FEED_REFRESHING else ""


# --------------------------------------------------------------------------- release dates (owner 2026-12-02)
# The chapter list must show when a chapter was RELEASED, not when it was saved. Online feed rows carry `publishAt`;
# saved files that no feed row explains (extras, other sources, old downloads) keep the last release date we saw for
# their library id in manga-dates.json.
DATES = CONFIG_PATH.parent / "manga-dates.json"
_DATES_LOCK = threading.Lock()
_dates_cache: dict[str, str] | None = None


def _dates() -> dict[str, str]:
    global _dates_cache
    with _DATES_LOCK:
        if _dates_cache is None:
            try:
                raw = json.loads(DATES.read_text(encoding="utf-8"))
                _dates_cache = {str(k): str(v)[:10] for k, v in raw.items()} if isinstance(raw, dict) else {}
            except (OSError, ValueError):
                _dates_cache = {}
        return _dates_cache


def remember_dates(dates: dict[str, str]) -> None:
    """Keep chapters' release dates (YYYY-MM-DD) under their library ids; the file is written once for all of them."""
    cache = _dates()
    with _DATES_LOCK:
        new = {i: d for i, d in ((i, str(date or "")[:10]) for i, date in dates.items())
               if i and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) and cache.get(i) != d}
        if not new:
            return
        cache.update(new)
        try:
            jsonfile.save(DATES, cache, indent=None)
        except OSError:
            pass


def remember_date(iid: str, date: str) -> None:
    remember_dates({iid: date})


def release_date(iid: str) -> str:
    return _dates().get(str(iid or ""), "")


def _title_key(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(t or "").lower()).strip()


_fill_state: dict[str, Any] = {"running": False, "done": 0, "total": 0}


def fill_release_dates() -> dict[str, Any]:
    """Walk every followed series once so the saved chapters learn their release dates (one background thread)."""
    if _fill_state["running"]:
        return dict(_fill_state)
    mids = [m for m in list(_st["following"]) if m]
    _fill_state.update(running=True, done=0, total=len(mids))

    def work() -> None:
        try:
            for m in mids:
                try:
                    chapters(m)
                except Exception:  # noqa: BLE001 - one unreachable source must not stop the rest
                    pass
                _fill_state["done"] += 1
        finally:
            _fill_state["running"] = False

    threading.Thread(target=work, name="manga-dates", daemon=True).start()
    return dict(_fill_state)


# ---- a site that is down (2026-12-18, owner: "when for example Weeb Central is down for some time, change the manga
# source to the next best source until it is up again ... make that an automatic function of the agent").
# Every site is probed with a plain search. Two failed probes at least SOURCE_DOWN_AFTER apart = down; one good probe =
# up again. While a site is down its series are read from the best other site (sources_for's ranking), and only while:
# the follow itself is never changed.
SOURCE_DOWN_AFTER = 10 * 60.0
SOURCE_OK_EVERY = 30 * 60.0
PROBE_WORDS = ("solo", "one piece", "academy")   # Asura has no One Piece: one empty search proves nothing
BACKUP_FOR = 24 * 3600.0
BACKUP_MISS_FOR = 2 * 3600.0
_health: dict[str, dict[str, Any]] = {}
_health_lock = threading.Lock()
_health_loaded = False


def _health_file() -> Path:
    return STATE.parent / "manga-source-health.json"


def _health_rows() -> dict[str, dict[str, Any]]:
    global _health_loaded
    with _health_lock:
        if not _health_loaded:
            d = jsonfile.load(_health_file(), {})
            _health.update({k: v for k, v in d.items() if isinstance(v, dict)} if isinstance(d, dict) else {})
            _health_loaded = True
        return _health


def source_of(mid: str) -> str:
    return (manga_sources.split_id(mid) or ("mangadex", ""))[0]


def source_down(source: str) -> bool:
    return bool((_health_rows().get(source) or {}).get("down"))


def sources_down() -> list[dict[str, Any]]:
    """For the phone: the sites that are down now and since when."""
    return [{"source": s, "name": manga_sources.SOURCE_NAMES.get(s, "MangaDex"), "since": int(v.get("since") or 0)}
            for s, v in sorted(_health_rows().items()) if v.get("down")]


def _probe_source(source: str) -> None:
    """Raises when the site cannot be read."""
    if source == "mangadex":
        if not (_get("/manga", {"title": "one piece", "limit": 1}, timeout=15.0).get("data") or []):
            raise MangaError("empty answer")
    elif not any(manga_sources._SEARCH[source](q, 3) for q in PROBE_WORDS):   # an error is raised by the first one
        raise MangaError("empty answer")


def check_sources(probe: Any = None, now: float | None = None) -> dict[str, list[str]]:
    """Probe the sites that are due (healthy: every 30 min, failing: every call). {down: [...], up: [...]} = changes."""
    probe = probe or _probe_source
    now = time.time() if now is None else now
    rows = _health_rows()
    due = [s for s in ("mangadex", *manga_sources.SOURCES)
           if ((rows.get(s) or {}).get("fails") or now - float((rows.get(s) or {}).get("checked") or 0) >= SOURCE_OK_EVERY)]
    changed: dict[str, list[str]] = {"down": [], "up": []}
    if not due:
        return changed

    def one(s: str) -> str:
        try:
            probe(s)
            return ""
        except Exception as e:  # noqa: BLE001 - any failure means the site could not be read
            return str(e)[:160] or type(e).__name__
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="manga-health") as pool:
        result = dict(zip(due, pool.map(one, due)))
    # Nothing answers: this computer is offline, the sites are not down. A lone failing site is checked against one
    # that should work before it is blamed.
    if all(result.values()):
        rest = [s for s in ("mangadex", *manga_sources.SOURCES) if s not in result]
        if not any(not one(s) for s in rest):
            return changed
    with _health_lock:
        for s, err in result.items():
            row = _health.setdefault(s, {})
            row["checked"] = now
            if not err:
                if row.get("down"):
                    changed["up"].append(s)
                row.update(fails=0, first_fail=0, down=False, since=0, error="")
                continue
            row["fails"] = int(row.get("fails") or 0) + 1
            row["error"] = err
            row["first_fail"] = row.get("first_fail") or now
            if not row.get("down") and row["fails"] >= 2 and now - float(row["first_fail"]) >= SOURCE_DOWN_AFTER:
                row.update(down=True, since=row["first_fail"])
                changed["down"].append(s)
        jsonfile.save(_health_file(), dict(_health), indent=1, private=False)
    if changed["up"]:
        with _lock:
            for e in _st["following"].values():
                for k in ("backup_source", "backup_for", "backup_at"):
                    e.pop(k, None)
                # "not on this site" may only have meant "the site did not answer": look again
                for src, at in ((f"{FIRST_CATALOG}_source", f"{FIRST_CATALOG}_checked"), ("fill_source", "fill_checked")):
                    if not e.get(src):
                        e.pop(at, None)
            _save()
    return changed


def _readable_count(rid: str, row: dict[str, Any]) -> int:
    """How many different chapters can really be read there."""
    if source_of(rid) == "mangahere":
        return int(row.get("count") or 0)      # its list is a slow page-by-page walk
    try:
        if manga_sources.is_external(rid):
            nums = [c.get("chapter") for c in manga_sources.chapters(rid, 0)]
        else:
            nums = [(c.get("attributes") or {}).get("chapter") for c in _feed_rows(rid, "en", 0)]
    except Exception:  # noqa: BLE001 - not readable now = no use as a replacement
        return 0
    return len({_chapter_key(n) for n in nums if n})


def _backup_source(mid: str, entry: dict[str, Any]) -> str:
    """The best other site that has this series while its own site is down ("" = none). Kept for a day."""
    own = source_of(mid)
    if entry.get("backup_for") == own and entry.get("backup_at"):
        kept = str(entry.get("backup_source") or "")
        age = time.time() - float(entry["backup_at"])
        if kept and age < BACKUP_FOR and not source_down(source_of(kept)):
            return kept
        if not kept and age < BACKUP_MISS_FOR:
            return ""
    titles = [str(t).replace("_", " ") for t in (entry.get("title_en"), entry.get("title"),
                                                  *(entry.get("names") or []), *(entry.get("aka") or [])) if t]
    want = {k for k in map(_dup_key, titles) if k}
    # names the sites can search (Latin letters), each once, the usual ones first
    ask = [t for t in dict.fromkeys(titles) if _dup_key(t) and re.search(r"[A-Za-z]{3}", t)
           and not manga_sources.is_external(t)][:6]
    # A site's own count can be wrong (MangaDex lists licensed series whose chapters are not readable there), so the
    # chapters are really listed. Among the sites that have nearly all of them the best translation wins.
    known = len({_chapter_key(m.group(1)) for rec in (entry.get("files") or {}).values()
                 if isinstance(rec, dict) and (m := _CHAPTER_NO.search(str(rec.get("name") or "")))})
    found: dict[str, tuple[int, int]] = {}   # id -> (readable chapters, translation quality)
    for t in ask:
        for r in sources_for(t)["items"]:
            rid, src = str(r.get("id") or ""), str(r.get("source") or "")
            if rid in found or src == own or src in manga_sources.BAD_ORDER or source_down(src) or not (
                    _dup_key(r.get("title")) in want or rid == str(entry.get("mdx") or "-")):
                continue
            found[rid] = (_readable_count(rid, r), TRANSLATION_QUALITY.get(src, 1))
        if found and max(n for n, _ in found.values()) >= max(1, 0.9 * known):
            break
    top = max((n for n, _ in found.values()), default=0)
    best = max((rid for rid, (n, _) in found.items() if n and n >= 0.8 * top),
               key=lambda rid: (found[rid][1], found[rid][0]), default="")
    with _lock:
        live = _st["following"].get(mid)
        if live is not None:
            live.update(backup_source=best, backup_for=own, backup_at=time.time())
            _save()
    return best


def _readable_mid(mid: str, entry: dict[str, Any]) -> str:
    """The id to read chapters from now: the series' own, or its backup while that site is down."""
    if not entry or not source_down(source_of(mid)):
        return mid
    backup = _backup_source(mid, entry)
    if not backup:
        name = manga_sources.SOURCE_NAMES.get(source_of(mid), "MangaDex")
        raise MangaError(f"{name} is down and no other site has this series; it is tried again by itself")
    return backup


def chapters(manga_id: str, limit: int = 0, offset: int = 0,
             background_if_cold: bool = False) -> list[dict[str, Any]]:
    """The series chapters, newest first. limit 0 (the default) = all of them, across feed pages."""
    mid = str(manga_id or "")
    entry = _st["following"].get(mid) or {}
    lang = settings()["language"]   # English-only; saved non-English CBZs stay readable as local rows below
    if entry:
        mid = _readable_mid(mid, entry)   # another site while the series' own one is down
    if manga_sources.is_external(mid):
        # The extra catalogs already return English-only rows. Shape them like MangaDex feed rows so the
        # shared "have / on disk" logic below works unchanged; ids stay namespaced.
        try:
            ext = manga_sources.chapters(mid, limit, offset)
        except (manga_sources.SourceError, OSError, ValueError) as e:
            raise MangaError(str(e)) from None
        raw = [{"id": r["id"], "source": r.get("source"), "attributes": {
            "chapter": r.get("chapter", ""), "title": r.get("title", ""),
            "translatedLanguage": "en", "pages": r.get("pages", 0), "publishAt": r.get("date", "")}}
            for r in ext]
    else:
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", mid):
            raise MangaError("that series id isn't valid")
        raw = _feed_rows(mid, lang, limit, offset, background_if_cold=background_if_cold)
    have = set(entry.get("chapters") or [])
    files = entry.get("files") or {}
    disk = disk_chapters(entry.get("title") or "")   # one disk scan, not one per feed row
    by_chapter: dict[str, list[dict[str, Any]]] = {}
    for d in disk:
        num = str(d.get("chapter") or "")
        if num:
            by_chapter.setdefault(num, []).append(d)

    used: set[str] = set()
    dates: dict[str, str] = {}
    out: list[dict[str, Any]] = []
    for c in raw:
        a = c.get("attributes") or {}
        # Last guard: never surface a non-English online row as downloadable, even from a stale cache. Old saved
        # CBZs are still added from disk below, so the owner can keep reading what is already on the phone/PC.
        code = str(a.get("translatedLanguage") or "").strip()
        if code and code != lang:
            continue
        cid = str(c.get("id") or "")
        saved = files.get(cid) or {}
        num = str(a.get("chapter") or "")
        # A saved CBZ is the source of truth even when manga.json is stale. Keep the old one-file-per-number
        # behaviour: duplicate scanlations share one slot and each file is used only once.
        match = next((d for d in by_chapter.get(num, []) if d.get("name") not in used), None)
        if match:
            used.add(str(match["name"]))
        rel = str(a.get("publishAt") or "")[:10]
        file_iid = saved.get("iid") or (match or {}).get("iid", "")
        if rel and file_iid:
            dates[str(file_iid)] = rel
        out.append({
            "id": cid, "chapter": num, "title": str(a.get("title") or ""),
            "lang": str(a.get("translatedLanguage") or ""), "date": rel,
            "pages": _safe_int(a.get("pages")), "have": cid in have or bool(match),
            "file": saved.get("name") or (match or {}).get("name", ""),
            "iid": saved.get("iid") or (match or {}).get("iid", ""),
        })
    remember_dates(dates)
    # Chapters on disk but missing from the current feed (deleted upstream, old download, other language)
    # must still be readable from the Manga page.
    online: dict[tuple[str, str], str] = {}     # (title, chapter) -> date, of the chapters that are not saved
    for row in out:
        if row["date"] and not row["have"]:
            online.setdefault((_title_key(row["title"]), row["chapter"]), row["date"])
    dates = {}
    for d in disk:
        if d.get("name") in used:
            continue
        d_title = Path(str(d.get("name") or "")).stem.split(" - ", 1)[-1]
        d_date = release_date(str(d.get("iid") or ""))
        if not d_date:
            key = _title_key(d_title)
            d_date = online.get((key, d.get("chapter") or ""), "") if key else ""
            if d_date:
                dates[str(d.get("iid") or "")] = d_date
        out.append({"id": "file:" + str(d.get("iid") or ""), "chapter": d.get("chapter", ""),
                    "title": d_title,
                    "lang": str(d.get("lang") or ""), "date": d_date, "pages": 0, "have": True,
                    "local": True, "file": d.get("name", ""), "iid": d.get("iid", "")})
    remember_dates(dates)
    return out


def chapters_view(mid: str, limit: int = 0, offset: int = 0) -> dict[str, Any]:
    """The phone's chapter reply: rows plus a short reason when a language has no downloadable chapters."""
    rows = chapters(mid, limit, offset, background_if_cold=True)
    return {"chapters": rows, "note": chapter_note(mid, limit, offset)}


def _page_urls(chapter_id: str) -> list[str]:
    # Only real MangaDex chapter ids can be asked for pages. A local CBZ has no chapter id at all - asking
    # /at-home/server/file:<library id> is what put "the manga source answered 404" on the Manga page.
    if str(chapter_id or "").startswith("file:"):
        raise MangaNotFound("this chapter is a local file, not an online chapter")
    if manga_sources.is_external(chapter_id):
        try:
            return manga_sources.page_urls(chapter_id)
        except (manga_sources.SourceError, OSError, ValueError) as e:
            raise MangaError(str(e)) from None
    data = _get(f"/at-home/server/{chapter_id}")
    ch = data.get("chapter") or {}
    base = str(data.get("baseUrl") or "").rstrip("/")
    # 2026-12-23: the list is called dataSaver but its folder is data-saver; "/dataSaver/" answers with MangaDex's web page
    small = bool(settings()["data_saver"] and ch.get("dataSaver"))
    folder, files = ("data-saver", ch["dataSaver"]) if small else ("data", ch.get("data") or [])
    h = str(ch.get("hash") or "")
    if not base or not h or not files:
        raise MangaError("that chapter has no pages to download")
    return [f"{base}/{folder}/{h}/{f}" for f in files]


# 2026-12-23: chapters of a site whose page order is checked (manga_sources.BAD_ORDER). The same chapter on another site shows the
# order. For a chapter that only this site has, chapters with a known order are asked first: if the site sends those right, it
# is believed (_site_in_order).
_ORDER_KNOWN: dict[str, dict[str, list[str]]] = {   # file names as in the address; compared with other sites on 2026-12-23
    "atsu": {"atsu:ABSKN:M7CJKo": ["f377c22d", "02fa3cbd", "31dfcaaf", "cbb57c57", "5578b525", "25d2ca6b", "3a1ff892", "cad99500"],
             "atsu:FRP7l:LyieAo": [str(i) for i in range(13)],
             "atsu:EqLmB:uwqoKa": [str(i) for i in range(7)]}}
ORDER_KNOWN_S = 10 * 60
_ORDER_OK: dict[str, tuple[float, bool]] = {}
_ORDER_OK_LOCK = threading.Lock()
_ORDER_FEEDS: dict[str, tuple[float, list[dict[str, list[str]]]]] = {}
ORDER_FEEDS_S = 6 * 3600


def _page_names(urls: list[str]) -> list[str]:
    return [u.split("?", 1)[0].rsplit("/", 1)[-1].split(".", 1)[0] for u in urls]


def _numbers_in_order(names: list[str]) -> bool:
    """Pages called 0, 1, 2… must come in that order. Other names say nothing about the order."""
    nums = [int(n) for n in names if n.isdecimal()]
    return len(nums) != len(names) or nums == sorted(set(nums))


def _site_in_order(source: str) -> bool:
    """Does the site send its pages in the right order now? Asked with chapters whose order is known, at most every 10 minutes.
    One wrong answer, or fewer than two answers, means no."""
    with _ORDER_OK_LOCK:
        hit = _ORDER_OK.get(source)
        if hit and time.time() - hit[0] < ORDER_KNOWN_S:
            return hit[1]
        good, wrong = 0, False
        for cid, want in _ORDER_KNOWN.get(source, {}).items():
            try:
                names = _page_names(manga_sources.shuffled_page_urls(cid))
            except manga_sources.SourceError:
                continue
            if len(names) == len(want) and all(n[:8] == w for n, w in zip(names, want)):
                good += 1
            else:
                wrong = True
                break
        ok = good >= 2 and not wrong
        _ORDER_OK[source] = (time.time(), ok)
        return ok


def _order_refs(mid: str, num: str) -> list[str]:
    """The same chapter on the sites with a good page order (chapter ids, best translation first)."""
    hit = _ORDER_FEEDS.get(mid)
    # found nowhere can also mean "the other sites did not answer just now": ask again soon
    if not hit or time.time() - hit[0] > (ORDER_FEEDS_S if hit[1] else ORDER_KNOWN_S):
        entry = dict(_st["following"].get(mid) or {})
        if not entry.get("title"):
            try:
                entry = {"title": details(mid).get("title") or ""}
            except (MangaError, OSError, ValueError):
                entry = {}
        titles = [str(t).replace("_", " ") for t in (entry.get("title_en"), entry.get("title"), *(entry.get("names") or [])) if t]
        want = {k for k in map(_dup_key, titles) if k}
        ids: dict[str, None] = {}
        for t in [t for t in dict.fromkeys(titles) if re.search(r"[A-Za-z]{3}", t)][:4]:
            for r in sources_for(t)["items"]:
                src = str(r.get("source") or "")
                if src not in manga_sources.BAD_ORDER and not source_down(src) and (
                        _dup_key(r.get("title")) in want or str(r.get("id")) == str(entry.get("mdx") or "-")):
                    ids[str(r["id"])] = None
        feeds = []
        for rid in ids:
            try:
                rows = manga_sources.chapters(rid, 0) if manga_sources.is_external(rid) else chapters(rid, 0)
            except (MangaError, manga_sources.SourceError, OSError, ValueError):
                continue
            by: dict[str, list[str]] = {}
            for c in rows:
                cid = str(c.get("id") or "")
                if cid and not cid.startswith("file:") and not c.get("local") and _row_language(c) in ("", "en"):
                    by.setdefault(_chapter_key(c.get("chapter")), []).append(cid)
            feeds.append(by)
        hit = (time.time(), feeds)
        _ORDER_FEEDS[mid] = hit
    key = _chapter_key(num)
    return [by[key][0] for by in hit[1] if key and by.get(key)]


def _page_print(body: bytes) -> tuple[int, float, int]:
    """(what the page looks like as 256 bits, its shape, its width)."""
    from PIL import Image
    im = Image.open(io.BytesIO(body))
    w, h = im.size
    px = list(im.convert("L").resize((17, 16)).getdata())
    return sum(1 << (y * 16 + x) for y in range(16) for x in range(16) if px[y * 17 + x] > px[y * 17 + x + 1]), w / max(1, h), w


def page_order(shuffled: list[tuple[int, float, int]], ref: list[tuple[int, float, int]]) -> list[int] | None:
    """For every page of ref, in order, the shuffled page that is the same picture. None unless all pages pair up one to one."""
    if len(shuffled) != len(ref):
        return None
    pairs = sorted((bin(a[0] ^ b[0]).count("1"), i, j) for i, a in enumerate(shuffled) for j, b in enumerate(ref)
                   if abs(a[1] - b[1]) <= 0.08 * b[1])
    left: dict[int, int] = {}
    for dist, i, j in pairs:
        if dist > 40:
            break
        if j not in left and i not in left.values():
            left[j] = i
    return [left[j] for j in range(len(ref))] if len(left) == len(ref) else None


def _ordered_pages(mid: str, chapter: dict[str, Any], cid: str) -> list[str]:
    """Page addresses in reading order for a chapter of a BAD_ORDER site. The site's own pictures are used when every page is
    recognised and they are at least as wide; otherwise the other site's copy, which is in order already. With no other copy
    the site's own order is used, but only while it sends the chapters with a known order right."""
    name = manga_sources.SOURCE_NAMES.get(source_of(cid), "This site")
    plain: list[str] = []
    try:
        mixed = manga_sources.shuffled_page_urls(cid)
    except manga_sources.SourceError:
        mixed = []
    with ThreadPoolExecutor(max_workers=_page_workers()) as pool:
        prints = lambda urls: list(pool.map(lambda u: _page_print(_fetch_bytes(u)), urls))  # noqa: E731
        mine: list[tuple[int, float, int]] | None = None
        for ref_id in _order_refs(mid, str(chapter.get("chapter") or ""))[:3]:
            try:
                ref = _page_urls(ref_id)
                if len(ref) != len(mixed):
                    plain = plain or ref
                    continue
                theirs = prints(ref)
                plain = plain or ref
                mine = mine if mine is not None else prints(mixed)
            except (MangaError, OSError, ValueError):
                continue
            order = page_order(mine, theirs)
            if order:
                wide = sum(mine[i][2] for i in order) >= sum(p[2] for p in theirs)
                return [mixed[i] for i in order] if wide else ref
    if plain:
        return plain
    if mixed and _numbers_in_order(_page_names(mixed)) and _site_in_order(source_of(cid)):
        return mixed
    raise MangaError(f"only {name} has this chapter, and its page order could not be checked now; it is tried again later")


def _pages_in_order(mid: str, chapter: dict[str, Any], cid: str) -> list[str]:
    return _ordered_pages(mid, chapter, cid) if source_of(cid) in manga_sources.BAD_ORDER else _page_urls(cid)


PAGE_MAX = 16 * 1024 * 1024


def _fetch_bytes(url: str) -> bytes:
    # Extra catalogs serve pages from their own CDNs; the source's Referer keeps those images reachable.
    headers = {"User-Agent": UA}
    ref = manga_sources.referer_for(url)
    if ref:
        headers["Referer"] = ref
    req = urllib.request.Request(url, headers=headers)
    for attempt in range(3):
        _throttle(url)
        try:
            with urllib.request.urlopen(req, timeout=45) as r:  # noqa: S310 - URL from the MangaDex page API
                body = r.read(PAGE_MAX)
                left = getattr(r, "length", 0)
            if left and len(body) < PAGE_MAX:      # read(n) ends quietly when the connection drops
                raise OSError("the picture was cut off")
            _site_answered(url, False)
            if body[:64].lstrip().lower().startswith((b"<!doctype", b"<html")):   # 2026-12-23: never save a web page as a picture
                raise MangaError("a page answered with a web page, not a picture")
            return body
        except urllib.error.HTTPError as e:
            if e.code in (429, 503):
                _site_answered(url, True)
            if e.code == 404:
                raise MangaNotFound("a page of this chapter is no longer on MangaDex") from None
            if e.code in (408, 429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(0.5 * (2 ** attempt))
                continue
            raise MangaError(f"a page answered {e.code}") from None
        except (OSError, http.client.HTTPException) as e:
            if attempt < 2:
                time.sleep(0.5 * (2 ** attempt))
                continue
            raise e if isinstance(e, OSError) else OSError(str(e) or type(e).__name__) from e
    raise MangaError("a page could not be downloaded")


def _safe(name: str) -> str:
    """One filesystem component. MangaDex titles/chapter names contain slashes (e.g. 'Hello/Goodbye'),
    which used to create a missing parent directory and permanently fail a whole catch-up series."""
    text = re.sub(r'[<>:"|?*/\\\x00-\x1f]', "_", str(name or ""))
    return re.sub(r"\s+", " ", text).strip(" .")[:90] or "chapter"


_CHAPTER_NO = re.compile(r"(?:^|\s)Ch(?:apter)?\s*(\d+(?:\.\d+)?)", re.I)


def _chapter_key(chapter: Any) -> str:
    """One chapter number, however the source spells it: '86.1', 'Ch 86.1', '086.10' -> '86.1'.

    MangaDex often has several UUIDs for the same chapter (different scanlation groups/reuploads). Keying
    the New shelf by UUID let one saved CBZ appear as two 'New chapter' warnings on the phone.
    """
    s = str(chapter or "").strip().lower()
    m = re.search(r"\d+(?:\.\d+)?", s)
    if not m:
        return re.sub(r"\s+", " ", s)[:80]
    num = m.group(0)
    if "." not in num:
        return str(int(num))
    whole, frac = num.split(".", 1)
    frac = frac.rstrip("0")
    return f"{int(whole)}.{frac}" if frac else str(int(whole))


def _recent_key(mid: str, chapter: Any) -> str:
    return f"{mid}:{_chapter_key(chapter) or 'chapter'}"


# --------------------------------------------------------------------------- language guard (owner 2026-11-29)
_LANG_CACHE: dict[str, str] = {}
_LANG_CACHE_MAX = 4000


def _row_language(row: Any) -> str:  # noqa: ANN401
    """Normalised language of a feed/chapter row. Handles both our `lang` and MangaDex's raw attribute."""
    if not isinstance(row, dict):
        return ""
    code = str(row.get("lang") or "")
    if not code:
        code = str(row.get("translatedLanguage") or "")
    if not code:
        attrs = row.get("attributes")
        if isinstance(attrs, dict):
            code = str(attrs.get("translatedLanguage") or "")
    return code.strip().lower()


def _chapter_language(cid: str) -> str:
    """Verified MangaDex language of one chapter id (cached); "" when it cannot be verified.

    Used when a caller (an older phone, or a hand-written row) gives us no language. An unverifiable
    chapter is never treated as English: download() refuses it instead of silently saving another language.
    """
    cid = str(cid or "")
    if not cid or cid.startswith("file:"):
        return ""
    if manga_sources.is_external(cid):
        # Our external adapters expose English releases only; never ask MangaDex about a namespaced id.
        return "en"
    with _lock:
        if cid in _LANG_CACHE:
            return _LANG_CACHE[cid]
    try:
        data = _get(f"/chapter/{cid}")
    except (MangaError, OSError, ValueError):
        return ""
    obj = data.get("data") if isinstance(data.get("data"), dict) else data
    attrs = (obj or {}).get("attributes") or {}
    lang = str(attrs.get("translatedLanguage") or "").strip().lower()
    with _lock:
        if len(_LANG_CACHE) >= _LANG_CACHE_MAX:
            _LANG_CACHE.clear()
        _LANG_CACHE[cid] = lang
    return lang


def _prefetch_languages(cids: list[str], batch: int = 100) -> int:
    """Fill the language cache for many MangaDex chapter ids with GET /chapter?ids[]=... (100 per call)."""
    with _lock:
        todo = list(dict.fromkeys(c for c in cids if c and c not in _LANG_CACHE))
    got = 0
    for i in range(0, len(todo), batch):
        part = todo[i:i + batch]
        try:
            page = _get("/chapter", {"ids[]": part, "limit": len(part),
                                     "contentRating[]": ["safe", "suggestive", "erotica", "pornographic"]})
        except (MangaError, OSError, ValueError):
            continue    # the per-chapter fallback in _chapter_language still works for these
        with _lock:
            if len(_LANG_CACHE) + len(part) >= _LANG_CACHE_MAX:
                _LANG_CACHE.clear()
            for row in page.get("data") or []:
                lang = str(((row or {}).get("attributes") or {}).get("translatedLanguage") or "").strip().lower()
                if row.get("id") and lang:
                    _LANG_CACHE[str(row["id"])] = lang
                    got += 1
    return got


def _guess_language(name: str) -> str:
    """Last-resort title hint for an old CBZ with no ComicInfo and no chapter id. Only strong signals."""
    text = str(name or "")
    if re.search(r"[\u0400-\u04ff]", text):
        return "ru"
    if "¡" in text or "¿" in text or re.search(r"\bñ\b", text, re.I):
        return "es-la"
    if re.search(r"\b(yang|dari|ke)\b", text, re.I):
        return "id"
    if re.search(r"çã|ções", text, re.I):
        return "pt-br"
    return ""


def _migrate_recent() -> None:
    """One-time cleanup of old UUID-keyed arrivals: keep the newest record per chapter number.

    Also clears the stale 404 banner left by the old 'file:<iid>' download attempts. Runs at startup, and
    writes the state at most once, so the phone stops seeing duplicate warnings on its next sync.
    """
    with _lock:
        recent = _st.get("recent") or {}
        best: dict[tuple[str, str, str], tuple[float, str, dict[str, Any]]] = {}
        for key, rec in recent.items():
            if not isinstance(rec, dict):
                continue
            # Key by series + chapter number only. Two MangaDex ids (different scanlation groups) for
            # the same chapter must collapse to one New-shelf row, whatever the file name says.
            ident = (str(rec.get("mid") or ""), _chapter_key(rec.get("chapter")))
            at = float(rec.get("at") or 0)
            old = best.get(ident)
            if old is None or at >= old[0]:
                best[ident] = (at, key, rec)
        cleaned = {v[1]: v[2] for v in best.values()}
        changed = len(cleaned) != len(recent)
        if "the manga source answered 404" in str(_st.get("last_error", "")):
            _st["last_error"] = ""
            changed = True
        if changed:
            _st["recent"] = cleaned
            _save()


def invalidate_disk_cache() -> None:
    """A chapter was written/removed: the next disk lookup must re-stat that folder."""
    with _DISK_LOCK:
        _DISK_CACHE.clear()


def _cbz_lang(path: Path | str) -> str:
    """Language of a saved CBZ, read from ComicInfo.xml. "" for a missing, broken or unlabelled file.

    Only the tiny XML member is opened - no page decoding - so this is safe on the slow media disk and
    on a chapter another tool touched. BadZipFile / XML errors never take the chapter list down.
    """
    key = ""
    try:
        st = os.stat(path)
        key = f"{path}|{st.st_mtime_ns}|{st.st_size}"
        hit = _lang_cache().get(key)
        if hit is not None:
            return hit
    except OSError:
        return ""
    lang = _cbz_lang_read(path)
    _lang_remember(key, lang)
    return lang


_CBZ_LANG_CACHE: dict[str, str] | None = None
_LANG_LOCK = threading.Lock()
_LANG_PATH = CONFIG_PATH.parent / "cbz-lang-cache.json"
_lang_dirty = 0


def _lang_cache() -> dict[str, str]:
    """2026-12-02: a CBZ's language never changes while its size and mtime are the same, so reading ComicInfo.xml of ~13k
    files (what made the language migration scan take hours on the busy USB disk) is done once and remembered."""
    global _CBZ_LANG_CACHE
    with _LANG_LOCK:
        if _CBZ_LANG_CACHE is None:
            try:
                raw = json.loads(_LANG_PATH.read_text(encoding="utf-8"))
                _CBZ_LANG_CACHE = {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
            except (OSError, ValueError):
                _CBZ_LANG_CACHE = {}
        return _CBZ_LANG_CACHE


def _lang_remember(key: str, lang: str) -> None:
    global _lang_dirty
    cache = _lang_cache()
    with _LANG_LOCK:
        cache[key] = lang
        _lang_dirty += 1
        if _lang_dirty >= 300:
            _lang_dirty = 0
            try:
                jsonfile.save(_LANG_PATH, cache, indent=None)
            except OSError:
                pass


def _cbz_lang_read(path: Path | str) -> str:
    try:
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if n.lower() == "comicinfo.xml"]
            if not names:
                return ""
            data = z.read(names[0])
        root = ET.fromstring(data)
    except (OSError, ValueError, zipfile.BadZipFile, ET.ParseError):
        return ""
    for node in root.iter():
        if str(node.tag).split("}")[-1].lower() == "languageiso":
            return str(node.text or "").strip().lower()
    return ""


def _record_langs() -> dict[str, dict[str, str]]:
    """Series folder -> {file name: language} from the download records ("Ch 1.cbz" exists in many series)."""
    out: dict[str, dict[str, str]] = {}
    with _lock:
        for e in _st["following"].values():
            names = out.setdefault(_safe(e.get("title") or ""), {})
            names.update((str(f["name"]), str(f.get("lang") or "").strip().lower())
                         for f in (e.get("files") or {}).values() if isinstance(f, dict) and f.get("name"))
    return out


def disk_chapters(title: str, record_lang: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Every saved CBZ of a series, from the files themselves - not just what manga.json remembers.

    An interrupted state write (or an old install) can leave chapters on disk missing from `following`.
    Listing the folder means the Manga page never hides a chapter the owner already downloaded.
    API-10: one short-lived, folder-mtime-keyed cache replaces the glob + stat + sort on every call.
    """
    folder = directory() / _safe(title)
    try:
        stamp = folder.stat().st_mtime_ns
    except OSError:
        return []
    key = str(folder)
    now = time.time()
    with _DISK_LOCK:
        hit = _DISK_CACHE.get(key)
        if hit and hit[0] == stamp and now - hit[1] < _DISK_TTL:
            return [dict(c) for c in hit[2]]
    # Owner 2026-11-29: the phone must see the language of every saved chapter. New CBZs carry it in
    # ComicInfo.xml; manga.json is the fallback for files saved before that field existed.
    if record_lang is None:
        record_lang = _record_langs().get(folder.name, {})
    root = directory().resolve()   # once per series: resolving it for every chapter was half of a cold shelf
    out: list[dict[str, Any]] = []
    for f in sorted(folder.glob("*.cbz")):
        m = _CHAPTER_NO.search(f.stem)
        num = m.group(1) if m else ""
        rel = f"{folder.name}/{f.name}"
        try:
            st = f.stat()
        except OSError:
            continue
        lang = record_lang.get(f.name, "") or _cbz_lang(f)   # 2026-12-02: the record first: no zip is opened for a known file
        out.append({"chapter": num, "name": f.name, "path": rel, "iid": _library_iid(rel, root),
                    "lang": lang, "size": st.st_size, "mtime": int(st.st_mtime)})
    out.sort(key=lambda c: (float(c["chapter"]) if re.fullmatch(r"\d+(?:\.\d+)?", c["chapter"] or "") else 1e9,
                            c["name"]))
    with _DISK_LOCK:
        _DISK_CACHE[key] = (stamp, time.time(), out)
    return [dict(c) for c in out]


def fetch_cover(manga_id: str, cover: str, series: str = "") -> str:
    """Save the series artwork into its folder so the Books library shows the same cover as the Manga page.

    MangaDex serves renders at .256/.512.jpg; ask for 512 even when the search feed gave a smaller one.
    """
    url = str(cover or "").strip()
    if not url.startswith("https://"):
        return ""
    url = re.sub(r"\.\d+\.jpg$", ".512.jpg", url)
    folder = directory() / _safe(series or manga_id)
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / "cover.jpg"
    tmp = folder / "cover.part"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 - MangaDex cover URL
            data = r.read(4 * 1024 * 1024)
            left = getattr(r, "length", 0)
        if left:
            raise MangaError("the cover image did not arrive completely")
        if len(data) < 1024:
            raise MangaError("the cover image was empty")
        with open(tmp, "wb") as f:
            f.write(data)
        tmp.replace(dest)
        return str(dest)
    except (OSError, ValueError, http.client.HTTPException) as e:
        raise MangaError(f"could not save the cover art ({e})") from e
    finally:
        tmp.unlink(missing_ok=True)


_COVER_MISS: dict[str, float] = {}   # series id -> when its official cover could not be fetched


def _official_cover(mid: str, entry: dict[str, Any]) -> bytes | None:
    """The series' real cover: MangaDex's when the series is known there, else the link saved when it was followed,
    else the catalog's own page."""
    if time.time() - _COVER_MISS.get(mid, 0.0) < 600:
        return None

    def api() -> bytes | None:
        u = mid if re.fullmatch(r"[0-9a-fA-F-]{36}", mid) else str(entry.get("mdx") or "")
        return _image(_cover(_get("/manga/" + u, {"includes[]": ["cover_art"]}).get("data") or {})) if u else None

    saved = str(entry.get("cover") or "")
    tries: list[Any] = [lambda: _image(str(entry.get("md_cover") or "")), lambda: _image(saved), api]
    if manga_sources.is_external(mid):
        tries += [lambda: manga_sources.cover_from(saved, mid) if saved else None, lambda: manga_sources.cover_bytes(mid)]
    for t in tries:
        try:
            data = t()
        except Exception:  # noqa: BLE001 - the next place gets its turn
            continue
        if data and looks_like_image(data):
            return data
    _COVER_MISS[mid] = time.time()
    return None


def cover_bytes(manga_id: str) -> bytes | None:
    """Cover art for the phone's Manga page: the saved artwork, else the series' official cover (kept in
    manga-covers/ after the first time).

    2026-12-18 (owner: "broken preview/front images or wrong images for the front"): a followed series never uses a
    chapter's first page any more - that is often a scan group's credits page. Only a folder that is not followed
    (nothing else is known about it) still does. `manga_id` may be such a folder's name.
    """
    mid = str(manga_id)
    entry = _st["following"].get(mid) or {}
    root = directory()
    kept = STATE.parent / "manga-covers" / (re.sub(r"[^A-Za-z0-9_.-]", "_", mid)[:120] + ".img")
    if entry and kept.is_file():
        return kept.read_bytes()
    folders = [root / _safe(entry.get("title") or mid)]
    if entry.get("title"):
        folders.append(root / _safe(mid))
    for folder in folders:
        for name in ("cover.jpg", "cover.png", "folder.jpg", "folder.png"):
            p = folder / name
            if p.is_file():
                return p.read_bytes()
    if entry or manga_sources.is_external(mid) or re.fullmatch(r"[0-9a-fA-F-]{36}", mid):
        data = _official_cover(mid, entry)
        if data and entry:
            try:
                kept.parent.mkdir(parents=True, exist_ok=True)
                tmp = kept.with_suffix(f".{threading.get_ident()}.part")
                tmp.write_bytes(data)
                tmp.replace(kept)
            except OSError:
                pass
        return data
    chapters = disk_chapters(folders[0].name)
    if chapters:
        try:
            import book_covers
            with zipfile.ZipFile(root / chapters[0]["path"]) as z:
                names = [n for n in z.namelist() if n.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))]
                if names:
                    return book_covers.thumb(z.read(sorted(names)[0]))
        except Exception:  # noqa: BLE001 - a bad first page just falls back to the title card
            pass
    return None


def _rescan() -> None:
    """Refresh both indexes right away: Manga sees new chapters, Books stops seeing deleted ones."""
    try:
        import server_app
        invalidate_disk_cache()
        invalidate_shelf_cache()
        # MEDIA-11: a chapter id used before the file existed may be in the per-id negative cache.
        server_app.library.invalidate("manga")
        server_app.library.invalidate("books")
        server_app.library.scan("manga", True)
        server_app.library.scan("books", True)
    except Exception:  # noqa: BLE001 - a missed rescan only delays the library view until the next tick
        pass


def _rescan_added() -> None:
    """Chapters were only ADDED: index them now, but keep the known list in use meanwhile. 2026-12-19: `_rescan` drops it
    first, so every page being read waited for a walk of the whole library after each series of the chapter search.
    Books leaves Books/Manga out, so it needs no scan here."""
    try:
        import server_app
        invalidate_disk_cache()
        invalidate_shelf_cache()
        server_app.library.scan("manga", True)
    except Exception:  # noqa: BLE001 - a missed rescan only delays the library view until the next tick
        pass


def _rescan_after_check() -> None:
    """A check only adds Manga CBZs (Books deliberately excludes Books/Manga), so refresh that one index.
    Non-forced scan uses the existing stale-while-revalidate path and cannot block the check worker on the slow
    HDD. The regular library tick picks up Books if anything else changed.
    """
    try:
        import server_app
        invalidate_disk_cache()
        invalidate_shelf_cache()
        server_app.library.scan("manga")
    except Exception:  # noqa: BLE001 - a missed rescan only delays the shelf until the next library tick
        pass


PLACEHOLDER_MAX_PAGES = 2
PLACEHOLDER_MAX_BYTES = 60_000


def looks_like_image(body: bytes) -> bool:
    """JPEG, PNG, GIF, WebP, AVIF or BMP by their first bytes - not an HTML / JSON error page."""
    head = bytes(body[:16])
    return (head.startswith((b"\xff\xd8\xff", b"\x89PNG", b"GIF8", b"BM")) or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")
            or head[4:8] == b"ftyp")


def looks_like_placeholder(pages: int, image_bytes: int) -> bool:
    """A real chapter is several pages or at least one big image; 1-2 tiny images are a site's stand-in strip."""
    return pages <= PLACEHOLDER_MAX_PAGES and image_bytes < PLACEHOLDER_MAX_BYTES


def _page_for_phone(body: bytes) -> tuple[bytes, str]:
    """A downloaded page as (bytes, extension) the phone can decode, named for what it really is.

    2026-12-22 (owner: "the new Kuma Kuma chapters' pages aren't in the correct places"): MangaTown's CDN
    switched to AVIF (ftyp...), and every page was being saved as `.jpg` regardless of its real bytes. Android
    cannot reliably decode AVIF, so those pages rendered blank and the reader filled the slots with neighbours.
    Re-encode AVIF/HEIF to WebP - what chapters 1-130 already are - and give every other format its true
    extension so the reader and the page server stop mislabelling it.
    """
    head = bytes(body[:16])
    if head.startswith(b"\xff\xd8\xff"):
        return body, "jpg"
    if head.startswith(b"\x89PNG"):
        return body, "png"
    if head.startswith(b"GIF8"):
        return body, "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return body, "webp"
    if head.startswith(b"BM"):
        return body, "bmp"
    if head[4:8] == b"ftyp":   # AVIF / HEIF container
        try:
            import pillow_heif
            from PIL import Image
            pillow_heif.register_heif_opener()
            im = Image.open(io.BytesIO(body))
            im.load()
            if im.mode not in ("RGB", "RGBA"):
                im = im.convert("RGB")
            out = io.BytesIO()
            im.save(out, format="WEBP", quality=90, method=4)
            return out.getvalue(), "webp"
        except Exception:  # noqa: BLE001 - no decoder: keep the bytes but at least label them AVIF, not JPEG
            return body, "avif"
    return body, "jpg"


def _chapter_file(chapter: dict[str, Any]) -> str:
    return _safe(f"Ch {chapter.get('chapter') or '?'}" + (f" - {chapter['title']}" if chapter.get("title") else "")) + ".cbz"


PAGES_AHEAD = 12


def _write_pages(z: zipfile.ZipFile, urls: list[str]) -> int:
    """Download pages side by side and write them in reading order as 0001.jpg, 0002.webp... Returns the image bytes.
    Only PAGES_AHEAD pages are asked for ahead of the one being written: a long chapter asked for in one go once took
    the agent to 5.8 GiB (2026-11-22)."""
    got = 0
    pool = ThreadPoolExecutor(max_workers=_page_workers())
    try:
        todo = iter(urls)
        ahead = deque(pool.submit(_fetch_bytes, u) for _, u in zip(range(PAGES_AHEAD), todo))
        number = 0
        while ahead:
            number += 1
            try:
                body = ahead.popleft().result()
                if not looks_like_image(body):
                    # 2026-12-07: Onimai's doujinshi chapters were 9 KB HTML error pages saved as .jpg
                    raise ValueError("the site sent a web page instead of a picture")
                ahead.extend(pool.submit(_fetch_bytes, u) for _, u in zip(range(1), todo))
                data, ext = _page_for_phone(body)
                z.writestr(f"{number:04d}.{ext}", data)
                got += len(data)
            except (OSError, ValueError) as e:      # MangaNotFound passes: the chapter is gone, not the site
                raise MangaError(f"page {number} of {len(urls)} failed to download") from e
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    return got


def _make_cbz(series: str, chapter: dict[str, Any], urls: list[str], dest: Path, lang: str = "en") -> str:
    """Download a chapter's pages into a CBZ under Books/Manga/<series>/, atomically.

    Owner 2026-11-29: every CBZ carries its language so the language can never be lost again. It is
    English-only today, but the writer takes a language so a future verified download cannot mislabel one.
    """
    dest.mkdir(parents=True, exist_ok=True)
    num = chapter.get("chapter") or "?"
    final = dest / _chapter_file(chapter)
    tmp = final.with_suffix(".part")
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED) as z:
            info = ('<?xml version="1.0" encoding="utf-8"?>\n<ComicInfo><LanguageISO>'
                    + _xml_escape(str(lang or "en").strip().lower()) + "</LanguageISO></ComicInfo>")
            z.writestr("ComicInfo.xml", info.encode("utf-8"))
            got = _write_pages(z, urls)
        if looks_like_placeholder(len(urls), got):
            # Owner 2026-12-07 (Kuma Kuma Kuma Bear 131 = one 7 KB grey strip): some sites answer with a single
            # "loading" / "chapter not ready" image. Never save that as the chapter; the next check retries it.
            raise MangaError(f"the source gave a placeholder image instead of chapter {num}'s pages")
        tmp.replace(final)
        try:   # a new chapter is about to be read: an SSD reading copy (hot_cache, 2026-11-24)
            import hot_cache
            hot_cache.want(final)
        except Exception:  # noqa: BLE001
            pass
    finally:
        tmp.unlink(missing_ok=True)   # a failed chapter must never leave a half-written .part behind
    return final.name


def _library_iid(rel: str, root: Path | None = None) -> str:
    """The Manga-library id so the Manga page can open the chapter in the existing reader.

    media_library.scan() uses Path.as_posix() for the relative path (forward slashes even on Windows),
    so the id must be built the same way - otherwise the reader link never resolves. The root is the
    manga directory (Books/Manga), which is now its own library kind.
    """
    try:
        from media_library import Library
        # 2026-12-18: the library resolves links (/home/user -> /home/user), so the id must use the real path too;
        # with the link's path every chapter saved after the move got an id the reader could not open.
        return Library.make_id(root or directory().resolve(), rel.replace("\\", "/"))
    except Exception:  # noqa: BLE001 - a missing iid only disables the direct "Read" link
        return ""


def download(manga_id: str, chapter: dict[str, Any], rescan: bool = True, lang: str = "") -> dict[str, Any]:
    """_download, and remember why a chapter could not be saved (manga_care.missing shows it; 2026-12-19)."""
    import manga_care
    try:
        out = _download(manga_id, chapter, rescan, lang)
    except _Unfollowed:
        raise
    except (MangaError, OSError, manga_sources.SourceError) as e:
        manga_care.note(manga_id, chapter.get("chapter"), str(e) or type(e).__name__)
        raise
    manga_care.note(manga_id, chapter.get("chapter"), "")
    return out


def _download(manga_id: str, chapter: dict[str, Any], rescan: bool = True, lang: str = "") -> dict[str, Any]:
    """Download one English chapter; returns {name, path, iid, lang}. Safe to call for an already-saved chapter.

    Owner 2026-11-29: never save another language. A caller that gives no language is checked against
    MangaDex's /chapter/{id}; an unverifiable chapter is refused rather than guessed.
    """
    mid = str(manga_id)
    cid = str(chapter.get("id") or "")
    explicit = str(lang or "").strip().lower()
    if explicit and explicit != "en":
        raise MangaError("Manga downloads are English-only")
    claim = _row_language(chapter) or explicit
    if claim and claim != "en":
        raise MangaError("Manga downloads are English-only (this chapter is "
                         + _LANG_NAMES.get(claim, claim) + ")")
    # A row's `lang` (including one sent by an older phone) is a claim, not proof. Online chapters are
    # checked against MangaDex before a single byte is written; an unverifiable chapter is refused.
    code = _chapter_language(cid) if cid and not cid.startswith("file:") else claim
    if code != "en":
        raise MangaError("Manga downloads are English-only (this chapter is "
                         + (_LANG_NAMES.get(code, code) if code else "of unknown language") + ")")
    rec = _st["following"].get(mid) or {}
    if not rec and not rescan:      # rescan=False is a background pass over a followed series, True is a tap on the phone
        raise _Unfollowed("this series is no longer followed")
    # Owner 2026-11-29: extra-catalog chapters can be downloaded straight from a search result, before a
    # follow exists. Use that catalog's real title; "Manga" would file every series in one stray folder.
    if not rec.get("title") and manga_sources.is_external(mid):
        try:
            series = _safe(details(mid).get("title") or mid)
        except (MangaError, OSError, ValueError):
            series = _safe(mid)
    else:
        series = _safe(rec.get("title") or _title({"attributes": {"title": {"en": rec.get("title", "Manga")}}}))
    urls = _pages_in_order(mid, chapter, cid)
    name = _make_cbz(series, chapter, urls, directory() / series, lang="en")
    iid = _library_iid(f"{series}/{name}")
    remember_date(iid, str(chapter.get("date") or chapter.get("publishAt") or ""))
    with _lock:
        if rec and mid not in _st["following"]:      # removed while its pages were coming in
            folder = directory() / series
            (folder / name).unlink(missing_ok=True)
            try:
                folder.rmdir()
            except OSError:
                pass                                 # other chapters are in it
            raise _Unfollowed("this series is no longer followed")
        entry = _st["following"].setdefault(mid, {"title": series, "cover": rec.get("cover", ""),
                                                   "added": time.time(), "chapters": [], "files": {}})
        entry.setdefault("chapters", [])
        entry.setdefault("files", {})[cid] = {"name": name, "iid": iid, "at": time.time(), "lang": "en"}
        if cid not in entry["chapters"]:
            entry["chapters"].append(cid)
        _st["last_error"] = ""
        _save()
    # A chapter was just written - drop this series' cached feed so the next open shows it straight away.
    for k in [k for k in list(_FEED_CACHE) if k[0] == mid]:
        _FEED_CACHE.pop(k, None)
    if rescan:
        _rescan_added()  # the new chapter is readable immediately, without a manual Rescan in Books
    return {"name": name, "iid": iid, "path": f"{series}/{name}", "lang": "en"}


# --------------------------------------------------------------------------- follow / check
# Progress of the background "download every chapter" worker, keyed by manga id.
_dl_lock = threading.Lock()
_dl_progress: dict[str, dict[str, Any]] = {}


def download_progress(mid: str = "") -> dict[str, Any]:
    """What the first-import worker is doing, so the Manga page can show a status line."""
    with _dl_lock:
        if mid:
            return dict(_dl_progress.get(mid) or {})
        return {k: dict(v) for k, v in _dl_progress.items()}


# A follow of a 500-chapter series and a manual "get all" must not spawn unbounded disk/API workers. The cap now
# scales with the machine (see _TUNE / _probe_tune) instead of a fixed 2, and can change live via _dl_sem.set_limit.
_dl_sem = _Gate(_dl_series())
_dl_active: set[str] = set()


# --------------------------------------------------------------------------- gap fill from the extra catalogs
# Owner 2026-11-30: "some manga have only one chapter and are not downloading more". MangaDex removed most English
# chapters of licensed series (Slime: 25 of ~150, Boarding School Juliet: 1 of ~120), so a MangaDex follow stopped
# early. After the MangaDex pass, the same series is looked up on the extra catalogs (manga_sources) by an EXACT
# title match and the missing chapter numbers are saved into the same folder. English only, like everything else.
FILL_RECHECK_S = 7 * 86400
# 2026-12-19: the search hides a site that did not answer, so "found nowhere" can also mean "the internet was away for a
# minute" (Frieren and Slime were written off for a week like that). An empty answer is asked again after 6 hours.
FILL_EMPTY_RECHECK_S = 6 * 3600


def _recheck_s(kept: Any) -> int:
    return FILL_RECHECK_S if kept else FILL_EMPTY_RECHECK_S


@lru_cache(maxsize=8192)
def _norm_title(text: Any) -> str:
    t = str(text or "").lower().replace("’", "'")
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", t)
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def _series_names(entry: dict[str, Any]) -> set[str]:
    names = [entry.get("title"), entry.get("title_en"), *(entry.get("alt") or [])]
    return {n for n in (_norm_title(x) for x in names if x) if len(n) >= 3}


def _best_on_sites(entry: dict[str, Any], wanted: Any, search: Any = None,
                   chapter_list: Any = None) -> tuple[str, int, bool]:
    """The site id with this exact title, accepted by wanted(id), that lists the most chapters: (id or "", how many
    chapters, did any site fail to answer)."""
    names = _series_names(entry)
    search = search or manga_sources.search_sites
    chapter_list = chapter_list or manga_sources.chapters
    best, best_n, failed = "", 0, False
    seen: set[str] = set()
    for q in [x for x in (entry.get("title_en"), entry.get("title")) if x]:
        try:
            rows = search(str(q), 8)
        except Exception:  # noqa: BLE001 - one catalog failing never stops the download
            failed = True
            continue
        for r in rows:
            rid = str(r.get("id") or "")
            if not rid or rid in seen or not wanted(rid) or _norm_title(r.get("title")) not in names:
                continue
            seen.add(rid)
            try:
                n = len({_chapter_key(c.get("chapter")) for c in chapter_list(rid, 0) if c.get("chapter")})
            except Exception:  # noqa: BLE001
                failed = True
                continue
            if n > best_n:
                best, best_n = rid, n
    return best, best_n, failed


def _fill_source(mid: str, entry: dict[str, Any], *, search: Any = None, chapter_list: Any = None) -> str:
    """The extra-catalog id that has this series with the most chapters ("" = none found). Cached for a week."""
    if manga_sources.is_external(mid):
        return ""
    if time.time() - float(entry.get("fill_checked") or 0) < _recheck_s(entry.get("fill_source")) and "fill_source" in entry:
        kept = str(entry.get("fill_source") or "")
        if kept and source_down(source_of(kept)):   # 2026-12-18: that site is down - the next best one meanwhile
            other = _backup_source(mid, entry)
            return other if manga_sources.is_external(other) else ""
        return kept
    best, best_n, failed = _best_on_sites(entry, lambda rid: True, search, chapter_list)
    if best or not failed:   # an outage is not "no site has it"
        entry["fill_source"], entry["fill_checked"], entry["fill_count"] = best, time.time(), best_n
    return best


def _look_up(mid: str, entry: dict[str, Any], fn: Any) -> str:
    """Run _fill_source / _catalog_source on a copy and store only what it learned. 2026-12-19: they search several
    sites; doing that under _lock made every /v1/manga answer wait for it (up to 40 s during "Get every missing chapter")."""
    before = dict(entry)
    work = dict(before)
    src = fn(mid, work)
    with _lock:
        learned = {k: v for k, v in work.items() if k not in before or before[k] != v}
        if learned:
            entry.update(learned)
            _save()
    return src


def _source_rows(src: str, chapter_list: Any = None) -> dict[str, dict[str, Any]]:
    """Chapter number -> one English row of that catalog (the first listed wins)."""
    out: dict[str, dict[str, Any]] = {}
    for c in (chapter_list or manga_sources.chapters)(src, 0):
        key = _chapter_key(c.get("chapter"))
        if key and key not in out:
            out[key] = c
    return out


# 2026-12-01 (owner: "try Weeb Central, then MangaDex, then other sources when it can't find a source"): the order
# every whole-series download uses. Weeb Central is first because MangaDex dropped most English chapters of
# licensed series; a chapter one source can't serve is simply left for the next one.
FIRST_CATALOG = "weebcentral"


def _catalog_source(mid: str, entry: dict[str, Any], catalog: str = FIRST_CATALOG, *, search: Any = None,
                    chapter_list: Any = None) -> str:
    """This series on one catalog (exact title match, most chapters); "" = not there. Cached for a week."""
    if manga_sources.is_external(mid):
        return ""
    key_src, key_at = f"{catalog}_source", f"{catalog}_checked"
    if source_down(catalog):
        return ""          # not remembered: the series may well be there when the site is back
    if time.time() - float(entry.get(key_at) or 0) < _recheck_s(entry.get(key_src)) and key_src in entry:
        return str(entry.get(key_src) or "")
    best, _, failed = _best_on_sites(entry, lambda rid: rid.startswith(catalog + ":"), search, chapter_list)
    if best or not failed:   # 2026-12-18: an outage is not "this site does not have it" for a week
        entry[key_src], entry[key_at] = best, time.time()
    return best


def _fill_from(mid: str, src: str, have_nums: set[str], on_progress: Any = None,
               chapter_list: Any = None) -> tuple[int, int, str]:
    """Download the chapter numbers not on disk yet from one catalog id. A chapter it can't serve is skipped (the
    next source gets it); after 5 failures in a row the catalog is treated as down. Returns (added, todo, error)."""
    try:
        rows = _source_rows(src, chapter_list)
    except Exception as e:  # noqa: BLE001
        return 0, 0, str(e)[:200]
    return _fill_rows(mid, rows, have_nums, on_progress)


def _fill_gaps(mid: str, have_nums: set[str], on_progress: Any = None) -> tuple[int, int, str]:
    """Download the chapter numbers still missing from the other extra catalogs. Returns (added, total, error).

    2026-12-03 (MangaHere 404 fix): the best catalog is tried first; when it fails (dead page, 5 failures in a row) the
    NEXT catalogs get the chapters that are still missing, so one broken source never leaves a series short."""
    entry = _st["following"].get(mid) or {}
    src = _look_up(mid, entry, _fill_source)
    tried: list[str] = []
    if src and src != entry.get(f"{FIRST_CATALOG}_source"):
        tried.append(src)
    else:
        nxt = _next_source(entry, []) if src else ""
        if nxt:
            tried.append(nxt)
    if not tried:
        return 0, 0, ""
    total_added, total_todo, errors = 0, 0, []
    for _ in range(4):                       # at most 4 catalogs per series per pass
        cur = tried[-1]
        before = len(have_nums)
        try:
            rows = _source_rows(cur)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{cur.split(':')[0]}: {str(e)[:100]}")
            rows = {}
        added, todo, err = _fill_rows(mid, rows, have_nums, on_progress) if rows else (0, 0, "")
        total_added += added
        total_todo = max(total_todo, todo)
        if err:
            errors.append(err)
        if not err and rows:
            break                            # this catalog served everything it was asked for
        nxt = _next_source(entry, tried)
        if not nxt or len(have_nums) == before and not rows and not err:
            break
        tried.append(nxt)
    return total_added, total_todo, ("; ".join(errors)[:300] if total_added == 0 or errors else "")


def _next_source(entry: dict[str, Any], tried: list[str]) -> str:
    """The best extra catalog that is neither the first one nor one of the ids in `tried` (not cached)."""
    skip = {FIRST_CATALOG, *(t.split(":")[0] for t in tried)}
    return _best_on_sites(entry, lambda rid: rid.split(":")[0] not in skip)[0]


def _fill_rows(mid: str, rows: dict[str, dict[str, Any]], have_nums: set[str], on_progress: Any = None) -> tuple[int, int, str]:
    have = {_chapter_key(n) for n in have_nums}
    todo = [rows[k] for k in sorted(rows, key=lambda k: float(k) if re.fullmatch(r"\d+(\.\d+)?", k) else 1e9)
            if k not in have]
    added = 0
    # 2026-12-01: one chapter the catalog can't serve no longer stops the whole series (Genius Prince: chapter 1 failed,
    # so 140 chapters were never fetched). Skip it, keep going; give up only after 5 failures in a row (source down).
    failed_in_row, last_err, skipped = 0, "", 0
    for c in todo:
        if _low_disk():
            return added, len(todo), "stopped: not enough free space (Windows D: keeps 10 GB)"
        try:
            download(mid, c, rescan=False, lang="en")
            have_nums.add(_chapter_key(c.get("chapter")))
            added += 1
            failed_in_row = 0
        except _Unfollowed:
            raise
        except (MangaError, OSError, manga_sources.SourceError) as e:
            failed_in_row += 1
            skipped += 1
            last_err = str(e)[:200]
            if failed_in_row >= 5:
                return added, len(todo), f"stopped after 5 failures in a row: {last_err}"
        if on_progress:
            on_progress(added, len(todo))
    return added, len(todo), (f"{skipped} chapter(s) skipped: {last_err}" if skipped else "")


def _download_all(mid: str) -> None:
    """One worker per series, at most _dl_series() at once. Safe to call from follow/backfill/button."""
    _tune_soon()                         # measure the drive once, the first time anything downloads
    with _dl_lock:
        if mid in _dl_active:
            return                       # another worker already owns this series
        _dl_active.add(mid)
    try:
        with _dl_sem:
            _download_all_now(mid)
    except _Unfollowed:
        with _dl_lock:
            _dl_progress.pop(mid, None)
    finally:
        with _dl_lock:
            _dl_active.discard(mid)


def _saved_ids(entry: dict[str, Any], title: str) -> set[str]:
    """2026-12-18 (owner: "a bunch of mangas show only 20 chapters"): chapter ids whose file is really on disk.
    The follow record kept every chapter ever saved, so chapter files lost in the move to the laptop (~11,000) were
    still counted as saved and never fetched again. A chapter with no file record is kept as before."""
    on_disk = {str(d.get("iid") or "") for d in disk_chapters(title) if isinstance(d, dict)}
    files = entry.get("files") or {}
    out = set()
    for cid in entry.get("chapters") or []:
        rec = files.get(cid)
        if not isinstance(rec, dict) or not rec.get("iid") or str(rec.get("iid")) in on_disk:
            out.add(str(cid))
    return out


def _have_nums(entry: dict[str, Any], title: str) -> set[str]:
    """Chapter numbers saved here or held on a phone."""
    on_disk = (d.get("chapter") for d in disk_chapters(title) if isinstance(d, dict))
    return {_chapter_key(n) for n in (*on_disk, *phone_nums(entry)) if n}


def _download_all_now(mid: str) -> None:
    """Fetch every chapter of a followed series. Runs off the request thread: long series take a while."""
    entry = _st["following"].get(mid) or {}
    title = entry.get("title") or mid
    have_ids = _saved_ids(entry, title)
    have_nums = _have_nums(entry, title)
    # 1. Weeb Central first (owner 2026-12-01), 2. MangaDex for what it lacks, 3. the other catalogs.
    first_added = 0
    if not manga_sources.is_external(mid) and not _low_disk():
        wc = _look_up(mid, entry, _catalog_source)
        if wc:
            with _dl_lock:
                _dl_progress[mid] = {"done": 0, "total": 0, "error": "", "source": FIRST_CATALOG}

            def first_step(n: int, todo: int) -> None:   # progress while Weeb Central downloads
                with _dl_lock:
                    _dl_progress[mid].update(done=n, total=todo)
            first_added, _, _ = _fill_from(mid, wc, have_nums, first_step)
    try:
        feed = chapters(mid, 0)     # 0 = all chapters, paged through the MangaDex feed
    except (MangaError, OSError) as e:
        with _dl_lock:
            _dl_progress[mid] = {"done": 0, "total": 0, "error": str(e)[:200]}
        with _lock:
            _st["last_error"] = str(e)[:200]
            _save()
        return
    total = len(feed)
    with _dl_lock:
        _dl_progress[mid] = {"done": 0, "total": total, "error": ""}
    done, skipped, failed_in_row = 0, 0, 0
    for c in feed:
        if _low_disk():
            with _dl_lock:
                _dl_progress[mid]["error"] = "stopped: not enough free space (Windows D: keeps 10 GB)"
            break
        cid = str(c.get("id") or "")
        num = str(c.get("chapter") or "")
        if _row_language(c) not in ("", "en"):
            skipped += 1               # defense in depth: a stale cache must never queue a non-English row
            continue
        if source_of(cid) in manga_sources.BAD_ORDER and _chapter_key(num) not in have_nums and not (
                _site_in_order(source_of(cid)) or _order_refs(mid, num)):
            skipped += 1               # its page order can't be checked now; the catch-up looks again
            continue
        if cid.startswith("file:") or c.get("local"):
            # A CBZ already on disk has no online chapter to fetch - but it IS done. (2026-11-29: these rows were
            # skipped without counting, so a series with only saved chapters showed "downloading 0/51" forever.)
            done += 1
            with _dl_lock:
                _dl_progress[mid].update(done=done, skipped=skipped)
            continue
        key = _chapter_key(num) if num else ""
        if cid in have_ids or (key and key in have_nums):
            done += 1                      # already saved on disk: don't fetch it twice
        else:
            try:
                # 2026-11-23 (owner): a whole series being downloaded (first follow / backfill) is NOT "new" -
                # only chapters the regular check finds are listed under New
                download(mid, c, rescan=False)
                failed_in_row = 0
                have_ids.add(cid)
                if key:
                    have_nums.add(key)
            except _Unfollowed:
                raise
            except MangaNotFound:
                skipped += 1               # deleted upstream, not a source outage: keep going
            except (MangaError, OSError) as e:
                with _dl_lock:
                    _dl_progress[mid]["mangadex_error"] = str(e)[:200]
                with _lock:
                    _st["last_error"] = str(e)[:200]
                    _save()
                failed_in_row += 1
                if failed_in_row >= SITE_DOWN_AFTER:
                    break                  # stop hammering the site; the other catalogs still get their turn
                continue                   # one chapter without pages must not end the whole series
            done += 1
        with _dl_lock:
            _dl_progress[mid].update(done=done, skipped=skipped)
    # chapters MangaDex no longer has in English: fill them from the extra catalogs (same folder)
    if not manga_sources.is_external(mid) and not _low_disk():
        def step(n: int, total_extra: int) -> None:
            with _dl_lock:
                _dl_progress[mid].update(done=done + n, total=total + total_extra)
        added, extra, err = _fill_gaps(mid, have_nums, step)
        with _dl_lock:
            _dl_progress[mid].update(done=done + added, total=total + extra, filled=added)
            if err:
                _dl_progress[mid]["error"] = err
    with _dl_lock:
        _dl_progress[mid]["finished"] = True
    _rescan_added()   # one index refresh for the whole first import, not one per chapter


SITE_DOWN_AFTER = 4     # chapters failing one after another: the site is down, not the chapter
WIN_D_MIN_GB = 10


def _low_disk(min_free: int = 5 << 30) -> bool:
    """True when the manga folder's disk has less than 5 GB free (the backfill stops instead of filling it)."""
    try:
        if shutil.disk_usage(str(directory())).free < min_free:
            return True
    except Exception:  # noqa: BLE001
        pass
    # 2026-12-18: on the laptop the Linux disk is a file on Windows D: (D:\WSL\Ubuntu\ext4.vhdx). Linux reports
    # ~700 GB free while D: itself had 31 GB; filling D: would stop WSL. Keep some free on D: (owner 2026-12-19: 10 GB, was 25).
    try:
        if Path("/mnt/d").is_dir() and shutil.disk_usage("/mnt/d").free < WIN_D_MIN_GB << 30:
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


_backfill = {"running": False, "series": 0, "done": 0, "current": "", "stopped": "", "started": 0.0}


def backfill_status() -> dict[str, Any]:
    with _dl_lock:
        return {**_backfill, "per_series": {k: dict(v) for k, v in _dl_progress.items()},
                "catchup": catchup_status()}   # additive: the old keys and auth are unchanged


@lru_cache(maxsize=8192)      # merge_duplicate_follows compares every series with every other one
def _dup_key(text: Any) -> str:
    """One title however it is spelled: "Ki Nichijou" = "Kinichijou", "koi_ka_mahou" = "Koi ka Mahou!"."""
    t = unicodedata.normalize("NFKD", str(text or "").casefold())
    key = "".join(c for c in t if c.isalnum())
    return key if len(key) >= 5 else ""


def _is_md(mid: str) -> bool:
    return not manga_sources.is_external(mid)


def learn_names() -> int:
    """2026-12-18 (owner: "there are a bunch of duplicate mangas"): once per series, its MangaDex id and other names
    ("Mayonaka Heart Tune" = "Tune In to the Midnight Heart"), plus MangaDex's cover. A miss is retried monthly."""
    now = time.time()
    with _lock:
        todo = {m: dict(e) for m, e in _st["following"].items()
                if not e.get("names_at") or (not e.get("mdx") and now - float(e["names_at"]) > 30 * 86400)}
    params = {"includes[]": ["cover_art"], "contentRating[]": ["safe", "suggestive", "erotica", "pornographic"]}

    def names(m: dict[str, Any]) -> list[str]:
        at = m.get("attributes") or {}
        return list(dict.fromkeys([str(v) for v in (at.get("title") or {}).values()]
                                  + [str(v) for x in at.get("altTitles") or [] for v in x.values()]))[:40]

    found: dict[str, dict[str, Any]] = {}
    asked: set[str] = set()
    ids = [m for m in todo if _is_md(m)]
    for i in range(0, len(ids), 50):
        try:
            rows = _get("/manga", {**params, "ids[]": ids[i:i + 50], "limit": 100}).get("data") or []
        except (MangaError, OSError, ValueError):
            continue
        asked.update(ids[i:i + 50])
        for m in rows:
            if str(m.get("id")) in todo:
                found[str(m["id"])] = m
    for mid in [m for m in todo if not _is_md(m)]:
        e = todo[mid]
        titles = [str(t).replace("_", " ") for t in (e.get("title_en"), e.get("title")) if t]
        titles += [re.sub(r"\(.*?\)", "", t).strip() for t in titles if "(" in t]
        want = {k for k in map(_dup_key, titles) if k}
        ok = True
        for q in dict.fromkeys(titles):
            try:
                rows = _get("/manga", {**params, "title": q, "limit": 10}).get("data") or []
            except (MangaError, OSError, ValueError):
                ok = False
                continue
            # colored / long-strip editions carry the same alternative names, but are other books
            rows = [m for m in rows if not re.search(r"colou?red|long strip", " ".join(
                str(v) for v in ((m.get("attributes") or {}).get("title") or {}).values()), re.I)]
            hit = next((m for m in rows if want & {_dup_key(n) for n in names(m)}), None)
            if hit:
                found[mid] = hit
                break
        if ok or mid in found:
            asked.add(mid)
    with _lock:
        for mid in asked:
            e = _st["following"].get(mid)
            if e is None:
                continue
            e["names_at"] = now
            m = found.get(mid)
            if m:
                e["mdx"], e["names"] = str(m.get("id") or ""), names(m)
                e["md_cover"] = _cover(m) or ""
        if asked:
            _save()
    return len(found)


def _same_series(a: str, ea: dict[str, Any], b: str, eb: dict[str, Any]) -> bool:
    """Two follows of one series. Two different MangaDex series are never the same one (colored editions, anthologies)."""
    if _is_md(a) and _is_md(b):
        return False
    ia, ib = (a if _is_md(a) else ea.get("mdx")), (b if _is_md(b) else eb.get("mdx"))
    if ia and ib:
        return ia == ib
    if ea.get("fill_source") == b or eb.get("fill_source") == a:
        return True
    ka = {_dup_key(ea.get("title")), _dup_key(ea.get("title_en"))} - {""}
    kb = {_dup_key(eb.get("title")), _dup_key(eb.get("title_en"))} - {""}
    na, nb = _norm_title(ea.get("title")), _norm_title(eb.get("title"))
    return bool(ka & kb or (len(na) >= 3 and na in _series_names(eb)) or (len(nb) >= 3 and nb in _series_names(ea)))


def _disk_by_num(title: str) -> dict[str, dict[str, Any]]:
    return {_chapter_key(c["chapter"]): c for c in disk_chapters(_safe(title)) if c.get("chapter")}


def _merge_pair(keep: str, drop: str) -> dict[str, str]:
    """Fold `drop` into `keep`. The folder with more chapters is the one kept; chapters only the other one has are moved
    into it and the rest of that folder goes to manga-duplicates/ - nothing is deleted. Returns {old iid: new iid}."""
    fol = _st["following"]
    ke, de = fol[keep], fol[drop]
    tk, td = str(ke.get("title") or keep), str(de.get("title") or drop)
    nk, nd = set(_disk_by_num(tk)) | phone_nums(ke), set(_disk_by_num(td)) | phone_nums(de)
    best, other = (td, tk) if len(nd) > len(nk) else (tk, td)
    files = {**(de.get("files") or {}), **(ke.get("files") or {})}
    root = directory()
    if _safe(best) != _safe(other) and (root / _safe(other)).is_dir():
        src, dst = root / _safe(other), root / _safe(best)
        have = set(_disk_by_num(best))
        aside = STATE.parent / "manga-duplicates" / _safe(other)
        moved: dict[str, str] = {}
        for num, c in _disk_by_num(other).items():
            p = root / c["path"]
            if num not in have and p.is_file() and not (dst / p.name).exists():
                dst.mkdir(parents=True, exist_ok=True)
                shutil.move(str(p), str(dst / p.name))
                moved[str(c.get("iid"))] = _library_iid(f"{dst.name}/{p.name}")
        for rec in files.values():
            if isinstance(rec, dict) and rec.get("iid") in moved:
                rec["iid"] = moved[rec["iid"]]
        for p in list(src.iterdir()):
            aside.mkdir(parents=True, exist_ok=True)
            if not (aside / p.name).exists():
                shutil.move(str(p), str(aside / p.name))
        try:
            src.rmdir()
        except OSError:
            pass
    else:
        moved = {}
    invalidate_disk_cache()
    now_on_disk = _disk_by_num(best)
    remap = dict(moved)
    for e in (ke, de):
        for rec in (e.get("files") or {}).values():
            if isinstance(rec, dict) and rec.get("iid"):
                m = _CHAPTER_NO.search(str(rec.get("name") or ""))
                row = now_on_disk.get(_chapter_key(m.group(1))) if m else None
                if row and row.get("iid") and row["iid"] != rec["iid"]:
                    remap[str(rec["iid"])] = str(row["iid"])
    ke["title"] = best
    ke["files"] = files
    ke["chapters"] = list(dict.fromkeys([*(ke.get("chapters") or []), *(de.get("chapters") or [])]))
    # old names and ids: the phone's copies saved under them still belong to this series
    ke["aka"] = [x for x in dict.fromkeys([*(ke.get("aka") or []), *(de.get("aka") or []), tk, td,
                                           str(de.get("title_en") or ""), drop]) if x and x != best]
    ke["on_phone"] = sorted({str(n) for e in (ke, de) for n in (e.get("on_phone") or [])})
    st = {ke.get("status"), de.get("status")}
    ke["status"] = next((s for s in ("reading", "read", "to_read") if s in st), ke.get("status") or "")
    if _is_md(keep) and not _is_md(drop):   # new chapters keep coming from the site that has them
        ke["fill_source"], ke["fill_checked"] = drop, time.time()
        if drop.startswith(FIRST_CATALOG + ":"):
            ke[FIRST_CATALOG + "_source"], ke[FIRST_CATALOG + "_checked"] = drop, time.time()
    for k in [k for k, v in _st["recent"].items() if k.startswith(drop + ":") or (isinstance(v, dict) and v.get("mid") == drop)]:
        _st["recent"].pop(k, None)
    del fol[drop]
    return remap


def _edit_reading_states(change: Any) -> int:  # noqa: ANN401
    """Run change(state) -> bool on every account's saved reading state; returns how many files were changed. Goes
    through routes_library when it is loaded: it keeps the states in memory and has the lock for them."""
    lib = sys.modules.get("routes_library")
    changed = 0
    with lib.STATE_LOCK if lib else contextlib.nullcontext():
        for f in sorted(Path(BOOKS_STATE).glob("*/state.json")):
            try:
                state = lib._state_load(f) if lib else json.loads(f.read_text(encoding="utf-8"))
                if not isinstance(state, dict) or not change(state):
                    continue
                data = json.dumps(state, separators=(",", ":"))
                if lib:
                    lib._state_save(f, data)
                else:
                    jsonfile.write(f, data, private=False)
                changed += 1
            except (OSError, ValueError):
                continue
    return changed


def _move_read_places(remap: dict[str, str]) -> None:
    """The reading place and read marks of a merged chapter follow it to the copy that stays."""
    def move(state: dict[str, Any]) -> bool:
        changed = False
        prefs = state.get("prefs")
        for table in (state.get("pos"), state.get("marks"), prefs.get("read") if isinstance(prefs, dict) else None):
            if isinstance(table, dict):
                for old, new in remap.items():
                    if old in table and new not in table:
                        table[new] = table[old]
                        changed = True
        return changed
    _edit_reading_states(move)


def merge_duplicate_follows() -> list[str]:
    """2026-12-01 (owner: "Heart Gear: 0 chapters saved"): a series followed twice is folded into one. 2026-12-18: also
    two catalog follows, other spellings and other names (see learn_names), and the second folder leaves the shelf."""
    merged: list[str] = []
    remap: dict[str, str] = {}
    with _lock:
        fol = _st.get("following") or {}
        for xm in [m for m in fol if not _is_md(m)]:
            if xm not in fol:
                continue
            others = [m for m, e in fol.items() if m != xm and _same_series(m, e, xm, fol[xm])]
            if not others:
                continue
            keep, drop = next((m for m in others if _is_md(m)), others[0]), xm
            if not _is_md(keep):
                def worth(m: str) -> tuple[int, bool, int]:
                    t = str(fol[m].get("title") or "")
                    return len(set(_disk_by_num(t)) | phone_nums(fol[m])), " " in t, len(fol[m].get("files") or {})
                keep, drop = sorted((keep, drop), key=worth, reverse=True)
            merged.append(f"{fol[drop].get('title') or drop} -> {keep}")
            for old, new in _merge_pair(keep, drop).items():
                remap[old] = new
        if merged:
            _save()
    if remap:
        _move_read_places(remap)
    if merged:
        invalidate_shelf_cache()
        _rescan_after_check()
        print(f"manga: merged duplicates {merged}", file=sys.stderr)
    return merged


def start_backfill_all() -> dict[str, Any]:
    """2026-11-22 (owner: "most mangas still have only the last 20 chapters"): get every missing chapter of every
    followed series. 2026-11-26 (owner: "make downloads faster by doing multiple things at once"): start up to
    _dl_series() series together; the same semaphore, rate limit and disk guards still apply."""
    if not _backfill["running"]:
        try:
            merge_duplicate_follows()   # outside _dl_lock: it takes _lock (never hold both)
        except Exception:  # noqa: BLE001 - a merge problem never blocks the backfill
            pass
    with _dl_lock:
        if _backfill["running"]:
            return dict(_backfill)
        ids = list(_st["following"])
        _backfill.update(running=True, series=len(ids), done=0, current="", stopped="", started=time.time())

    def run() -> None:
        try:
            # A bounded pool keeps the series limit: `_download_all` also takes `_dl_sem`,
            # so a manual "Get all" cannot give this sweep more workers than before.
            with ThreadPoolExecutor(max_workers=_dl_series(), thread_name_prefix="manga-backfill") as pool:
                futures: dict[Any, str] = {}
                for mid in ids:
                    if _low_disk():
                        with _dl_lock:
                            _backfill["stopped"] = "not enough free space (Windows D: keeps 10 GB) - free some space and press it again"
                        break
                    with _dl_lock:
                        _backfill["current"] = (_st["following"].get(mid) or {}).get("title") or mid
                    futures[pool.submit(_download_all, mid)] = mid
                for fut in as_completed(futures):
                    mid = futures[fut]
                    try:
                        fut.result()
                    except Exception as e:  # noqa: BLE001 - one series failing never stops the rest
                        with _dl_lock:
                            _dl_progress[mid] = {**(_dl_progress.get(mid) or {}), "error": str(e)[:200]}
                    with _dl_lock:
                        _backfill["done"] += 1
        finally:
            with _dl_lock:
                _backfill.update(running=False, current="")
    threading.Thread(target=run, name="manga-backfill-all", daemon=True).start()
    return dict(_backfill)


# --------------------------------------------------------------------------- periodic all-chapters catch-up
# Owner request 2026-11-27: "make the check for new chapters in the manga drive agent resets and keep working
# until every manga had all the chapters". The normal check deliberately only looks at the latest 20, so a
# series missed while the agent was off never caught up. This pass fetches the full feed in the background,
# persists its place in manga.json, and never writes the "New" shelf (only check_new() does that).
_CATCHUP_LOCK = threading.RLock()
_CATCHUP_BACKOFF = 60.0          # first retry after an outage
_CATCHUP_MAX_BACKOFF = 15 * 60.0
_CATCHUP_MAX_FAILS = 5           # cap the exponent, not the eventual retry: the pass is never abandoned
_CATCHUP_MAX_PASSES = 8          # a long run of new follows is resumed on the next periodic tick
_catchup_thread: threading.Thread | None = None
_catchup_fail_row: dict[str, int] = {"n": 0}   # series failing one after another (an outage, not one bad series)


def _normalize_catchup(raw: Any) -> dict[str, Any]:  # noqa: ANN401
    """Coerce any saved shape into a complete record; a corrupt field must not take manga offline."""
    out = _catchup_default()
    if not isinstance(raw, dict):
        return out
    for key in ("completed", "pending", "next"):
        value = raw.get(key)
        if isinstance(value, (list, tuple)):
            out[key] = list(dict.fromkeys(str(x) for x in value if str(x)))[:2000]
    for key in ("enabled", "done", "running"):
        out[key] = bool(raw.get(key)) if key in raw else out[key]
    for key in ("current", "last_error", "low_disk"):
        out[key] = str(raw.get(key) or "")[:300]
    for key in ("updated", "next_at"):
        try:
            out[key] = float(raw.get(key) or 0)
        except (TypeError, ValueError):
            pass
    try:
        out["fetched"] = max(0, int(raw.get("fetched") or 0))
    except (TypeError, ValueError):
        pass
    fails = raw.get("failures")
    if isinstance(fails, dict):
        try:
            out["failures"] = {str(k): max(0, min(_CATCHUP_MAX_FAILS, int(v or 0)))
                               for k, v in fails.items() if str(k)}
        except (TypeError, ValueError):
            out["failures"] = {}
    return out


def catchup_status() -> dict[str, Any]:
    """Observability only: never scans the disk or calls the source."""
    with _CATCHUP_LOCK:
        state = _normalize_catchup(_st.get("catchup"))
        state["worker"] = bool(_catchup_thread is not None and _catchup_thread.is_alive())
        return state


def _catchup_write(**changes: Any) -> dict[str, Any]:  # noqa: ANN401
    """Merge, normalize and persist a progress change under both relevant locks."""
    with _CATCHUP_LOCK:
        state = _normalize_catchup(_st.get("catchup"))
        state.update(changes)
        state["updated"] = time.time()
        state = _normalize_catchup(state)
        with _lock:
            _st["catchup"] = state
            _save()
        return dict(state)


def _catchup_order() -> list[str]:
    """Stable order: oldest followed series first, id as a tie-breaker."""
    with _lock:
        rows = list((_st.get("following") or {}).items())
    def key(item: tuple[str, Any]) -> tuple[float, str]:
        try:
            added = float((item[1] or {}).get("added") or 0)
        except (TypeError, ValueError, AttributeError):
            added = 0.0
        return added, str(item[0])
    return [mid for mid, _ in sorted(rows, key=key)]


def _catchup_series(mid: str) -> tuple[bool, str, int]:
    """Verify one series has every chapter on disk. Returns (ok, reason, downloaded). Uses the existing limits."""
    with _lock:
        entry = dict((_st.get("following") or {}).get(mid) or {})
    title = str(entry.get("title") or mid)
    have_ids = _saved_ids(entry, title)
    have_nums = _have_nums(entry, title)
    try:
        feed = chapters(mid, 0)   # 0 = every chapter, not just the latest 20
    except MangaNotFound:
        return True, "", 0        # a deleted series is nothing left to fetch
    except Exception as e:  # noqa: BLE001 - a source outage is a retry, never a crash
        return False, str(e)[:200], 0
    fetched = 0
    bad_in_row = 0   # 2026-12-18 (owner: "a bunch of mangas show only 20 chapters"): one chapter without pages
    skipped = 0      # used to stop the whole catch-up forever; now it is skipped and the series carries on
    for c in feed or []:
        if not isinstance(c, dict):
            continue
        cid = str(c.get("id") or "")
        num = str(c.get("chapter") or "")
        if not cid or cid.startswith("file:") or c.get("local"):
            continue             # local CBZ rows have no online chapter to fetch
        if source_of(cid) in manga_sources.BAD_ORDER and not (
                _low_disk() or _site_in_order(source_of(cid)) or _order_refs(mid, num)):
            continue             # the page order can't be checked now: nothing to save yet, and not an outage either
        if _row_language(c) not in ("", "en"):
            continue             # defense in depth: catch-up is English-only too
        key = _chapter_key(num) if num else ""
        if cid in have_ids or (key and key in have_nums):
            continue
        if _low_disk():
            return False, "not enough free space (Windows D: keeps 10 GB)", fetched
        try:
            with _dl_sem:            # many series are looked at together, only a few download at once
                download(mid, c, rescan=False)   # catch-up volumes are deliberately NOT added to "New"
        except _Unfollowed:
            return True, "", fetched
        except MangaNotFound:
            have_ids.add(cid)
            continue
        except Exception as e:  # noqa: BLE001
            bad_in_row += 1
            skipped += 1
            if bad_in_row >= SITE_DOWN_AFTER or skipped >= 25:   # the site itself is down: retry the series later
                return False, str(e)[:200], fetched
            print(f"manga catch-up: skipped {title} ch {num} ({str(e)[:120]})", file=sys.stderr)
            continue
        bad_in_row = 0
        fetched += 1
        have_ids.add(cid)
        if key:
            have_nums.add(key)
    # 2026-12-19: what the series' own site lacks comes from the other sites, like "Get every missing chapter"
    # (Frieren and Slime had nothing here although other sites have them).
    if not manga_sources.is_external(mid) and not _low_disk():
        with _lock:
            live = (_st.get("following") or {}).get(mid)
        if live is not None:
            try:
                wc = _look_up(mid, live, _catalog_source)
                if wc:
                    with _dl_sem:
                        fetched += _fill_from(mid, wc, have_nums)[0]
                with _dl_sem:
                    fetched += _fill_gaps(mid, have_nums)[0]
            except _Unfollowed:
                pass
            except Exception as e:  # noqa: BLE001 - the other sites are a bonus; the series' own pass is done
                print(f"manga catch-up: other sites for {title}: {str(e)[:120]}", file=sys.stderr)
            if _low_disk():
                return False, "not enough free space (Windows D: keeps 10 GB)", fetched
    if fetched:
        _rescan_added()
    return True, "", fetched


def _catchup_work() -> None:
    _tune_soon()
    pool = ThreadPoolExecutor(max_workers=_check_workers(), thread_name_prefix="manga-catchup")
    try:
        _catchup_run(pool)
    finally:
        pool.shutdown(wait=True, cancel_futures=True)   # series already started finish; the rest wait for the next pass


def _catchup_run(pool: ThreadPoolExecutor) -> None:
    """One bounded run. A pass is a stable list of series; new follows are appended to `next` for another pass."""
    passes = 0
    try:   # 2026-12-18: the same series followed twice is folded into one before anything is fetched
        learn_names()
        merge_duplicate_follows()
    except Exception as e:  # noqa: BLE001 - never blocks the catch-up
        print(f"manga: duplicate check failed ({e})", file=sys.stderr)
    while passes < _CATCHUP_MAX_PASSES:
        state = catchup_status()
        if state["low_disk"]:
            if _low_disk():
                _catchup_write(running=False)
                return
            _catchup_write(low_disk="", next_at=0.0, last_error="")
            state = catchup_status()
        if not settings()["enabled"] or time.time() < state["next_at"]:
            _catchup_write(running=False)
            return
        ids = _catchup_order()
        pending = [m for m in state["pending"] if m in ids]
        if not pending:
            pending = [m for m in state["next"] if m in ids] or [m for m in ids if m not in state["completed"]]
        if not pending:
            _catchup_write(done=True, running=False, current="", pending=[], next=[], low_disk="", last_error="")
            return
        passes += 1
        _catchup_write(running=True, done=False, current="", pending=pending, next=[], low_disk="",
                       last_error="", next_at=0.0)
        completed = list(catchup_status()["completed"])
        rest = list(pending)
        started = set(ids)
        ahead: dict[str, Any] = {}
        while rest:
            mid = rest[0]
            if not settings()["enabled"]:
                _catchup_write(pending=rest, current="", running=False, last_error="manga is disabled")
                return
            if _low_disk():
                reason = "not enough free space (Windows D: keeps 10 GB) - catch-up stopped; it resumes when there is space"
                _catchup_write(pending=rest, current="", running=False, low_disk=reason,
                               next_at=time.time() + _CATCHUP_BACKOFF, last_error="")
                return
            # 2026-12-22 (owner): the next few series are looked at together. This thread alone keeps the books and
            # takes the results in queue order, so pausing, retrying and resuming work exactly as before.
            for m in rest[:_check_workers()]:
                if m not in ahead:
                    ahead[m] = pool.submit(_catchup_series, m)
            _catchup_write(current=mid, pending=rest[1:])
            ok, err, got = ahead.pop(mid).result()
            fetched_total = catchup_status()["fetched"] + got
            if not ok:
                fails = dict(catchup_status()["failures"])
                n = min(_CATCHUP_MAX_FAILS, int(fails.get(mid, 0)) + 1)
                fails[mid] = n
                # 2026-12-18: one broken series no longer blocks every series behind it. It goes to the back of
                # the queue (or, after 5 tries, waits for the next pass); only several failures in a row - the
                # sites or the internet are down - pause the whole pass with a backoff.
                rest.pop(0)
                if n < _CATCHUP_MAX_FAILS:
                    rest.append(mid)
                failed_row = _catchup_fail_row["n"] + 1
                _catchup_fail_row["n"] = failed_row
                if failed_row >= 3 or not rest:
                    _catchup_fail_row["n"] = 0
                    backoff = min(_CATCHUP_MAX_BACKOFF, _CATCHUP_BACKOFF * (2 ** (n - 1)))
                    # an empty pending list makes the next pass take every series not completed yet (this one
                    # included, at its place), so one broken series can never become the whole queue
                    _catchup_write(pending=rest, current="", running=False, failures=fails, last_error=err,
                                   fetched=fetched_total, next_at=time.time() + backoff)
                    return
                _catchup_write(pending=rest, current="", failures=fails, last_error=err, fetched=fetched_total)
                continue
            _catchup_fail_row["n"] = 0
            fails = dict(catchup_status()["failures"])
            fails.pop(mid, None)
            completed.append(mid)
            rest.pop(0)
            _catchup_write(completed=completed, pending=rest, current="", failures=fails, last_error="",
                           fetched=fetched_total)
        with _lock:
            now_ids = _catchup_order()
        extra = [m for m in now_ids if m not in started and m not in completed]
        if extra:
            _catchup_write(next=extra, done=False, running=False, pending=[], current="")
            continue
        _catchup_write(done=True, running=False, pending=[], next=[], current="", low_disk="", last_error="")
        return


def start_catchup(reason: str = "", force: bool = False) -> dict[str, Any]:
    """Start/continue the single background catch-up worker; safe to call from every periodic tick.

    `force` is for the phone's explicit Check now: it clears a previous backoff window but never starts a
    second worker. The periodic loop still calls this without force, so an outage cannot spin.
    """
    global _catchup_thread
    with _CATCHUP_LOCK:
        if _catchup_thread is not None and _catchup_thread.is_alive():
            return catchup_status()
        state = _normalize_catchup(_st.get("catchup"))
        if force and (state["next_at"] or state["low_disk"]):
            state["next_at"] = 0.0
            state["low_disk"] = ""
            with _lock:
                _st["catchup"] = state
                _save()
        if not settings()["enabled"] or time.time() < state["next_at"]:
            return catchup_status()

        def run() -> None:
            global _catchup_thread
            try:
                _catchup_work()
            except Exception as e:  # noqa: BLE001 - the loop will try again after the next check
                _catchup_write(running=False, last_error=str(e)[:200], next_at=time.time() + _CATCHUP_BACKOFF)
            finally:
                with _CATCHUP_LOCK:
                    _catchup_thread = None

        _catchup_thread = threading.Thread(target=run, name=f"manga-catchup-{reason[:8] or 'tick'}", daemon=True)
        _catchup_thread.start()
        return catchup_status()


def _reset_catchup_for_manual() -> bool:
    """Make an explicit all-series check start over from chapter 1 of every followed manga (owner 2026-11-28).

    The periodic catch-up remembers completed series so it can resume cheaply. A manual "get every missing
    chapter" must NOT use that memory: a series can be marked done while an old chapter was missing from the
    feed, and later appear. Only reset when no catch-up worker is mid-pass; a running worker keeps its state.
    """
    global _catchup_thread
    with _CATCHUP_LOCK:
        if _catchup_thread is not None and _catchup_thread.is_alive():
            return False
        state = _normalize_catchup(_st.get("catchup"))
        state.update(completed=[], pending=[], next=[], failures={}, low_disk="", next_at=0.0,
                     done=False, running=False, current="", last_error="")
        with _lock:
            _st["catchup"] = state
            _save()
        return True


def _manual_full_check() -> dict[str, Any]:
    """The phone's Check now for all series rechecks EVERY followed manga from its oldest chapter.

    It waits on a background job (never the HTTP request) and reports the finished/pass state so the existing
    /v1/manga/check/{job} polling API stays unchanged. Unlike the periodic catch-up it clears the completed
    list first, so old chapters that appeared later are still fetched.
    """
    before = catchup_status()["fetched"]      # counts every pass ever made; the answer is about this one
    _reset_catchup_for_manual()

    def result(state: dict[str, Any], error: str = "") -> dict[str, Any]:
        return {"checked": len(state["completed"]), "new": max(0, state["fetched"] - before),
                "error": error or state["last_error"] or state["low_disk"]}

    state = start_catchup("manual", force=True)
    deadline = time.time() + 20 * 60.0
    while state.get("worker"):
        if time.time() >= deadline:
            return result(state, "the full check is still running on the computer")
        time.sleep(1.0)
        state = catchup_status()
    return result(catchup_status())


def start_download_all(manga_id: str, reason: str = "all") -> dict[str, Any]:
    """Backfill every chapter for ONE followed series in the background (the per-series Get all button)."""
    mid = str(manga_id or "")
    if mid not in _st["following"]:
        raise MangaError("follow this series first")
    with _dl_lock:
        already = mid in _dl_active
    if already:
        return {"started": False, "mid": mid, "already_running": True}
    threading.Thread(target=_download_all, args=(mid,), name=f"manga-{reason}-{mid[:8]}", daemon=True).start()
    return {"started": True, "mid": mid}


def follow(manga_id: str, title: str = "", cover: str = "") -> dict[str, Any]:
    mid = str(manga_id or "")
    external = manga_sources.is_external(mid)
    if not external and not re.fullmatch(r"[0-9a-fA-F-]{36}", mid):
        raise MangaError("pick a series from the results first")
    with _lock:
        if mid in _st["following"]:
            return _state_one(mid)
        # 2026-12-18 (owner: "a bunch of duplicate mangas"): the same series from another site or under another name
        # is already here - open that one instead of following it twice.
        key = _dup_key(title)
        for m, e in _st["following"].items():
            if mid in (e.get("aka") or []) or (external and e.get("mdx") is None and e.get("fill_source") == mid) or (
                    not (_is_md(m) and _is_md(mid)) and (e.get("mdx") == mid or (key and key in {
                        _dup_key(n) for n in (e.get("title"), e.get("title_en"), *(e.get("aka") or []),
                                              *(e.get("names") or []))}))):
                return _state_one(m)
        # Owner request 2026-11-21: new follows start as "To read" (quiet). The phone switches a series to
        # "Reading" when you actually open a chapter; only Reading series raise new-chapter notifications.
        entry = {"title": _safe(title) or mid, "cover": str(cover)[:500],
                 "added": time.time(), "chapters": [], "files": {}, "status": "to_read"}
        if external:
            entry["source"] = mid.split(":", 1)[0]
        _st["following"][mid] = entry
        _save()
    # Save the artwork beside the chapters so the Books library shows the same cover as the Manga page.
    # A cover failure never stops the follow: the chapters still download and the title card is the fallback.
    try:
        if not external:   # external cover hosts are not MangaDex upload hosts; keep the URL in the row only
            fetch_cover(mid, cover, _safe(title) or mid)
    except (MangaError, OSError):
        pass
    # Owner request 2026-11-21: download EVERY chapter, not just the first 30. The worker runs in the
    # background so following a long series returns to the phone at once (no 2-minute request timeout),
    # and progress is reported through /v1/manga. Only genuinely new chapters go in the "New" list.
    start_download_all(mid, "all")
    _bump_hub()
    return _state_one(mid)


def import_list(entries: list[str]) -> dict[str, Any]:
    """Follow a list of MangaDex series from titles, links or UUIDs. Returns what worked and what did not."""
    imported: list[dict[str, Any]] = []
    failed: list[dict[str, str]] = []
    for raw in entries:
        text = re.sub(r"\s+", " ", str(raw or "")).strip()[:200]
        if not text:
            continue
        mid = ""
        # An external `source:id`, a full Weeb Central URL, a full MangaDex URL, or a bare UUID.
        if manga_sources.is_external(text):
            mid = text
        else:
            m = re.search(r"weebcentral\.com/series/([0-9A-Z]+)", text)
            if m:
                mid = manga_sources.make_id("weebcentral", m.group(1))
            else:
                m = re.search(r"([0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12})", text)
                if m:
                    mid = m.group(1)
        title, cover = "", ""
        try:
            if mid and manga_sources.is_external(mid):
                info = manga_sources.details(mid)
                title, cover = info.get("title", ""), info.get("cover", "")
            elif mid:
                data = _get("/manga/" + mid, {"includes[]": ["cover_art"]})
                obj = (data.get("data") if isinstance(data.get("data"), dict) else data) or {}
                if not obj.get("id"):
                    raise MangaError("series not found on MangaDex")
                title, cover = _title(obj), _cover(obj)
            else:
                hits = search(text, 1)
                if not hits:
                    raise MangaError("no matching series on MangaDex")
                hit = hits[0]
                mid, title, cover = hit["id"], hit["title"], hit.get("cover", "")
            out = follow(mid, title, cover)
            imported.append(out)
        except (MangaError, OSError, ValueError) as e:
            failed.append({"entry": text, "error": str(e)[:160]})
    return {"imported": imported, "failed": failed, "total": len(imported)}


def set_status(manga_id: str, status: str) -> dict[str, Any]:
    """Owner request 2026-11-21: tag a series Reading (notify on new chapters) or To read (quiet).

    Missing status on older entries reads as "to_read" so existing follows stay quiet until the phone
    migrates them using its local read history.
    """
    value = str(status or "").strip().lower().replace(" ", "_")
    # "read" is the owner's manual long-storage tag: hidden from the main Manga shelf, quiet, and kept in
    # its own Read sub-menu so a finished series stops cluttering the page.
    if value not in ("reading", "to_read", "read"):
        raise MangaError("status must be reading, to_read or read")
    mid = str(manga_id or "")
    with _lock:
        entry = _st["following"].get(mid)
        if entry is None:
            raise MangaError("that series is not followed")
        entry["status"] = value
        _save()
    return _state_one(mid)


def set_status_many(updates: dict[str, str]) -> dict[str, Any]:
    """Apply the phone's one-time smart-status migration in a single state write.

    Old follows have no `status`; the phone reads its local read history once and sends the whole map. Only
    untagged follows are touched, so this can never overwrite a status the owner chose later.
    """
    changed = 0
    with _lock:
        for mid, value in updates.items():
            v = str(value or "").strip().lower().replace(" ", "_")
            if v not in ("reading", "to_read", "read"):
                continue
            entry = _st["following"].get(str(mid))
            if entry is None or str(entry.get("status") or "").strip():
                continue
            entry["status"] = v
            changed += 1
        if changed:
            _save()          # one 500 KB rewrite instead of one per series
    return {"changed": changed, "following": following()}


def unfollow(manga_id: str) -> dict[str, Any]:
    """Stop following but keep the downloaded chapters (they stay in Books)."""
    with _lock:
        _st["following"].pop(str(manga_id), None)
        _save()
    return {"following": following()}


def remove(manga_id: str, delete_files: bool = True) -> dict[str, Any]:
    """Remove a series completely: stop following, delete its saved chapters and artwork, rescan Books."""
    mid = str(manga_id or "")
    with _lock:
        entry = _st["following"].pop(mid, None)
        for key in [k for k in _st["recent"] if k == mid or k.startswith(mid + ":")]:
            _st["recent"].pop(key, None)
        _save()
    title = str((entry or {}).get("title") or mid)
    deleted = 0
    if delete_files and entry:
        folder = directory() / _safe(title)
        names = {str(f.get("name") or "") for f in (entry.get("files") or {}).values() if f.get("name")}
        for name in names:
            p = folder / Path(name).name
            if p.is_file():
                p.unlink(missing_ok=True)
                deleted += 1
        for name in ("cover.jpg", "cover.png", "folder.jpg", "folder.png", "cover.part"):
            p = folder / name
            if p.is_file():
                p.unlink(missing_ok=True)
        if folder.is_dir():
            try:
                folder.rmdir()
            except OSError:  # only remove an empty folder; never touch anything the owner put there
                pass
    _rescan()
    return {"following": following(), "deleted": deleted, "title": title}


_COUNT_CACHE: dict[str, tuple[int, set[str]]] = {}


def saved_count(entry: dict[str, Any]) -> int:
    """Chapters that can be read now: files in the series folder plus chapters a phone holds, each number once.

    2026-12-19 (owner: "it says there are a bunch of downloaded chapters but then says there isn't anything"): the count
    was the list of everything ever downloaded, also for files lost in the move. File names only: no stat, no zip."""
    folder = directory() / _safe(entry.get("title") or "")
    try:
        stamp = folder.stat().st_mtime_ns
        hit = _COUNT_CACHE.get(str(folder))
        if hit and hit[0] == stamp:
            keys = hit[1]
        else:
            keys = set()
            for name in os.listdir(folder):
                if name.endswith(".cbz"):
                    m = _CHAPTER_NO.search(name[:-4])
                    keys.add(_chapter_key(m.group(1)) if m else "file:" + name)
            _COUNT_CACHE[str(folder)] = (stamp, keys)
    except OSError:
        keys = set()
    return len(keys | {_chapter_key(n) for n in phone_nums(entry)})


def _state_one(mid: str) -> dict[str, Any]:
    e = _st["following"].get(mid) or {}
    return {"id": mid, "title": e.get("title", ""), "title_en": e.get("title_en", ""), "cover": e.get("cover", ""),
            "source": e.get("source", "mangadex"), "aka": list(e.get("aka") or []),
            "added": e.get("added", 0), "chapters": saved_count(e) if e.get("title") else 0,
            # "" = not set yet; the phone migrates these using local read history.
            "status": e.get("status", "")}


def following() -> list[dict[str, Any]]:
    with _lock:
        return [_state_one(k) for k in sorted(_st["following"], key=lambda x: -_st["following"][x].get("added", 0))]


# --------------------------------------------------------------------------- liked / want to read
# Owner 2026-11-29: a place to save series they like or want to read WITHOUT downloading them.
# These rows never enter `following`, never call a chapter feed, and never write to Books/Manga.
_LIKE_STATUSES = ("liked", "want")


def like_add(body: dict[str, Any]) -> dict[str, Any]:
    """Save a series to the server's liked/want-to-read shelf. No download, no follow, no network call."""
    mid = str(body.get("id") or "").strip()[:240]
    # Search rows from other catalogs already carry a namespaced id (source:sid). Keep that key intact so a
    # saved Weeb Central / MangaKatana series can never be mistaken for a MangaDex id on the shelf.
    part = manga_sources.split_id(mid)
    if part:
        source, sid = part
    else:
        source = str(body.get("source") or "mangadex").strip().lower()[:40] or "mangadex"
        sid = mid
    title = str(body.get("title") or "").strip()[:300]
    if not sid or not title:
        raise MangaError("pick a series to save (title and id are needed)")
    status = str(body.get("status") or "liked").strip().lower()
    if status not in _LIKE_STATUSES:
        raise MangaError("status must be liked or want")
    key = f"{source}:{sid}"
    entry = {"id": sid, "source": source, "title": title,
             "cover": str(body.get("cover") or "")[:500],
             "url": str(body.get("url") or "")[:500],
             "status": status, "note": str(body.get("note") or "")[:500],
             "added": int(time.time())}
    with _lock:
        old = _st["likes"].get(key) or {}
        if old:
            # A second tap keeps the original save time and any note the owner wrote by hand.
            entry["added"] = old.get("added", entry["added"])
            entry["note"] = str(body.get("note") or old.get("note") or "")[:500]
        _st["likes"][key] = entry
        _save()
        return dict(entry, key=key)


def likes() -> list[dict[str, Any]]:
    with _lock:
        rows = [dict(v, key=k) for k, v in _st["likes"].items()
                if isinstance(v, dict) and v.get("title")]
    return sorted(rows, key=lambda x: -float(x.get("added") or 0))


def like_remove(key: str) -> dict[str, Any]:
    with _lock:
        existed = _st["likes"].pop(str(key), None) is not None
        if existed:
            _save()
    return {"ok": True, "removed": existed}


def like_status(key: str, status: str) -> dict[str, Any]:
    s = str(status).strip().lower()
    if s not in _LIKE_STATUSES:
        raise MangaError("status must be liked or want")
    with _lock:
        entry = _st["likes"].get(str(key))
        if not entry:
            raise MangaError("that series is not in your saved list")
        entry["status"] = s
        _save()
        return dict(entry, key=key)


def invalidate_shelf_cache() -> None:
    """A download/remove/check changed the Manga shelf: make the next open rebuild it."""
    global _SHELF_CACHE
    with _SHELF_LOCK:
        _SHELF_CACHE = (0.0, {})


def _downloaded_now() -> dict[str, Any]:
    root = directory()
    with _lock:
        by_title = {_safe(e.get("title") or ""): k for k, e in _st["following"].items()}
        following = {k: dict(v) for k, v in _st["following"].items()}
    rows: list[dict[str, Any]] = []
    try:
        folders = sorted((p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")),
                         key=lambda p: p.name.lower())
    except OSError:
        folders = []
    langs = _record_langs()
    for folder in folders:
        ch = disk_chapters(folder.name, langs.get(folder.name, {}))
        if not ch:
            continue  # cover.part / empty folders are not a downloaded manga
        mid = by_title.get(folder.name, "")
        entry = following.get(mid) or {}
        rows.append({"id": mid or folder.name, "mid": mid, "title": folder.name, "title_en": entry.get("title_en", ""),
                     "cover": entry.get("cover", ""), "chapters": len(ch),
                     "added": entry.get("added", 0), "following": bool(mid),
                     "status": entry.get("status", ""), "aka": list(entry.get("aka") or []),
                     "items": ch})
    return {"series": rows, "count": len(rows)}


def downloaded() -> dict[str, Any]:
    """All downloaded series, one row per book, with its chapters - from disk, not just manga.json.

    This is what the phone's Manga tab shows as a grid/list of tiles. A series that is no longer followed
    still appears here as long as its CBZ files are on the computer. API-10: a 30 s cache with
    stale-while-revalidate, so repeated shelf opens do not restat every series on the USB disk.
    """
    global _SHELF_CACHE, _SHELF_REFRESHING
    now = time.time()
    with _SHELF_LOCK:
        at, view = _SHELF_CACHE
        if view and now - at < 30:
            return view
        stale = view or None
        if stale and _SHELF_REFRESHING:
            return stale
        if stale:
            _SHELF_REFRESHING = True

    if not stale:
        # 2026-12-19: one scan for everybody. After a restart every waiting request walked all ~9,000 files itself, side by
        # side (15 of them took 200-290 s on a busy machine).
        with _SHELF_COLD:
            with _SHELF_LOCK:
                at, view = _SHELF_CACHE
            if view and at >= now:
                return view
            view = _downloaded_now()
            with _SHELF_LOCK:
                _SHELF_CACHE = (time.time(), view)
            return view

    def refresh() -> None:
        global _SHELF_CACHE, _SHELF_REFRESHING
        try:
            fresh = _downloaded_now()
            with _SHELF_LOCK:
                _SHELF_CACHE = (time.time(), fresh)
        except Exception:  # noqa: BLE001 - the previous shelf stays usable; a later open retries
            pass
        finally:
            with _SHELF_LOCK:
                _SHELF_REFRESHING = False

    threading.Thread(target=refresh, name="manga-shelf", daemon=True).start()
    return stale


def _latest_feed(mid: str, entry: dict[str, Any], limit: int = 20) -> list[dict[str, Any]]:
    """The newest chapters in the same order whole-series downloads use: Weeb Central first, then MangaDex.

    2026-12-02 (X4a): the regular new-chapter check used to look only at MangaDex, which has no English feed for
    several licensed series (Genius Prince: 0 rows), so new Weeb Central chapters were never noticed.
    """
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def take(rows: list[dict[str, Any]]) -> None:
        for c in rows:
            cid = str(c.get("id") or "")
            num = _chapter_key(c.get("chapter"))
            if not cid or not num or cid in seen or _row_language(c) not in ("", "en"):
                continue
            seen.add(cid)
            out.append(c)

    src = _look_up(mid, entry, _catalog_source)
    if src:
        try:
            rows = [c for c in manga_sources.chapters(src, 0) if _row_language(c) in ("", "en")]
            rows.sort(key=lambda c: float(c["chapter"]) if re.fullmatch(r"\d+(\.\d+)?", str(c.get("chapter") or ""))
                      else -1.0, reverse=True)
            take(rows[:limit])
        except Exception:  # noqa: BLE001 - one catalog down: MangaDex still gets its turn below
            pass
    if len(out) < limit:
        try:
            take(list(chapters(mid, limit - len(out))))
        except (MangaError, OSError, manga_sources.SourceError):
            pass
    return out[:limit]


# ------------------------------------------------------------------------------------- phone relay (2026-12-13)
# Owner: "make the server use the phone like an external storage unit ... and look for new chapters". A series on relay
# keeps being followed and checked here; once the phone holds a chapter (same size), the server's CBZ is deleted and its
# number is remembered in entry["on_phone"], which every "what do we have" check above counts - so it is never fetched again.

def phone_nums(entry: dict[str, Any]) -> set[str]:
    """Chapter numbers of this series held on a phone: the relay log, plus (2026-12-14, phone as external storage) the
    phones' reported inventories - by the server's chapter iid, or by series name - so a check never fetches again what
    the phone already has."""
    nums = {str(n) for n in (entry.get("on_phone") or []) if str(n)}
    try:
        import phone_storage
        ids, by_series = phone_storage.held_manga()
        for f in (entry.get("files") or {}).values():
            if isinstance(f, dict) and str(f.get("iid") or "") in ids:
                n = phone_storage.chapter_num(f.get("name"))
                if n:
                    nums.add(n)
        for t in (entry.get("title"), entry.get("title_en"), *(entry.get("aka") or [])):
            nums |= by_series.get(phone_storage._norm(t), set()) if t else set()
    except Exception:  # noqa: BLE001 - phone inventory is a bonus, never a reason for a check to fail
        pass
    return nums


def relay_series() -> list[dict[str, Any]]:
    with _lock:
        every = _relay_all()
        return [{"mid": mid, "title": e.get("title", mid), "on_phone": len(e.get("on_phone") or [])}
                for mid, e in _st["following"].items() if e.get("relay") or every]


def _relay_all() -> bool:
    """2026-12-13: the "all manga" phone-storage switch (phone_storage.relay_all)."""
    try:
        import phone_storage
        return phone_storage.relay_all("manga")
    except Exception:  # noqa: BLE001
        return False


def set_relay(manga_id: str, on: bool) -> dict[str, Any]:
    with _lock:
        entry = _st["following"].get(manga_id)
        if entry is None:
            raise MangaError("follow this series first")
        entry["relay"] = bool(on)
        _save()
        return {"mid": manga_id, "relay": bool(on), "title": entry.get("title", manga_id)}


def relay_done(manga_id: str, iid: str, size: int) -> dict[str, Any]:
    """The phone has a complete copy of chapter [iid]: delete the server's CBZ if every check passes."""
    with _lock:
        entry = dict(_st["following"].get(manga_id) or {})
    if not entry.get("relay") and not _relay_all():
        raise MangaError("relay is off for that series")
    row = next((d for d in disk_chapters(str(entry.get("title") or manga_id)) if d.get("iid") == iid), None)
    if row is None:
        raise MangaError("the server no longer has that chapter")
    if int(size or 0) != int(row.get("size") or -1):
        raise MangaError(f"the phone's copy is not complete ({size} of {row.get('size')} bytes)")
    root = directory()
    f = root / str(row["path"])
    try:
        f.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        raise MangaError("that file is outside the manga folder") from None
    if f.suffix.lower() != ".cbz" or not f.is_file():
        raise MangaError("not a chapter file")
    with _lock:
        live = _st["following"].get(manga_id)
        if live is not None and row.get("chapter"):
            have = list(live.get("on_phone") or [])
            if str(row["chapter"]) not in have:
                have.append(str(row["chapter"]))
            live["on_phone"] = have
            _save()
    f.unlink()
    invalidate_disk_cache()
    invalidate_shelf_cache()
    return {"ok": True, "freed": int(size), "chapter": row.get("chapter")}


def _check_one_series(mid: str, now: float) -> int:
    """Check one followed series for new chapters and download any. Returns how many were saved. All errors are
    kept inside (the banner is set, nothing is raised) so this is safe to run in a thread pool over many series."""
    entry = _st["following"].get(mid)
    if not entry:
        return 0
    try:
        feed = _latest_feed(mid, entry, 20)
    except MangaNotFound:
        return 0                       # a deleted series/chapter is not a source outage
    except (MangaError, OSError) as e:
        with _lock:
            _st["last_error"] = f"{entry.get('title', mid)}: {str(e)[:160]}"
            _save()
        return 0
    # The same chapter often has several MangaDex ids. Match by number against the files we already
    # own, exactly like the first import does, so one CBZ never produces two "New chapter" warnings.
    have_ids = set(entry.get("chapters") or [])
    have_nums = _have_nums(entry, entry.get("title") or mid)
    new, failed_in_row = 0, 0
    for c in feed:
        cid = str(c.get("id") or "")
        num = str(c.get("chapter") or "")
        if not cid or cid.startswith("file:") or c.get("local") or cid in have_ids:
            continue
        if _row_language(c) not in ("", "en"):
            continue             # defense in depth: a new-chapter check never grabs another language
        key = _chapter_key(num) if num else ""
        if key and key in have_nums:
            continue
        if source_of(cid) in manga_sources.BAD_ORDER and not (_site_in_order(source_of(cid)) or _order_refs(mid, num)):
            continue             # the page order can't be checked now: looked at again at a later check
        try:
            with _dl_sem:        # downloads stay bounded even when many series are checked at once
                got = download(mid, c, rescan=False)
            new += 1
            failed_in_row = 0
            have_ids.add(cid)
            if key:
                have_nums.add(key)
            with _lock:
                _st["recent"][_recent_key(mid, num)] = {"title": entry.get("title", "Manga"),
                                                        "chapter": num, "name": c.get("title") or got["name"],
                                                        "iid": got["iid"], "mid": mid, "chapter_id": cid,
                                                        "at": now, "notify": False,
                                                        "published": str(c.get("date") or "")}
                _save()
        except _Unfollowed:
            break
        except MangaNotFound:
            continue                   # deleted upstream: skip this one, keep checking the rest
        except (MangaError, OSError) as e:
            with _lock:
                _st["last_error"] = f"{entry.get('title', mid)}: {str(e)[:160]}"
                _save()
            failed_in_row += 1
            if failed_in_row >= SITE_DOWN_AFTER:
                break
    return new


def _check_safely(mid: str, now: float) -> int:
    """One series' surprise must not end the check of all the others."""
    try:
        return _check_one_series(mid, now)
    except Exception as e:  # noqa: BLE001
        print(f"manga check: {mid}: {str(e)[:160]}", file=sys.stderr)
        return 0


def check_new(manga_id: str = "") -> dict[str, Any]:
    """Look for chapters we haven't downloaded. New ones are saved and listed on the Manga page (no alert).

    2026-12-22 (owner): the per-series checks run in parallel (a pool sized by _check_workers()), so a full sweep
    of every followed series no longer waits on each feed one after another. Downloads inside stay bounded by _dl_sem."""
    if not settings()["enabled"]:
        return {"checked": 0, "new": 0}
    ids = [manga_id] if manga_id else list(_st["following"])
    # A new-chapter check must always see the real feed, never the short-lived shelf cache.
    for k in [k for k in list(_FEED_CACHE) if not manga_id or k[0] == manga_id]:
        _FEED_CACHE.pop(k, None)
    now = time.time()
    with _lock:
        _st["last_error"] = ""            # clears an old outage banner; this check sets it again if a site is out
    if len(ids) <= 1:
        new = sum(_check_one_series(m, now) for m in ids)
    else:
        workers = max(1, min(_check_workers(), len(ids)))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="manga-chknew") as pool:
            new = sum(pool.map(lambda m: _check_safely(m, now), ids))
    if new:
        _rescan_after_check()  # new chapters are readable immediately from the Manga tab
    with _lock:
        cut = now - RECENT_FOR
        _st["recent"] = {k: v for k, v in _st["recent"].items() if v.get("at", 0) > cut}
        _st["last_check"] = now
        _save()
    return {"checked": len(ids), "new": new}


# A check of every followed series can take minutes on the slow disk. Keep it off the HTTP request, let only
# one check per scope run, and cap how many checks can be in flight so a manual button cannot starve the agent.
_CHECK_LOCK = threading.RLock()   # start_check reads a job view while already holding it
_CHECK_JOBS: dict[str, dict[str, Any]] = {}
_CHECK_SCOPE: dict[str, str] = {}          # scope "" (all) or one manga id -> current job id
_CHECK_TTL = 10 * 60.0
_CHECK_CONCURRENCY = 2
_check_sem = threading.Semaphore(_CHECK_CONCURRENCY)


def _check_view(job: dict[str, Any]) -> dict[str, Any]:
    with _CHECK_LOCK:
        return dict(job)


def check_status(jid: str) -> dict[str, Any] | None:
    """Small poll response: never scans the library or waits on MangaDex."""
    job = _CHECK_JOBS.get(str(jid or ""))
    return _check_view(job) if job else None


def _bump_hub() -> None:
    try:
        from host_monitor import hub
        import asyncio
        loop = getattr(hub, "loop", None)
        if loop is not None and loop.is_running():
            asyncio.run_coroutine_threadsafe(hub.bump(True), loop)
    except Exception:  # noqa: BLE001 - a missed bump only delays the next sync tick
        pass


def _run_check_job(jid: str, scope: str) -> None:
    with _CHECK_LOCK:
        job = _CHECK_JOBS.get(jid)
        if job is None:
            return
        job["started"] = time.time()
    try:
        with _check_sem:
            out = _manual_full_check() if not scope else check_new(scope)
        with _CHECK_LOCK:
            job.update(checked=int(out.get("checked") or 0), new=int(out.get("new") or 0),
                       error=str(out.get("error") or "")[:200])
        if job["new"]:
            _bump_hub()
    except Exception as e:  # noqa: BLE001 - a failed check must not take down the worker or the agent
        with _CHECK_LOCK:
            job["error"] = str(e)[:200]
    finally:
        with _CHECK_LOCK:
            job["running"] = False
            job["done"] = True
            job["finished"] = time.time()
            job["ms"] = max(0, int((job["finished"] - job.get("started", job["finished"])) * 1000))
            if _CHECK_SCOPE.get(scope) == jid:
                _CHECK_SCOPE.pop(scope, None)


def start_check(manga_id: str = "") -> dict[str, Any]:
    """Start (or join) a background new-chapter check. Returns immediately with a job id to poll."""
    scope = str(manga_id or "")
    now = time.time()
    with _CHECK_LOCK:
        for old in [k for k, j in _CHECK_JOBS.items()
                    if not j.get("running") and now - float(j.get("finished", 0)) > _CHECK_TTL]:
            _CHECK_JOBS.pop(old, None)
            for key, jid in list(_CHECK_SCOPE.items()):
                if jid == old:
                    _CHECK_SCOPE.pop(key, None)
        active = _CHECK_JOBS.get(_CHECK_SCOPE.get(scope, ""))
        if active is None and not scope:
            active = next((j for j in _CHECK_JOBS.values() if j.get("running")), None)
        if active is not None and active.get("running"):
            return {**_check_view(active), "already_running": True}
        jid = secrets.token_hex(6)
        job = {"job": jid, "scope": scope, "running": True, "done": False, "checked": 0, "new": 0,
               "error": "", "started": 0.0, "finished": 0.0, "ms": 0}
        _CHECK_JOBS[jid] = job
        _CHECK_SCOPE[scope] = jid
        view = dict(job)
    threading.Thread(target=_run_check_job, args=(jid, scope), name=f"manga-check-{scope[:8] or 'all'}", daemon=True).start()
    return view


def alerts() -> list[dict[str, Any]]:
    """Owner request: no 'New chapter' phone warnings at all.

    Arrivals stay on the Manga page's own "New" shelf (recent()); they are never pushed into /v1/sync.
    This used to fire for series tagged Reading, and two MangaDex ids for one chapter produced two warnings.
    Keeping the source registered but empty also means an old phone never gets those alerts again.
    """
    return []


def recent() -> list[dict[str, Any]]:
    with _lock:
        return [{"id": k, **v} for k, v in sorted(_st["recent"].items(), key=lambda kv: -kv[1].get("at", 0))[:30]]


def save_settings(body: dict[str, Any]) -> dict[str, Any]:
    import server_app
    from server_config import set_config_table_value

    mapped = {}
    for key in ("enabled", "api", "language", "check_minutes", "initial_chapters", "data_saver", "directory", "mature"):
        if key in body:
            mapped[key] = body[key]
    if "api" in mapped:
        api = str(mapped["api"]).strip().rstrip("/")
        if not api.startswith("https://"):
            raise MangaError("the manga source must be an https:// address")
        mapped["api"] = api
    if "language" in mapped and str(mapped["language"]).strip().lower() != "en":
        raise MangaError("Manga downloads are English-only")
    if "language" in mapped:
        mapped["language"] = "en"
    if "mature" in mapped:
        mapped["mature"] = bool(mapped["mature"])
    if "initial_chapters" in mapped:
        # 0 / "all" = every chapter; anything else is a positive cap.
        mapped["initial_chapters"] = _initial_chapters(mapped["initial_chapters"])
    for k, v in mapped.items():
        set_config_table_value("manga", k, v)
    server_app.CFG.setdefault("manga", {}).update(mapped)
    return settings()


def register_alerts() -> None:
    from server_app import ALERT_SOURCES
    if alerts not in ALERT_SOURCES:
        ALERT_SOURCES.append(alerts)


def _health_loop() -> None:
    time.sleep(30)
    while True:
        try:
            changed = check_sources()
            if changed["down"] or changed["up"]:
                print(f"manga sources: down {changed['down']}, up again {changed['up']}", file=sys.stderr)
                start_catchup("source change", force=True)
                _bump_hub()
        except Exception as e:  # noqa: BLE001 - never stops the watch
            print(f"manga sources: {e}", file=sys.stderr)
        time.sleep(SOURCE_DOWN_AFTER + 5)


def _loop() -> None:
    time.sleep(90)   # let the server finish starting before the first background check
    try:
        start_catchup("startup")   # resume an unfinished pass from manga.json after an agent reset
    except Exception as e:  # noqa: BLE001 - a corrupt progress record must never stop new-chapter checks
        print(f"manga catch-up: {e}", file=sys.stderr)
    while True:
        try:
            check_new()
        except Exception as e:  # noqa: BLE001 - a source outage must never kill the loop
            print(f"manga: {e}", file=sys.stderr)
        finally:
            # A normal check only sees the latest 20. Let it drive the full catch-up so new follows and
            # partially finished passes are picked up without anyone pressing Backfill again.
            try:
                start_catchup("check")
            except Exception as e:  # noqa: BLE001
                print(f"manga catch-up: {e}", file=sys.stderr)
        time.sleep(max(15, settings()["check_minutes"]) * 60)


register_alerts()
if os.environ.get("HOMELAB_FILES_INDEX", "1") != "0":
    _migrate_recent()   # skip in offline tests, which point STATE somewhere else after importing
    threading.Thread(target=_loop, name="manga-checker", daemon=True).start()
    threading.Thread(target=_health_loop, name="manga-sources", daemon=True).start()



# --------------------------------------------------------------------------- 2026-11-23 maintenance (owner request)
_maint: dict[str, Any] = {"state": "idle", "done": 0, "total": 0, "upgraded": 0, "removed": 0, "errors": 0, "current": ""}


def maintenance_status() -> dict[str, Any]:
    return dict(_maint)


def _first_width(path: Path) -> int:
    """Width of the first page of a CBZ (0 = unreadable)."""
    try:
        from PIL import Image
        with zipfile.ZipFile(path) as z:
            names = sorted(n for n in z.namelist() if n.lower().endswith((".jpg", ".jpeg", ".png", ".webp")))
            if not names:
                return 0
            with z.open(names[0]) as f:
                return Image.open(f).size[0]
    except Exception:  # noqa: BLE001
        return 0


def _rebuild(path: Path, urls: list[str]) -> None:
    """Replace a saved chapter with freshly downloaded pages, keeping its name; the old file stays until the new one
    is complete."""
    tmp = path.with_suffix(".hq.part")
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED) as z:
            with zipfile.ZipFile(path) as old:       # ComicInfo.xml carries the language
                for n in old.namelist():
                    if n.lower().endswith(".xml"):
                        z.writestr(n, old.read(n))
            _write_pages(z, urls)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def remove_external() -> int:
    """Delete saved chapters that are external on MangaDex (only a publisher's notice page) and forget them."""
    removed = 0
    lang = settings()["language"]
    for mid, entry in list(_st["following"].items()):
        if manga_sources.is_external(mid):
            continue
        try:
            ext: set[str] = set()
            pos = 0
            while True:
                page = _get(f"/manga/{mid}/feed", {"limit": 100, "offset": pos, "translatedLanguage[]": [lang],
                                                   "includeExternalUrl": 1})
                rows = page.get("data") or []
                ext |= {str(r.get("id")) for r in rows if (r.get("attributes") or {}).get("externalUrl")}
                pos += len(rows)
                if not rows or pos >= int(page.get("total") or 0):
                    break
        except (MangaError, OSError, ValueError):
            continue
        hits = [cid for cid in ext if cid in (entry.get("files") or {})]
        if not hits:
            continue
        folder = directory() / _safe(entry.get("title") or "Manga")
        with _lock:
            for cid in hits:
                name = (entry["files"].pop(cid, None) or {}).get("name")
                if name:
                    (folder / name).unlink(missing_ok=True)
                    removed += 1
                if cid in entry.get("chapters", []):
                    entry["chapters"].remove(cid)
            _save()
    if removed:
        _rescan()
    return removed


def upgrade_quality(min_width: int = 1100) -> None:
    """Re-download, in full quality, every saved chapter whose pages are the small "data saver" copies."""
    todo: list[tuple[str, Path]] = []
    for entry in list(_st["following"].values()):
        folder = directory() / _safe(entry.get("title") or "Manga")
        for cid, f in list((entry.get("files") or {}).items()):
            p = folder / str(f.get("name") or "")
            if not manga_sources.is_external(cid) and p.is_file():      # only MangaDex has small copies
                todo.append((cid, p))
    _maint.update(total=len(todo), done=0)
    for cid, p in todo:
        _maint.update(current=f"{p.parent.name} / {p.stem}")
        try:
            w = _first_width(p)
            if 0 < w < min_width:
                data = _get(f"/at-home/server/{cid}")
                ch = data.get("chapter") or {}
                base, h, files = str(data.get("baseUrl") or "").rstrip("/"), str(ch.get("hash") or ""), ch.get("data") or []
                if base and h and files:
                    _rebuild(p, [f"{base}/data/{h}/{fn}" for fn in files])
                    _maint["upgraded"] += 1
        except Exception:  # noqa: BLE001 - one chapter failing (removed upstream) keeps the old copy and goes on
            _maint["errors"] += 1
        _maint["done"] += 1


def start_maintenance() -> dict[str, Any]:
    """Remove external-notice chapters, then upgrade low-resolution chapters - in the background."""
    if _maint["state"] == "running":
        return maintenance_status()
    _maint.update(state="running", upgraded=0, removed=0, errors=0)

    def run() -> None:
        try:
            # New = real new releases only: drop the bulk entries earlier full-series downloads put there
            with _lock:
                per: dict[str, int] = {}
                for v in _st["recent"].values():
                    per[str(v.get("mid"))] = per.get(str(v.get("mid")), 0) + 1
                _st["recent"] = {k: v for k, v in _st["recent"].items() if per.get(str(v.get("mid")), 0) < 4}
                _save()
            _maint["current"] = "looking up English names"
            fill_english_titles()
            _maint["current"] = "removing external-only chapters"
            _maint["removed"] = remove_external()
            upgrade_quality()
            _rescan()
        finally:
            _maint.update(state="done", current="")
    threading.Thread(target=run, name="manga-maintenance", daemon=True).start()
    return maintenance_status()


# --------------------------------------------------------------------------- 2026-11-29 language migration
# Owner-approved cleanup of the chapters saved before the English-only rule. Nothing is hard-deleted:
# a non-English CBZ is only ever MOVED into Books/Manga/.trash/<series>/. The helper is inert unless it is
# started explicitly (a request file or the manager route); the agent never runs it by itself.
_MIG_LOCK = threading.RLock()
_MIGRATE_KEEP = 8
_MIGRATE: dict[str, Any] = {}
_MIGRATE_JOBS: dict[str, dict[str, Any]] = {}


def _mig_blank(jid: str, dry: bool) -> dict[str, Any]:
    return {"job": jid, "state": "running", "dry": bool(dry), "started": time.time(), "finished": 0.0,
            "total": 0, "done": 0, "replaced": 0, "no_english": 0, "failed": 0, "current": "", "error": "",
            "items": [], "no_english_rows": []}


def language_migration_status(jid: str = "") -> dict[str, Any]:
    """Progress for the phone. With no id: the current/last job. With an id: that job ({} if unknown)."""
    with _MIG_LOCK:
        if str(jid or ""):
            return dict(_MIGRATE_JOBS.get(str(jid)) or {})
        return dict(_MIGRATE)


def _mig_update(jid: str, **changes: Any) -> dict[str, Any]:  # noqa: ANN401
    with _MIG_LOCK:
        for target in (_MIGRATE, _MIGRATE_JOBS.get(str(jid or ""))):
            if target is not None:
                target.update(changes)
        return dict(_MIGRATE)


def _mig_item(jid: str, item: dict[str, Any], **changes: Any) -> None:  # noqa: ANN401
    with _MIG_LOCK:
        item.update(changes)
        for target in (_MIGRATE, _MIGRATE_JOBS.get(str(jid or ""))):
            if target is None:
                continue
            if not any(x is item for x in target["items"]):
                target["items"].append(item)
            target["current"] = f"{item.get('series', '')} Ch {item.get('chapter', '')}"


def _non_english_chapters() -> list[dict[str, Any]]:
    """Every saved chapter whose language we can establish as non-English (ComicInfo, manga.json, then MangaDex).

    A file with no known language is left alone: an old CBZ is not deleted on a hunch. A title hint is used
    only when there is no chapter id to verify, as the owner asked for in the original audit.
    """
    invalidate_disk_cache()
    with _lock:
        entries = {mid: dict(e) for mid, e in _st["following"].items()}
    # 2026-11-30: one MangaDex call per chapter made this audit take hours (5,000+ chapters) and any agent restart
    # threw the work away. Unknown languages are now asked 100 at a time first; the loop below reads the cache.
    unknown: list[str] = []
    for mid, entry in entries.items():
        by_name = {str(f.get("name")): (str(cid), f)
                   for cid, f in (entry.get("files") or {}).items() if isinstance(f, dict)}
        for d in disk_chapters(str(entry.get("title") or mid)):
            cid, rec = by_name.get(str(d.get("name")), ("", {}))
            if cid and not (d.get("lang") or rec.get("lang")) and not cid.startswith("file:") \
                    and not manga_sources.is_external(cid):
                unknown.append(cid)
    _prefetch_languages(unknown)
    out: list[dict[str, Any]] = []
    for mid, entry in entries.items():
        series = str(entry.get("title") or mid)
        by_name = {str(f.get("name")): (str(cid), f)
                   for cid, f in (entry.get("files") or {}).items() if isinstance(f, dict)}
        for d in disk_chapters(series):
            cid, rec = by_name.get(str(d.get("name")), ("", {}))
            code = str(d.get("lang") or rec.get("lang") or "").strip().lower()
            if not code and cid:
                code = _chapter_language(cid)
            if not code:
                code = _guess_language(str(d.get("name")))
            if not code or code == "en":
                continue
            out.append({"mid": mid, "series": series, "cid": cid, "chapter": str(d.get("chapter") or ""),
                        "name": str(d.get("name")), "path": str(d.get("path")), "lang": code,
                        "old_iid": str(d.get("iid") or rec.get("iid") or ""),
                        "at": float(rec.get("at") or 0)})
    return out


def _english_feed(mid: str) -> list[dict[str, Any]]:
    """Downloadable English chapters of one series, newest first, from the en-only MangaDex feed."""
    rows: list[dict[str, Any]] = []
    pos = 0
    while True:
        page = _get(f"/manga/{mid}/feed", {
            "limit": 100, "offset": pos, "order[chapter]": "desc", "includes[]": ["manga"],
            "translatedLanguage[]": ["en"], "includeExternalUrl": 0,
        })
        batch = page.get("data") or []
        rows.extend(batch)
        total = _safe_int(page.get("total"))
        pos += len(batch)
        if not batch or len(batch) < 100 or (total and pos >= total):
            break
    return [r for r in rows if _row_language(r) == "en"
            and not ((r.get("attributes") or {}).get("externalUrl"))]


def _verified_en_cbz(path: Path | str) -> bool:
    """The replacement is only good if it is a whole zip, has pages, and says LanguageISO=en."""
    try:
        if not Path(path).is_file():
            return False
        with zipfile.ZipFile(path) as z:
            if z.testzip() is not None:
                return False
            if not any(n.lower().endswith((".jpg", ".jpeg", ".png", ".webp")) for n in z.namelist()):
                return False
        return _cbz_lang(path) == "en"
    except (OSError, ValueError, zipfile.BadZipFile):
        return False


def _trash_chapter(row: dict[str, Any]) -> str:
    """Move one manga CBZ into <manga dir>/.trash/<series>/, timestamped on collision. Never unlink."""
    root = directory()
    src = root / str(row.get("path") or row.get("name") or "")
    try:
        src.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return ""                      # never touch a file outside the manga folder
    if src.suffix.lower() != ".cbz" or not src.is_file():
        return ""
    trash = root / ".trash" / _safe(str(row.get("series") or "Manga"))
    try:
        trash.mkdir(parents=True, exist_ok=True)
    except OSError:
        return ""
    dest = trash / src.name
    if dest.exists():
        stamp = time.strftime("%Y%m%d-%H%M%S")
        dest = trash / f"{stamp}_{src.name}"
        n = 1
        while dest.exists():
            dest = trash / f"{stamp}_{n}_{src.name}"
            n += 1
    try:
        shutil.move(str(src), str(dest))
    except OSError:
        return ""
    invalidate_disk_cache()
    invalidate_shelf_cache()
    try:
        return str(dest.relative_to(root))
    except ValueError:
        return str(dest)


def _forget_chapter(row: dict[str, Any]) -> None:
    """A moved chapter with no English release: stop advertising it in manga.json and on the New shelf."""
    with _lock:
        entry = _st["following"].get(str(row.get("mid"))) or {}
        files = entry.get("files") or {}
        if row.get("cid"):
            files.pop(str(row["cid"]), None)
        chapters = entry.get("chapters") or []
        if row.get("cid") in chapters:
            chapters.remove(str(row["cid"]))
        key = _chapter_key(row.get("chapter"))
        for k, v in list(_st["recent"].items()):
            if (str(v.get("mid")) == str(row.get("mid"))
                    and (_chapter_key(v.get("chapter")) == key or str(v.get("chapter_id")) == str(row.get("cid")))):
                _st["recent"].pop(k, None)
        _save()
    invalidate_disk_cache()
    invalidate_shelf_cache()


def _update_records(row: dict[str, Any], got: dict[str, Any], new_cid: str) -> None:
    """Point files/chapters/recent at the English chapter, keeping the old download's `at` timestamp."""
    with _lock:
        entry = _st["following"].get(str(row.get("mid"))) or {}
        files = entry.get("files") or {}
        old = files.pop(str(row.get("cid")), None) if row.get("cid") else None
        at = float(row.get("at") or (old or {}).get("at") or time.time())
        files[str(new_cid)] = {"name": got["name"], "iid": got["iid"], "at": at, "lang": "en"}
        chapters = entry.get("chapters") or []
        if row.get("cid") in chapters:
            chapters.remove(str(row["cid"]))
        if str(new_cid) not in chapters:
            chapters.append(str(new_cid))
        key = _chapter_key(row.get("chapter"))
        for k, v in list(_st["recent"].items()):
            if (str(v.get("mid")) != str(row.get("mid"))
                    or (_chapter_key(v.get("chapter")) != key and str(v.get("chapter_id")) != str(row.get("cid")))):
                continue
            stamp = float(v.get("at") or at)
            v.update({"title": v.get("title") or row.get("series") or "Manga", "chapter": row.get("chapter") or "",
                      "name": got["name"], "iid": got["iid"], "mid": row.get("mid"), "chapter_id": str(new_cid),
                      "at": stamp})
            desired = _recent_key(str(row.get("mid")), row.get("chapter"))
            if k != desired:
                _st["recent"].pop(k, None)
                _st["recent"][desired] = v
        _save()
    invalidate_disk_cache()
    invalidate_shelf_cache()


def _undo_new_record(mid: str, new_cid: str, name: str) -> None:
    """A replacement failed verification: drop only its new record, the old chapter stays exactly as it was."""
    with _lock:
        entry = _st["following"].get(str(mid)) or {}
        files = entry.get("files") or {}
        if str((files.get(str(new_cid)) or {}).get("name")) == str(name):
            files.pop(str(new_cid), None)
        chapters = entry.get("chapters") or []
        if str(new_cid) in chapters:
            chapters.remove(str(new_cid))
        _save()


def _carry_reading_state(old_iid: str, new_iid: str) -> int:
    """Copy pos / prefs.read / marks from the old chapter id to the new English one, in every account."""
    old_iid, new_iid = str(old_iid or ""), str(new_iid or "")
    if not old_iid or not new_iid or old_iid == new_iid:
        return 0

    def carry(state: dict[str, Any]) -> bool:
        dirty = False
        for key in ("pos", "marks"):
            table = state.get(key)
            if not isinstance(table, dict) or old_iid not in table:
                continue
            old, cur = table.get(old_iid), table.get(new_iid)
            if key == "pos" and isinstance(cur, dict) and isinstance(old, dict):
                if int(cur.get("at") or 0) >= int(old.get("at") or 0):
                    continue            # a device that read the new chapter already wins
            table[new_iid] = old
            dirty = True
        prefs = state.get("prefs")
        read = prefs.get("read") if isinstance(prefs, dict) else None
        if isinstance(read, dict) and old_iid in read and new_iid not in read:
            read[new_iid] = read[old_iid]
            dirty = True
        return dirty
    return _edit_reading_states(carry)


def migrate_non_english(dry: bool = True, job: str = "") -> dict[str, Any]:
    """Replace saved non-English chapters with English ones, then move the old CBZ to the trash.

    Dry run (the default) only builds the report. A real run never deletes: a chapter is moved after a
    verified English download, or moved on its own when no English release exists ("no English release yet").
    """
    audit = _non_english_chapters()
    _mig_update(job, state="running", dry=bool(dry), started=time.time(), finished=0.0, total=len(audit),
                done=0, replaced=0, no_english=0, failed=0, current="", error="", items=[], no_english_rows=[])
    no_english_rows: list[dict[str, Any]] = []
    feeds: dict[str, list[dict[str, Any]]] = {}
    src_rows: dict[str, dict[str, dict[str, Any]]] = {}
    counts = {"replaced": 0, "no_english": 0, "failed": 0, "done": 0}
    for row in audit:
        item = {"mid": row["mid"], "series": row["series"], "chapter": row["chapter"], "name": row["name"],
                "lang": row["lang"], "cid": row["cid"], "old_iid": row["old_iid"], "state": "pending"}
        _mig_item(job, item)
        try:
            if row["mid"] not in feeds:
                feeds[row["mid"]] = _english_feed(row["mid"])
            matches = [r for r in feeds[row["mid"]]
                       if _chapter_key((r.get("attributes") or {}).get("chapter")) == _chapter_key(row["chapter"])]
            # flat, like every other chapter row: the file is named after its number and title
            candidate = {**(a := matches[0].get("attributes") or {}), "id": matches[0].get("id"), "title": a.get("title") or "",
                         "lang": "en", "date": a.get("publishAt") or ""} if matches else None
            if candidate is None:
                # 2026-11-30: no MangaDex English release - try the same chapter number on the extra catalogs
                if row["mid"] not in src_rows:
                    entry = _st["following"].get(row["mid"]) or {}
                    try:
                        src = _fill_source(row["mid"], entry)
                        src_rows[row["mid"]] = _source_rows(src) if src else {}
                    except Exception:  # noqa: BLE001
                        src_rows[row["mid"]] = {}
                candidate = src_rows[row["mid"]].get(_chapter_key(row["chapter"]))
            new_cid = str((candidate or {}).get("id") or "")
            if candidate is None:
                trash = "" if dry else _trash_chapter(row)
                # If the move failed and the file is still there, keep the record: an unseen failure must
                # not hide a chapter the owner can still open.
                gone = not (directory() / str(row.get("path") or "")).exists()
                if not dry and (trash or gone):
                    _forget_chapter(row)
                _mig_item(job, item, state="no English release yet", english="", trash=trash)
                no_english_rows.append({"series": row["series"], "chapter": row["chapter"], "lang": row["lang"],
                                        "trash": trash})
                counts["no_english"] += 1
                _mig_update(job, no_english=counts["no_english"], no_english_rows=no_english_rows)
                continue
            if dry:
                _mig_item(job, item, state="would replace", english=new_cid)
                continue
            same_name = _chapter_file(candidate) == row["name"]
            kept = _trash_chapter(row) if same_name else ""      # or the new file would be written over the old one
            if same_name and not kept:
                raise MangaError("the old chapter could not be moved to the trash")

            def put_back(old: str = kept, path: str = row["path"]) -> None:
                if old:
                    shutil.move(str(directory() / old), str(directory() / path))
                    invalidate_disk_cache()
            try:
                got = download(row["mid"], candidate, rescan=False, lang="en")
            except Exception:
                put_back()
                raise
            if not _verified_en_cbz(directory() / got["path"]):
                _trash_chapter({"series": row["series"], "path": got["path"], "name": got["name"]})
                _undo_new_record(row["mid"], new_cid, got["name"])
                put_back()
                _mig_item(job, item, state="failed", english=new_cid,
                          error="the new English chapter was not a valid CBZ")
                counts["failed"] += 1
                _mig_update(job, failed=counts["failed"])
                continue
            trash = kept or _trash_chapter(row)
            if not trash:
                _trash_chapter({"series": row["series"], "path": got["path"], "name": got["name"]})
                _undo_new_record(row["mid"], new_cid, got["name"])
                raise MangaError("the old chapter could not be moved to the trash")
            _update_records(row, got, new_cid)
            carried = _carry_reading_state(row["old_iid"], got["iid"])
            _mig_item(job, item, state="replaced", english=new_cid, new_iid=got["iid"],
                      trash=trash, progress_carried=carried)
            counts["replaced"] += 1
            _mig_update(job, replaced=counts["replaced"])
        except Exception as e:  # noqa: BLE001 - one bad chapter never stops the rest of the sweep
            _mig_item(job, item, state="failed", error=str(e)[:200])
            counts["failed"] += 1
            _mig_update(job, failed=counts["failed"])
        finally:
            counts["done"] += 1
            _mig_update(job, done=counts["done"])
    changed = counts["replaced"] + counts["no_english"]
    if not dry and changed:
        _rescan()
    return _mig_update(job, state="done", finished=time.time(), current="")


def _run_language_migration(jid: str, dry: bool) -> None:
    try:
        migrate_non_english(dry=dry, job=jid)
    except Exception as e:  # noqa: BLE001 - a report must never kill the worker
        _mig_update(jid, state="done", error=str(e)[:200], finished=time.time(), current="")


def start_language_migration(dry: bool = True) -> dict[str, Any]:
    """Start the owner-approved language cleanup in the background; returns a job id to poll."""
    with _MIG_LOCK:
        if _MIGRATE.get("state") == "running":
            return dict(_MIGRATE)
        jid = secrets.token_hex(6)
        status = _mig_blank(jid, dry)
        _MIGRATE.clear()
        _MIGRATE.update(status)
        _MIGRATE_JOBS[jid] = status
        if len(_MIGRATE_JOBS) > _MIGRATE_KEEP:
            oldest = sorted(_MIGRATE_JOBS, key=lambda k: float(_MIGRATE_JOBS[k].get("finished") or 0))
            for old in oldest[:len(_MIGRATE_JOBS) - _MIGRATE_KEEP]:
                _MIGRATE_JOBS.pop(old, None)
    threading.Thread(target=_run_language_migration, args=(jid, bool(dry)),
                     name=f"manga-language-{jid}", daemon=True).start()
    return dict(status)


# ---- 2026-12-06 (owner: "join MangaDex and all the other sites into one, let me pick the site or let the agent pick
# the best source with the newest chapters, or mix sources"). For one title, every catalog is asked at the same time
# which series matches and how many English chapters it has; the one with the newest chapter (then the most chapters)
# is "best". Following any of them still fills missing chapters from the other catalogs (_fill_gaps), so sources mix.
_SRC_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def _num(x: Any) -> float:  # noqa: ANN401
    try:
        return float(str(x))
    except (TypeError, ValueError):
        return -1.0


def _mdx_source(title: str) -> dict[str, Any] | None:
    data = _get("/manga", {"title": title, "limit": 6, "includes[]": ["cover_art"], "order[relevance]": "desc",
                           "contentRating[]": _ratings()}, timeout=10.0).get("data") or []

    def score(m: dict[str, Any]) -> float:   # the English title, the main title or any alternative name
        a = m.get("attributes") or {}
        names = [_title(m)] + [str(v) for v in (a.get("title") or {}).values()] + \
                [str(v) for alt in a.get("altTitles") or [] for v in alt.values()]
        return max(manga_sources.relevance(title, n) for n in names if n) if names else 0.0
    ranked = sorted(((score(m), m) for m in data), key=lambda x: -x[0])
    if not ranked or ranked[0][0] < 1.5:
        return None
    best = _row(ranked[0][1])
    agg = _get(f"/manga/{best['id']}/aggregate", {"translatedLanguage[]": ["en"]}, timeout=10.0)
    nums = [c.get("chapter") for v in (agg.get("volumes") or {}).values() if isinstance(v, dict)
            for c in (v.get("chapters") or {}).values() if isinstance(c, dict) and not c.get("isUnavailable")]
    vals = [_num(n) for n in nums if _num(n) >= 0]
    return {**best, "source": "mangadex", "source_name": "MangaDex", "count": len(set(nums)), "latest": max(vals) if vals else None}


def _ext_source(source: str, title: str) -> dict[str, Any] | None:
    found = manga_sources._SEARCH[source](title, 6)
    rows = sorted((r for r in found if manga_sources.relevance(title, str(r.get("title") or "")) >= 1.5),
                  key=lambda r: -manga_sources.relevance(title, str(r.get("title") or "")))
    # the site's own first hit often matched an alternative name ("Frieren - Beyond Journey's End")
    if not rows and found and manga_sources.relevance(title, str(found[0].get("title") or "")) >= .5:
        rows = found[:1]
    if not rows:
        return None
    best = rows[0]
    if source == "mangahere":   # its chapter list is a page-by-page walk: use the search page's "Latest chapter"
        n = _num(best.get("chapters"))
        return {**best, "count": int(n) if n > 0 else 0, "latest": n if n > 0 else None}
    ch = manga_sources.chapters(str(best["id"]))
    vals = [_num(c.get("chapter")) for c in ch if _num(c.get("chapter")) >= 0]
    return {**best, "count": len({c.get("chapter") for c in ch}), "latest": max(vals) if vals else None}


# 2026-12-17 (owner: "use the ones with the best translations, the best tag for translation quality, not just chapter
# number"). How good each site's English pages usually are: 3 = the translators' own uploads or clean official-quality
# scans (MangaDex: scanlation groups post there themselves; Asura: its own translations; Weeb Central: MangaSee's clean
# scans), 2 = a clean rehost, 1 = copy sites (often low resolution, watermarks or old machine translations).
TRANSLATION_QUALITY = {"mangadex": 3, "asura": 3, "weebcentral": 3, "mangapill": 2,
                       "mangakatana": 1, "mangatown": 1, "mangahere": 1,
                       # 2026-12-20: Atsu names the translation group of every chapter; the others are not rated yet
                       "atsu": 2, "kingofshojo": 1, "mangahub": 1, "roliascan": 1, "cocomic": 1}
QUALITY_LABELS = {3: "best translation", 2: "good translation", 1: "basic scans"}


def _source_rank(items: list[dict[str, Any]]) -> Any:  # noqa: ANN401
    """Sort key: translation quality first, then the newest chapter, then the most chapters. A site far behind (under
    30 % of the newest chapter anyone has; owner 2026-12-17: "use MangaDex or Weeb Central") goes after the ones that are nearly complete, whatever its quality -
    following still fills the gaps from the other sites."""
    top = max((float(r.get("latest") or 0) for r in items), default=0.0)

    def key(r: dict[str, Any]) -> tuple[Any, ...]:
        latest = float(r.get("latest") or 0)
        behind = top > 0 and latest < 0.3 * top
        return (1 if behind else 0, -int(r.get("quality") or 1), -latest, -(r.get("count") or 0))
    return key


def sources_for(title: str) -> dict[str, Any]:
    t = re.sub(r"\s+", " ", str(title or "")).strip()[:100]
    if len(t) < 2:
        return {"items": [], "best": None}
    key = t.casefold()
    hit = _SRC_CACHE.get(key)
    if hit and time.time() - hit[0] < 30 * 60:
        items = hit[1]
    else:
        settings()
        futs = {manga_sources._POOL.submit(_mdx_source, t): "mangadex"}
        futs.update({manga_sources._POOL.submit(_ext_source, s, t): s for s in manga_sources._SEARCH})
        items = []
        done, _ = concurrent.futures.wait(futs, timeout=25)
        for f in done:
            try:
                r = f.result()
            except Exception:  # noqa: BLE001 - one site down only removes its row
                r = None
            if r and r.get("count"):
                items.append({k: r.get(k) for k in ("id", "source", "source_name", "title", "cover", "count", "latest", "url")})
        for r in items:
            r["quality"] = TRANSLATION_QUALITY.get(str(r.get("source") or ""), 1)
            r["quality_label"] = QUALITY_LABELS[r["quality"]]
        items.sort(key=_source_rank(items))
        items.sort(key=lambda r: r.get("source") in manga_sources.BAD_ORDER)   # its page order needs a check: never the best pick
        if items:
            _SRC_CACHE[key] = (time.time(), items)
    return {"items": items, "best": items[0]["id"] if items else None,
            "note": "Missing chapters are filled from the other sites automatically after you follow."}
