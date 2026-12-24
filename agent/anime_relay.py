"""Anime relay: the server fetches, the phone keeps, the server lets go (owner request 2026-12-13).

Owner: "the PC doesn't have a lot of storage and my phone does. Add an optional setting so I can still follow and download
missing episodes for the animes I want, and the server downloads them, sends them to the phone, then deletes them from
itself to save its own storage."

How it works (opt-in per series, nothing changes for other series):
- The owner switches relay on for a Sonarr anime series (`POST /v1/anime/relay {id, on}`). Sonarr keeps watching it and
  downloads missing episodes as usual (a search is asked for when relay is switched on).
- The phone's normal keep-on-phone top-up (phone Away.topUp) downloads EVERY unwatched episode of a relay series over the
  home network / Tailscale, then reports each finished copy: `POST /v1/anime/relay/done {jf_id, size}`.
- The server deletes its copy only when ALL of these hold ([check]): the series is on relay; the file is inside the Sonarr
  TV library (~/TV, never anywhere else); the phone's copy has exactly the server file's size; Sonarr knows the file.
  The episode is set unmonitored first (so Sonarr never fetches it again), then Sonarr deletes the file (its recycle bin
  applies if one is set). Every deletion is logged in `anime-relay.json`.
"""

from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path
from typing import Any

import jsonfile

STATE = Path(os.environ.get("HOMELAB_ANIME_RELAY", Path(__file__).resolve().parent / "anime-relay.json"))
# Jellyfin's container paths -> this server's folders (services/jellyfin/docker-compose.yml)
JF_ROOTS = {"/media/tv/": "~/TV/"}
# Sonarr's container path for the same library (services/arr/docker-compose.yml)
SONARR_ROOT = ("/tv/", "~/TV/")
LOG_KEEP = 200
_lock = threading.Lock()


class RelayRefused(Exception):
    """A safety check failed: nothing was deleted."""


def load() -> dict[str, Any]:
    d = jsonfile.load(STATE, {})
    if not isinstance(d, dict):
        d = {}
    d.setdefault("series", {})
    d.setdefault("log", [])
    return d


def _save(d: dict[str, Any]) -> None:
    jsonfile.save(STATE, d)


def relay_ids() -> set[int]:
    return {int(k) for k, v in load()["series"].items() if v.get("on")}


def set_series(sid: int, on: bool, title: str = "") -> dict[str, Any]:
    with _lock:
        d = load()
        row = d["series"].get(str(sid)) or {}
        row.update(on=bool(on), title=title or row.get("title", ""), since=int(time.time()))
        d["series"][str(sid)] = row
        _save(d)
        return row


def host_path(jf_path: str) -> Path | None:
    """Jellyfin's path of a file -> the same file on this server, or None when it is outside the relay library."""
    for inside, outside in JF_ROOTS.items():
        if jf_path.startswith(inside):
            return Path(os.path.expanduser(outside)) / jf_path[len(inside):]
    return None


def sonarr_path(host: Path) -> str | None:
    root = Path(os.path.expanduser(SONARR_ROOT[1])).resolve()
    try:
        rel = host.resolve().relative_to(root)
    except ValueError:
        return None
    return SONARR_ROOT[0] + rel.as_posix()


def check(host: Path | None, phone_size: int, series: list[dict[str, Any]], relay: set[int]) -> tuple[int, str]:
    """Pure safety check. Returns (sonarr series id, sonarr file path) or raises RelayRefused."""
    if host is None:
        raise RelayRefused("that episode is not in the anime/TV library")
    if not host.is_file():
        raise RelayRefused("the server no longer has that file")
    size = host.stat().st_size
    if int(phone_size or 0) != size:
        raise RelayRefused(f"the phone's copy is not complete ({phone_size} of {size} bytes)")
    spath = sonarr_path(host)
    if spath is None:
        raise RelayRefused("that file is outside Sonarr's TV folder")
    for s in series:
        base = str(s.get("path") or "").rstrip("/") + "/"
        if base != "/" and spath.startswith(base):
            sid = int(s.get("id"))
            if sid not in relay:
                raise RelayRefused(f"relay is off for {s.get('title') or 'that series'}")
            return sid, spath
    raise RelayRefused("Sonarr does not know that series")


def done(jf_path: str, phone_size: int, sonarr: Any, title: str = "") -> dict[str, Any]:  # noqa: ANN401
    """The phone has a complete copy: unmonitor the episode and let Sonarr delete the server's file."""
    host = host_path(jf_path)
    series = sonarr.http.call("/series") or []
    sid, spath = check(host, phone_size, series, relay_series_ids(series, sonarr))
    files = sonarr.http.call(f"/episodefile?seriesId={sid}") or []
    ef = next((f for f in files if str(f.get("path")) == spath), None)
    if ef is None:
        raise RelayRefused("Sonarr has no record of that file")
    eps = [e["id"] for e in (sonarr.http.call(f"/episode?seriesId={sid}") or []) if e.get("episodeFileId") == ef.get("id")]
    if eps:
        sonarr.http.call("/episode/monitor", {"episodeIds": eps, "monitored": False}, method="PUT")
    sonarr.http.call(f"/episodefile/{ef['id']}", method="DELETE")
    row = {"at": int(time.time()), "series": sid, "file": spath, "bytes": int(phone_size), "title": title}
    with _lock:
        d = load()
        d["log"] = ([row] + list(d["log"]))[:LOG_KEEP]
        _save(d)
    return {"ok": True, "freed": int(phone_size), "series": sid}


# ------------------------------------------------------------------ phone-held episodes (2026-12-14)
# Owner: "make it work just like normal but with the storage on the phone instead of the PC". The PC lost its media; the
# phone holds the episodes. So Sonarr must not fetch again what the phone already has: for every series using the phone
# as storage, an episode the phone reports (inventory "Show · S02E05 · Title") that the server has no file for is set
# unmonitored, like a relayed one. Episodes the phone does NOT have stay wanted - those are the "new or missing" ones.

def _norm(t: Any) -> str:  # noqa: ANN401
    return re.sub(r"[^a-z0-9]+", " ", str(t or "").lower()).strip()


def parse_held(items: list[dict[str, Any]]) -> set[tuple[str, int, int]]:
    """(normalized show, season, episode) for every phone episode titled "Show · SxxEyy · …"."""
    out: set[tuple[str, int, int]] = set()
    for r in items or []:
        if r.get("kind") not in ("jf", "pt"):
            continue
        parts = str(r.get("title") or "").split(" · ")
        m = re.search(r"S(\d{1,3})E(\d{1,4})", " ".join(parts[1:]) if len(parts) > 1 else "", re.I)
        if len(parts) > 1 and m:
            out.add((_norm(parts[0]), int(m.group(1)), int(m.group(2))))
    return out


def relay_series_ids(series: list[dict[str, Any]], sonarr: Any) -> set[int]:  # noqa: ANN401
    """The series on relay: those switched on one by one, or every series tagged anime with the "all anime" switch."""
    relay = relay_ids()
    try:
        import phone_storage
        if phone_storage.relay_all("anime"):
            tag = next((t.get("id") for t in (sonarr.http.call("/tag") or []) if str(t.get("label")).lower() == "anime"), None)
            if tag is not None:
                relay |= {int(s["id"]) for s in series if tag in (s.get("tags") or [])}
    except Exception:  # noqa: BLE001 - the per-series list still applies
        pass
    return relay


def to_unmonitor(held: set[tuple[str, int, int]], series: dict[str, Any], episodes: list[dict[str, Any]]) -> list[int]:
    """Pure: the episode ids of [series] the phone holds, the server has no file for, and Sonarr still wants."""
    names = {_norm(series.get("title"))} | {_norm(a.get("title")) for a in series.get("alternateTitles") or [] if isinstance(a, dict)}
    names.discard("")
    return [int(e["id"]) for e in episodes
            if e.get("monitored") and not e.get("hasFile")
            and any((n, int(e.get("seasonNumber") or 0), int(e.get("episodeNumber") or 0)) in held for n in names)]


def sync_phone(items: list[dict[str, Any]], sonarr: Any) -> dict[str, Any]:  # noqa: ANN401
    held = parse_held(items)
    if not held:
        return {"unmonitored": 0}
    series = sonarr.http.call("/series") or []
    relay = relay_series_ids(series, sonarr)
    shows = {n for n, _s, _e in held}
    total = 0
    for s in series:
        if int(s.get("id") or 0) not in relay:
            continue
        names = {_norm(s.get("title"))} | {_norm(a.get("title")) for a in s.get("alternateTitles") or [] if isinstance(a, dict)}
        if not names & shows:
            continue
        ids = to_unmonitor(held, s, sonarr.http.call(f"/episode?seriesId={int(s['id'])}") or [])
        if ids:
            sonarr.http.call("/episode/monitor", {"episodeIds": ids, "monitored": False}, method="PUT")
            total += len(ids)
            with _lock:
                d = load()
                d["log"] = ([{"at": int(time.time()), "series": int(s["id"]), "title": str(s.get("title") or ""),
                              "held_on_phone": len(ids)}] + list(d["log"]))[:LOG_KEEP]
                _save(d)
    return {"unmonitored": total}
