"""Subtitles for the films in the library: Portuguese (Portugal, else Brazil) and English, fetched with subliminal from
providers that need no account (podnapisi, gestdown, tvsubtitles); OpenSubtitles only when its user and password are in
config.toml ([subtitles] opensubtitles_user / opensubtitles_password). Saved beside the film as "<name>.pt.srt" /
"<name>.pt-BR.srt" / "<name>.en.srt", where the players and Jellyfin find them.

The background pass is slow on purpose (one film every few minutes) so the providers are not hammered; a film where
nothing was found is tried again after a week. State in subtitles.json.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

import jsonfile
from media_library import subtitles_for

WANT = ("pt", "en")  # "pt" is satisfied by pt (Portugal) or pt-BR
RETRY_DAYS = 7
FREE_PROVIDERS = ["podnapisi", "gestdown", "tvsubtitles"]


def have_langs(video: Path) -> set[str]:
    tags = {t.lower() for t, _ in subtitles_for(video)}
    out = set()
    if tags & {"pt", "pt-br", "por", "pob", "pt-pt"}:
        out.add("pt")
    if tags & {"en", "eng"}:
        out.add("en")
    for ext in (".srt", ".vtt"):  # an untagged "<name>.srt" counts as one language we cannot tell: treat as English
        if video.with_suffix(ext).is_file():
            out.add("en")
    return out


def missing(video: Path) -> list[str]:
    have = have_langs(video)
    return [lang for lang in WANT if lang not in have]


def fetch(video: Path, langs: list[str], creds: dict[str, str] | None = None) -> list[str]:
    """Download the missing languages; returns the tags written (pt, pt-BR, en)."""
    from babelfish import Language  # type: ignore
    import subliminal  # type: ignore

    wanted = set()
    if "pt" in langs:
        wanted |= {Language("por"), Language("por", "BR")}
    if "en" in langs:
        wanted.add(Language("eng"))
    providers = list(FREE_PROVIDERS)
    configs: dict[str, Any] = {}
    if creds and creds.get("opensubtitles_user") and creds.get("opensubtitles_password"):
        providers.append("opensubtitlescom")
        configs["opensubtitlescom"] = {"username": creds["opensubtitles_user"], "password": creds["opensubtitles_password"]}
    v = subliminal.scan_video(str(video))
    got = subliminal.download_best_subtitles({v}, wanted, providers=providers, provider_configs=configs).get(v, [])
    if any(s.language == Language("por") and not getattr(s.language, "country", None) for s in got):
        got = [s for s in got if not (s.language.alpha3 == "por" and getattr(s.language, "country", None))]  # pt-PT wins over pt-BR
    if not got:
        return []
    subliminal.save_subtitles(v, got, single=False)
    return sorted(str(s.language) for s in got)


class Fetcher:
    def __init__(self, state: str | os.PathLike[str], movies: Callable[[], list[Path]], creds: dict[str, str] | None = None,
                 every: float = 300.0, fetch_fn: Callable[[Path, list[str], dict[str, str] | None], list[str]] = fetch) -> None:
        self.path = Path(state)
        self.movies, self.creds, self.every, self.fetch_fn = movies, creds or {}, every, fetch_fn
        self.data: dict[str, Any] = jsonfile.load(self.path, {}) or {}
        self.data.setdefault("enabled", True)
        self.data.setdefault("films", {})
        self._lock = threading.Lock()
        self.running: str | None = None

    def _save(self) -> None:
        jsonfile.save(self.path, self.data, indent=1, private=False)

    @property
    def enabled(self) -> bool:
        return bool(self.data.get("enabled", True))

    def set_enabled(self, on: bool) -> None:
        self.data["enabled"] = bool(on)
        self._save()

    def status(self, video: Path) -> dict[str, Any]:
        rec = self.data["films"].get(str(video), {})
        have = have_langs(video)
        return {"has": sorted(have), "missing": [lang for lang in WANT if lang not in have], "last_try": rec.get("t"), "got": rec.get("got", []),
                "error": rec.get("error", ""), "running": self.running == str(video)}

    def due(self, now: float | None = None) -> list[Path]:
        now = now or time.time()
        out = []
        for v in self.movies():
            if not missing(v):
                continue
            rec = self.data["films"].get(str(v), {})
            if now - rec.get("t", 0) > RETRY_DAYS * 86400:
                out.append(v)
        return out

    def one(self, video: Path) -> dict[str, Any]:
        langs = missing(video)
        rec: dict[str, Any] = {"t": int(time.time()), "got": [], "error": ""}
        if langs:
            with self._lock:
                self.running = str(video)
                try:
                    rec["got"] = self.fetch_fn(video, langs, self.creds)
                    if not rec["got"]:
                        rec["error"] = "no subtitles found for " + ", ".join(langs)
                except Exception as e:  # noqa: BLE001
                    rec["error"] = str(e)[:200]
                finally:
                    self.running = None
        self.data["films"][str(video)] = rec
        self._save()
        return {**rec, **self.status(video)}

    def tick(self) -> dict[str, Any] | None:
        """One film per call (the background loop calls it every `every` seconds)."""
        if not self.enabled:
            return None
        todo = self.due()
        return self.one(todo[0]) if todo else None


# --------------------------------------------------------------------------- status helpers
LANG_WORDS = {"pt": "Portuguese", "en": "English"}


def lang_word(tag: str) -> str:
    """A friendly language name for a subtitle tag."""
    t = str(tag or "").lower()
    return LANG_WORDS.get(t, t.upper() or "unknown")


def langs_text(tags: list[str]) -> str:
    """A readable list of subtitle languages, e.g. 'Portuguese and English'."""
    words = [lang_word(t) for t in (tags or [])]
    if not words:
        return "none"
    if len(words) == 1:
        return words[0]
    return ", ".join(words[:-1]) + " and " + words[-1]


def film_line(status: dict[str, Any], name: str = "") -> str:
    """One-line subtitle status for a film: name, languages and any error."""
    s = status or {}
    bits = [name or "film", "has " + langs_text(s.get("has") or [])]
    if s.get("missing"):
        bits.append("missing " + langs_text(s.get("missing")))
    if s.get("running"):
        bits.append("fetching now")
    if s.get("error"):
        bits.append(str(s["error"])[:60])
    return " - ".join(bits)


def films_summary(statuses: list[dict[str, Any]]) -> dict[str, Any]:
    """A status card for the subtitle queue: complete / needs-work / fetching counts."""
    rows = statuses or []
    complete = sum(1 for s in rows if not s.get("missing"))
    return {"films": len(rows), "complete": complete,
            "needs_work": sum(1 for s in rows if s.get("missing")),
            "fetching": sum(1 for s in rows if s.get("running")),
            "text": f"{complete} of {len(rows)} film{'s' if len(rows) != 1 else ''} fully subtitled"}


def missing_line(status: dict[str, Any]) -> str:
    """A plain line for the languages still needed for one film, or 'complete'."""
    miss = (status or {}).get("missing") or []
    return "complete" if not miss else "needs " + langs_text(miss)
