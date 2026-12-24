"""Owner request 2026-11-21: keep a small REBUILD LIST on the pen backup.

The restic snapshot already protects the projects/signing key. Media files are deliberately not copied to the
pen (too big), so this module writes one JSON manifest alongside them: just the NAMES / ids / magnet links
needed to follow the same manga, re-add the same books, torrents, movies, series and anime on a fresh install.
No passwords, no storage keys, no file contents are included. A failed integration only adds a warning.
"""

from __future__ import annotations

import json
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import jsonfile
from server_config import CONFIG_PATH

D = CONFIG_PATH.parent

CATEGORIES = ("manga", "books", "torrents", "movies", "series", "anime")


def _read_marks() -> dict[str, int]:
    """chapter/book id -> epoch ms of the newest saved read position, across every phone's books-state."""
    marks: dict[str, int] = {}
    root = D / "books-state"
    if not root.is_dir():
        return marks
    for state in root.glob("*/state.json"):
        try:
            j = json.loads(state.read_text(encoding="utf-8") or "{}")
        except (OSError, ValueError):
            continue
        for iid, p in (j.get("pos") or {}).items():
            if isinstance(p, dict):
                marks[iid] = max(marks.get(iid, 0), int(p.get("at") or 0))
        for iid, flag in ((j.get("prefs") or {}).get("read") or {}).items():
            if flag:
                marks[iid] = max(marks.get(iid, 0), 1)
    return marks


def _magnet(h: str, name: str) -> str:
    h = str(h or "").strip().lower()
    if len(h) not in (40, 64) or any(c not in "0123456789abcdef" for c in h):
        return ""
    return f"magnet:?xt=urn:btih:{h}&dn={urllib.parse.quote(name or 'download')}"


def _manga(marks: dict[str, int], warn: list[str]) -> list[dict[str, Any]]:
    try:
        import manga
        rows = []
        for s in (manga.downloaded().get("series") or []):
            chapters = []
            for c in s.get("items") or []:
                chapters.append({"chapter": c.get("chapter", ""), "name": c.get("name", ""),
                                 "rel": c.get("path", ""), "old_iid": c.get("iid", ""),
                                 "last_read_at": marks.get(c.get("iid", ""), 0)})
            chapters.sort(key=lambda c: c["last_read_at"], reverse=True)
            rows.append({"mid": s.get("mid") or s.get("id"), "title": s.get("title", ""),
                         "status": s.get("status", ""), "chapters": chapters,
                         "last_read_chapter": chapters[0]["chapter"] if chapters and chapters[0]["last_read_at"] else ""})
        return rows
    except Exception as e:  # noqa: BLE001 - one integration must not kill the backup
        warn.append(f"manga list unavailable: {e}"[:160])
        return []


def _books(marks: dict[str, int], warn: list[str]) -> list[dict[str, Any]]:
    try:
        import server_app
        rows = []
        for b in (server_app.library.scan("books", False) or []):
            iid = b.get("id", "")
            rows.append({"old_iid": iid, "root": b.get("root", ""), "rel": b.get("name", ""),
                         "name": Path(b.get("name", "")).name, "title": b.get("title", ""),
                         "ext": b.get("ext", ""), "size": b.get("size", 0),
                         "read_at": marks.get(iid, 0)})
        return rows
    except Exception as e:  # noqa: BLE001
        warn.append(f"books list unavailable: {e}"[:160])
        return []


def _torrents(warn: list[str]) -> list[dict[str, Any]]:
    try:
        import routes_torrents
        rows = []
        for t in (routes_torrents.client().torrents() or []):
            rows.append({"hash": t.get("hash", ""), "magnet": _magnet(t.get("hash", ""), t.get("name", "")),
                         "name": t.get("name", ""), "category": t.get("category", ""),
                         "save_path": t.get("save_path", ""), "done": bool(t.get("done"))})
        return rows
    except Exception as e:  # noqa: BLE001
        warn.append(f"torrent list unavailable: {e}"[:160])
        return []


def _arr_clients(warn: list[str]) -> dict[str, Any]:
    try:
        import arr
        import integrations
        cfg = integrations.Integrations(D / "integrations.json")
        out: dict[str, Any] = {}
        for app in ("radarr", "sonarr"):
            info = cfg.get(app) or {}
            if not info.get("url") or not info.get("api_key"):
                warn.append(f"{app} not connected")
                continue
            try:
                out[app] = arr.Arr(app, str(info["url"]), str(info["api_key"])).all()
            except Exception as e:  # noqa: BLE001
                warn.append(f"{app} list unavailable: {e}"[:160])
        return out
    except Exception as e:  # noqa: BLE001
        warn.append(f"arr list unavailable: {e}"[:160])
        return {}


def _jellyfin_progress(warn: list[str]) -> list[dict[str, Any]]:
    """2026-11-23: what was watched and where each film / episode stopped - matched by name, year and SxE on a new
    install (Jellyfin's own ids change when the library is rebuilt)."""
    try:
        import routes_jellyfin
        jf = routes_jellyfin.client()
        uid = jf._user_id()
        rows: dict[str, dict[str, Any]] = {}
        for flt in ("IsPlayed", "IsResumable"):   # two calls: several filters in one call mean "all of them"
            start = 0
            while True:
                page = jf.http.call(f"/Users/{uid}/Items?Recursive=true&IncludeItemTypes=Movie,Episode&Fields=ProviderIds"
                                    f"&Filters={flt}&StartIndex={start}&Limit=500") or {}
                items = page.get("Items") or []
                for i in items:
                    ud = i.get("UserData") or {}
                    rows[str(i.get("Id"))] = {"type": i.get("Type"), "name": i.get("Name"), "year": i.get("ProductionYear"),
                                              "series": i.get("SeriesName"), "season": i.get("ParentIndexNumber"),
                                              "episode": i.get("IndexNumber"), "ids": i.get("ProviderIds") or {},
                                              "played": bool(ud.get("Played")),
                                              "position_s": int((ud.get("PlaybackPositionTicks") or 0) // 10_000_000)}
                start += len(items)
                if not items or start >= int(page.get("TotalRecordCount") or 0):
                    break
        return list(rows.values())
    except Exception as e:  # noqa: BLE001
        warn.append(f"Jellyfin progress unavailable: {e}"[:160])
        return []


def _progress_files(warn: list[str]) -> dict[str, Any]:
    """The small state files that hold progress: reading positions (books + manga), followed manga, Watched / long
    storage, media positions. Copied as they are, so a restore can put them back."""
    out: dict[str, Any] = {}
    for rel in ("manga.json", "longstore.json"):
        try:
            out[rel] = json.loads((D / rel).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    for folder in ("books-state", "media-progress"):
        root = D / folder
        if root.is_dir():
            for f in root.rglob("*.json"):
                try:
                    out[f"{folder}/{f.relative_to(root).as_posix()}"] = json.loads(f.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    warn.append(f"could not read {folder}/{f.name}")
    return out


def build(out: Path | None = None) -> dict[str, Any]:
    """Generate the manifest file (default: beside config.toml) and return the document."""
    out = Path(out) if out else D / "rebuild-lists.json"
    warn: list[str] = []
    marks = _read_marks()
    clients = _arr_clients(warn)
    movies = [{"app": "radarr", "id": i.get("id"), "tmdbId": i.get("tmdbId"), "title": i.get("title", ""),
               "year": i.get("year"), "monitored": i.get("monitored"), "has_file": i.get("has_file")}
              for i in clients.get("radarr", [])]
    series_rows = [{"app": "sonarr", "id": i.get("id"), "tvdbId": i.get("tvdbId"), "title": i.get("title", ""),
                    "year": i.get("year"), "monitored": i.get("monitored"), "has_file": i.get("has_file"),
                    "tags": i.get("tags", [])}
                   for i in clients.get("sonarr", [])]
    doc = {
        "version": 2,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "purpose": "names/ids/magnets only - follow/download these again after a reinstall",
        "categories": {
            "manga": _manga(marks, warn),
            "books": _books(marks, warn),
            "torrents": _torrents(warn),
            "movies": movies,
            "series": series_rows,
            # Anime is a Sonarr view tagged `anime` (or in the anime torrent category), so it needs no extra
            # service. If a dedicated anime source is added later, this list grows without changing the schema.
            "anime": [i for i in series_rows if "anime" in [str(t).lower() for t in (i.get("tags") or [])]],
        },
        # version 2 (2026-11-23): progress too, so a new install comes back where you were
        "progress": {"jellyfin": _jellyfin_progress(warn), "files": _progress_files(warn)},
        "warnings": warn,
    }
    jsonfile.write_bytes(out, json.dumps(doc, indent=2, ensure_ascii=False).encode())  # never half a list on the pen
    return doc
