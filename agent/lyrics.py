"""Song lyrics (2026-12-20, owner's pick 8): an .lrc file beside the song first, then LRCLIB (free, no account). Answers are kept, also
"has none" (asked again after 30 days). Only artist, title and length are sent."""

from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import jsonfile
from server_config import CONFIG_PATH

DIR = CONFIG_PATH.parent / "lyrics"
BASE = "https://lrclib.net/api"
_STAMP = re.compile(r"\[(\d+):(\d+(?:[.:]\d+)?)\]")


def parse(text: str) -> list[dict[str, Any]]:
    """LRC -> [{t (ms), x}], in time order. A line may carry several times."""
    shift = int((re.search(r"\[offset:\s*([+-]?\d+)\s*\]", text, re.I) or [0, 0])[1])
    out = []
    for ln in text.splitlines():
        stamps = _STAMP.findall(ln)
        words = re.sub(r"<\d+:\d+(?:\.\d+)?>", "", _STAMP.sub("", ln)).strip()
        out += [{"t": max(0, int(int(m) * 60000 + float(s.replace(":", ".")) * 1000) - shift), "x": words} for m, s in stamps]
    return sorted(out, key=lambda r: r["t"])


def names(title: str, artist: str) -> tuple[str, str]:
    t = re.sub(r"^\s*\d{1,3}\s*[-._]\s*", "", title)
    if not artist and " - " in t:
        artist, t = t.split(" - ", 1)
    elif artist and t.lower().startswith(artist.lower() + " - "):
        t = t[len(artist) + 3:]
    t = re.sub(r"\s*[\[(][^\])]*\b(official|video|audio|lyrics?|remaster(?:ed)?|hd|hq|visuali[sz]er)\b[^\])]*[\])]", "", t, flags=re.I)
    return t.strip(), artist.strip()


def _get(path: str) -> Any:  # noqa: ANN401
    rq = urllib.request.Request(BASE + path, headers={"User-Agent": "homelab-agent"})
    try:
        with urllib.request.urlopen(rq, timeout=15) as r:  # noqa: S310 - fixed https address
            return json.loads(r.read(2 << 20))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def pick(rows: list[dict[str, Any]], title: str, artist: str, seconds: float) -> dict[str, Any] | None:
    """The same song only: the same title, the artist if known, and a length within 8 s (a live version has other times)."""
    key = lambda s: re.sub(r"[\W_]+", "", str(s).lower())  # noqa: E731
    ok = [r for r in rows or [] if key(r.get("trackName")) == key(title) and (not artist or key(artist) in key(r.get("artistName")) or key(r.get("artistName")) in key(artist))
          and (not seconds or abs(float(r.get("duration") or 0) - seconds) <= 8)]
    return min(ok, key=lambda r: (not r.get("syncedLyrics"), abs(float(r.get("duration") or 0) - seconds)), default=None)


def find(song: Path | None, title: str, artist: str, seconds: float = 0, get: Any = None) -> dict[str, Any]:  # noqa: ANN401
    if song is not None and (f := song.with_suffix(".lrc")).is_file():
        t = f.read_text("utf-8", "replace")
        return {"lines": parse(t), "plain": _STAMP.sub("", t), "from": "file"}
    title, artist = names(title, artist)
    if not title:
        return {"lines": [], "plain": "", "from": ""}
    kept = DIR / (hashlib.sha256(f"{artist}|{title}|{round(seconds / 10)}".lower().encode()).hexdigest()[:24] + ".json")
    old = jsonfile.load(kept)
    if old and (old["lines"] or old["plain"] or time.time() - old["at"] < 30 * 86400):
        return old
    get = get or _get
    q = urllib.parse.urlencode({"track_name": title, **({"artist_name": artist} if artist else {})})
    hit = pick(get("/search?" + q) or [], title, artist, seconds)
    out = {"lines": parse((hit or {}).get("syncedLyrics") or ""), "plain": (hit or {}).get("plainLyrics") or "", "from": "lrclib" if hit else "", "at": int(time.time())}
    jsonfile.save(kept, out)
    return out
