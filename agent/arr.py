"""Radarr / Sonarr / Lidarr / Prowlarr (the "*arr" apps) through their REST APIs: status, download queue, recently added,
search and add. One small client for all four: they share the same API shape (Radarr/Sonarr /api/v3, Lidarr/Prowlarr
/api/v1, key in the X-Api-Key header)."""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from integrations import Http

API = {"radarr": "/api/v3", "sonarr": "/api/v3", "lidarr": "/api/v1", "lazylibrarian": "/api/v1", "prowlarr": "/api/v1"}
# what each app manages: its list endpoint, lookup endpoint, the id that adds an item, and the add options
ITEM = {
    "radarr": {"list": "/movie", "lookup": "/movie/lookup", "key": "tmdbId", "kind": "movie"},
    "sonarr": {"list": "/series", "lookup": "/series/lookup", "key": "tvdbId", "kind": "series"},
    "lidarr": {"list": "/artist", "lookup": "/artist/lookup", "key": "foreignArtistId", "kind": "artist"},
    # Easy Librarian is a Lidarr fork: same API shape (its own port 5299), own root folder / metadata profile
    "lazylibrarian": {"list": "/author", "lookup": "/artist/lookup", "key": "foreignArtistId", "kind": "author"},
}
APPS = tuple(API)

# Owner request 2026-11-28: normal downloads are compacted after import; a per-title "Higher quality"
# opt-in uses the Ultra-HD profile and a marker file that tells the normalizer to leave that folder alone.
HQ_TAG = "homelab-hq"
HQ_MARKER = ".homelab-hq"
UHD_MARKER = ".homelab-uhd"
# Radarr and Sonarr run in containers: the folder they name (left) is this server's folder (right, services/arr)
HOST_ROOTS = {"/movies/": "~/Movies/", "/tv/": "~/TV/"}
# Owner request 2026-11-29: a quality choice on every download.
#   compact  = 1080p profile, compacted to 1080p H.264 after import (series/anime default)
#   uhd      = 2K/4K profile, compacted at its own resolution with HEVC (film default)
#   original = 2K/4K profile, never compacted (the old "Higher quality" switch)
QUALITIES = ("compact", "uhd", "original")


def _season_no(season: dict[str, Any]) -> int:
    n = season.get("seasonNumber")
    return -1 if n is None else int(n)          # 0 is a real season: the specials


def resolve_quality(app: str, quality: Any = "", high: bool = False) -> str:  # noqa: ANN401
    q = str(quality or "").strip().lower()
    if q not in QUALITIES:
        q = "original" if high else ("uhd" if app == "radarr" else "compact")
    return q


class LazyArr:
    """LazyLibrarian's own HTTP API (query string commands), exposed through the same /v1/arr shape.

    It is NOT actually a Lidarr fork on the wire: `/api?apikey=...&cmd=...` is its API. This small adapter
    keeps the Books page connected without pretending the Lidarr endpoints exist.
    """

    def __init__(self, url: str, api_key: str) -> None:
        self.url = url.rstrip("/")
        self.key = api_key

    def _cmd(self, command: str, **params: Any) -> Any:  # noqa: ANN401
        q = urllib.parse.urlencode({"apikey": self.key, "cmd": command,
                                    **{k: v for k, v in params.items() if v not in (None, "")}})
        req = urllib.request.Request(self.url + "/api?" + q, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 - owner-chosen address
            raw = r.read(8 * 1024 * 1024)
        try:
            return json.loads(raw) if raw.strip() else {}
        except ValueError:
            return {}

    def status(self) -> dict[str, Any]:
        v = self._cmd("getVersion")
        q = self._cmd("getDownloadProgress")
        rows = q.get("Data", []) if isinstance(q, dict) else q
        return {"ok": True, "app": "lazylibrarian", "version": str(v.get("current_version") or ""),
                "issues": [], "queue": len(rows) if isinstance(rows, list) else 0,
                "queue_errors": False, "root_folders": []}

    def queue(self) -> list[dict[str, Any]]:
        q = self._cmd("getDownloadProgress")
        rows = q.get("Data", []) if isinstance(q, dict) else q
        out: list[dict[str, Any]] = []
        for i, r in enumerate(rows if isinstance(rows, list) else []):
            if not isinstance(r, dict):
                continue
            out.append({"id": i, "title": str(r.get("title") or r.get("name") or ""),
                        "release": str(r.get("title") or ""), "detail": str(r.get("BookName") or ""),
                        "status": str(r.get("status") or ""), "state": str(r.get("state") or ""),
                        "progress": float(r.get("progress") or 0), "size": 0, "timeleft": "",
                        "eta": "", "client": "qBittorrent", "messages": []})
        return out

    def recent(self, n: int = 20) -> list[dict[str, Any]]:
        rows = self._cmd("getAllBooks")
        if isinstance(rows, dict):
            rows = rows.get("Data") or []
        items = [r for r in (rows or []) if isinstance(r, dict)]
        items.sort(key=lambda r: str(r.get("BookDate") or r.get("date") or ""), reverse=True)
        out = []
        for r in items[:n]:
            out.append({"id": None, "foreignArtistId": str(r.get("bookid") or ""),
                        "title": str(r.get("BookName") or ""),
                        "year": str(r.get("BookYear") or ""), "overview": str(r.get("BookDesc") or "")[:400],
                        "poster": "", "monitored": True,
                        # LazyLibrarian's "Open"/"Have" = the book is downloaded and in its library (2026-11-29)
                        "has_file": bool(r.get("BookFile")) or str(r.get("Status") or "") in ("Open", "Have"),
                        "added": r.get("BookDate"), "size": 0, "status": r.get("Status"), "in_library": True})
        return out

    def history(self, n: int = 20) -> list[dict[str, Any]]:
        rows = self._cmd("getHistory")
        if isinstance(rows, dict):
            rows = rows.get("Data") or []
        out = []
        for r in (rows or [])[:n]:
            if isinstance(r, dict):
                out.append({"date": r.get("Date") or r.get("date"), "event": r.get("Status") or r.get("event"),
                            "title": r.get("BookName") or r.get("title"), "quality": None})
        return out

    def lookup(self, q: str) -> list[dict[str, Any]]:
        if not str(q or "").strip():
            return []
        rows = self._cmd("findBook", name=str(q).strip()[:100])
        if isinstance(rows, dict):
            rows = rows.get("Data") or []
        out = []
        for r in (rows or []):
            if not isinstance(r, dict):
                continue
            out.append({"id": None, "key": str(r.get("bookid") or r.get("id") or ""),
                        "title": str(r.get("title") or r.get("BookName") or ""),
                        "year": r.get("year") or r.get("BookYear"), "overview": str(r.get("description") or "")[:400],
                        "poster": "", "monitored": True, "has_file": False, "added": None,
                        "size": 0, "status": None, "in_library": False})
        return out

    def add(self, item_id: Any = None, q: str = "", search: bool = True) -> dict[str, Any]:  # noqa: ANN401
        if item_id:
            r = self._cmd("addBook", id=str(item_id))
        elif q.strip():
            r = self._cmd("addAuthor", name=q.strip()[:100], books=str(bool(search)).lower())
        else:
            raise ValueError("send an id or a name")
        return {"added": bool(r.get("Success", True)) if isinstance(r, dict) else True,
                "already": False, "item": {"id": None, "title": str(q or item_id or "")}}

    def search(self, item_id: int) -> dict[str, Any]:
        return {"ok": bool(self._cmd("forceBookSearch", wait="false").get("Success", True))}


def _poster(item: dict[str, Any]) -> str:
    for im in item.get("images") or []:
        if im.get("coverType") in ("poster", "cover"):
            return str(im.get("remoteUrl") or im.get("url") or "")
    return str(item.get("remotePoster") or "")


def _fanart(item: dict[str, Any]) -> str:
    """The wide background picture (for the Anime page's big hero card)."""
    for im in item.get("images") or []:
        if im.get("coverType") == "fanart":
            return str(im.get("remoteUrl") or im.get("url") or "")
    return ""


def _title(item: dict[str, Any]) -> str:
    return str(item.get("title") or item.get("artistName") or "")


def slim(item: dict[str, Any], key: str) -> dict[str, Any]:
    """The few fields a phone list needs."""
    stats = item.get("statistics") or {}
    has = item.get("hasFile")
    if has is None and stats:
        has = (stats.get("episodeFileCount") or stats.get("trackFileCount") or 0) > 0
    return {
        "id": item.get("id"),  # None for a lookup hit that is not in the library yet
        key: item.get(key),
        "title": _title(item),
        "year": item.get("year"),
        "overview": str(item.get("overview") or "")[:400],
        "poster": _poster(item),
        "fanart": _fanart(item),
        "rating": float((item.get("ratings") or {}).get("value") or 0),
        "monitored": item.get("monitored"),
        "has_file": bool(has),
        "added": item.get("added") if item.get("id") else None,  # a lookup hit carries a dummy 0001-01-01 date
        "size": item.get("sizeOnDisk") or stats.get("sizeOnDisk") or 0,
        "status": item.get("status"),
        "next_airing": str(item.get("nextAiring") or ""),   # 2026-12-17 (pick 15): sort by next to air
        "in_library": bool(item.get("id")),
        # Owner request 2026-11-22: a search hit needs a detail page without a second lookup.
        "genres": [str(g) for g in (item.get("genres") or [])][:5],
        "seasons": [{"season_number": s.get("seasonNumber"), "monitored": bool(s.get("monitored"))}
                    for s in (item.get("seasons") or []) if isinstance(s, dict)],
        "episodes": [{"season_number": e.get("seasonNumber"), "episode_number": e.get("episodeNumber"),
                      "title": str(e.get("title") or ""), "air_date": str(e.get("airDate") or ""),
                      "has_file": bool(e.get("hasFile"))} for e in (item.get("episodes") or [])[:80] if isinstance(e, dict)],
    }


class Arr:
    def __init__(self, app: str, url: str, api_key: str, http: Http | None = None) -> None:
        if app not in API:
            raise ValueError("unknown app")
        self.app = app
        self.http = http or Http(url.rstrip("/") + API[app], {"X-Api-Key": api_key}, timeout=60)  # a first catalogue search can take ~30 s

    def status(self) -> dict[str, Any]:
        st = self.http.call("/system/status")
        health = self.http.call("/health")
        out: dict[str, Any] = {"ok": True, "app": self.app, "version": st.get("version"),
                               "issues": [{"type": h.get("type"), "message": h.get("message")} for h in health]}
        if self.app == "prowlarr":
            idx = self.http.call("/indexer")
            out["indexers"] = len(idx)
            out["indexers_enabled"] = sum(1 for i in idx if i.get("enable"))
            out["apps"] = [a.get("name") for a in self.http.call("/applications")]
        else:
            q = self.http.call("/queue/status")
            out["queue"] = q.get("totalCount", 0)
            out["queue_errors"] = bool(q.get("errors"))
            out["root_folders"] = [{"path": r.get("path"), "free": r.get("freeSpace")} for r in self.http.call("/rootfolder")]
        return out

    def prowlarr_search(self, q: str, limit: int = 30, categories: list[int] | None = None) -> list[dict[str, Any]]:
        """Search indexers via Prowlarr. Categories follow Newznab/Torznab (e.g. 1000 console, 4000 PC, 4050 games)."""
        if self.app != "prowlarr":
            raise ValueError("search is only supported for prowlarr")
        term = (q or "").strip()
        if not term:
            return []
        path = "/search?query=" + urllib.parse.quote(term) + "&limit=" + str(max(1, min(limit, 100))) + "&type=search"
        for c in (categories or []):
            path += "&categories=" + str(int(c))
        rows = self.http.call(path)
        out = []
        for r in (rows or []):
            if not isinstance(r, dict):
                continue
            out.append({
                "title": str(r.get("title") or ""),
                "size": int(r.get("size") or 0),
                "seeders": r.get("seeders"),
                "leechers": r.get("leechers"),
                "indexer": r.get("indexer"),
                "indexerId": r.get("indexerId"),
                "guid": r.get("guid"),
                "infoUrl": r.get("infoUrl"),
                "downloadUrl": r.get("downloadUrl"),
                "magnetUrl": r.get("magnetUrl"),
                "publishDate": r.get("publishDate"),
                "categories": [c.get("id") for c in (r.get("categories") or []) if isinstance(c, dict)],
                "protocol": r.get("protocol"),
                "age": r.get("age"),
            })
        return out

    def queue(self) -> list[dict[str, Any]]:
        kind = ITEM[self.app]["kind"]
        inc = {"radarr": "includeMovie", "sonarr": "includeSeries", "lidarr": "includeArtist",
               "lazylibrarian": "includeArtist"}.get(self.app, "includeArtist")
        data = self.http.call(f"/queue?pageSize=50&{inc}=true" + ("&includeEpisode=true" if self.app == "sonarr" else "")
                              + ("&includeAlbum=true" if self.app == "lidarr" else ""))
        out = []
        for r in data.get("records", []):
            size, left = r.get("size") or 0, r.get("sizeleft") or 0
            parent = r.get(kind) or {}
            sub = r.get("episode") or r.get("album") or {}
            out.append({"id": r.get("id"), "title": _title(parent) or r.get("title"), "release": r.get("title"),
                        "detail": sub.get("title") or "", "status": r.get("status"), "state": r.get("trackedDownloadState"),
                        "progress": round(100 * (size - left) / size, 1) if size else 0.0, "size": size, "timeleft": r.get("timeleft"),
                        "eta": r.get("estimatedCompletionTime"), "client": r.get("downloadClient"),
                        "messages": [m for s in r.get("statusMessages") or [] for m in s.get("messages") or []][:3]})
        return out

    def recent(self, n: int = 20) -> list[dict[str, Any]]:
        """Recently added to the library (newest first)."""
        key = ITEM[self.app]["key"]
        items = self.http.call(ITEM[self.app]["list"])
        items.sort(key=lambda i: str(i.get("added") or ""), reverse=True)
        return [slim(i, key) for i in items[:n]]

    def all(self) -> list[dict[str, Any]]:
        """Every library item, not just the newest - used by the backup's rebuild manifest.

        Sonarr tag ids are resolved to labels so the Anime rebuild list can pick out tagged series.
        """
        key = ITEM[self.app]["key"]
        labels: dict[Any, str] = {}
        try:
            for t in (self.http.call("/tag") or []):
                labels[t.get("id")] = str(t.get("label") or "")
        except Exception:  # noqa: BLE001 - tags are optional
            pass
        out = []
        for i in (self.http.call(ITEM[self.app]["list"]) or []):
            row = slim(i, key)
            row["tags"] = [str(labels.get(t, t)).lower() for t in (i.get("tags") or [])]
            out.append(row)
        return out

    def history(self, n: int = 20) -> list[dict[str, Any]]:
        """Latest grabs / imports / failures."""
        data = self.http.call(f"/history?pageSize={int(n)}&sortKey=date&sortDirection=descending")
        return [{"date": r.get("date"), "event": r.get("eventType"), "title": r.get("sourceTitle"),
                 "quality": ((r.get("quality") or {}).get("quality") or {}).get("name")} for r in data.get("records", [])]

    def lookup(self, term: str) -> list[dict[str, Any]]:
        term = term.strip()
        if not term:
            raise ValueError("type what to search for")
        key = ITEM[self.app]["key"]
        hits = self.http.call(ITEM[self.app]["lookup"] + "?term=" + urllib.parse.quote(term))
        return [slim(h, key) for h in hits[:20]]

    _ttl_cache: dict[tuple[str, str], tuple[float, Any]] = {}

    def _cached(self, path: str, ttl: float = 300.0) -> Any:  # noqa: ANN401
        """Review DL-08: root folders / quality profiles / metadata profiles rarely change; read them once per 5 min."""
        import time as _t
        key = (str(getattr(self.http, "base", id(self.http))), path)
        hit = Arr._ttl_cache.get(key)
        if hit and _t.time() - hit[0] < ttl and hit[1]:
            return hit[1]
        val = self.http.call(path)
        Arr._ttl_cache[key] = (_t.time(), val)
        return val

    def _defaults(self, high: bool = False) -> dict[str, Any]:
        roots = self._cached("/rootfolder")
        if not roots:
            raise ValueError(f"{self.app} has no root folder yet")
        profiles = self._cached("/qualityprofile")
        if not profiles:
            raise ValueError(f"{self.app} has no quality profile")
        prefix = str(roots[0].get("path") or "")
        # Compact by default ("HD-1080p"); the in-app Higher quality switch opts into Ultra-HD/4K.
        if high:
            prof = next((p for p in profiles if any(x in str(p.get("name", "")).lower()
                                                     for x in ("ultra", "4k", "remux"))), None)
        else:
            prof = next((p for p in profiles if str(p.get("name", "")).strip().lower() == "hd-1080p"), None)
        prof = prof or next((p for p in profiles if "1080" in str(p.get("name"))), profiles[0])
        out = {"rootFolderPath": prefix, "qualityProfileId": prof["id"]}
        if self.app == "lidarr":
            out["metadataProfileId"] = self._cached("/metadataprofile")[0]["id"]
        return out

    def _tag_ids(self, labels: list[str]) -> list[Any]:
        """Resolve Sonarr tag labels to ids, creating a missing label. Used to keep anime out of the normal series list."""
        wanted = {str(t).strip().lower() for t in labels if str(t).strip()}
        if not wanted:
            return []
        ids = {str(t.get("label") or "").lower(): t.get("id") for t in (self.http.call("/tag") or [])}
        out: list[Any] = []
        for name in wanted:
            tid = ids.get(name)
            if tid is None:
                made = self.http.call("/tag", {"label": name})
                tid = made.get("id") if isinstance(made, dict) else None
            if tid is not None:
                out.append(tid)
        return out

    def _mark_high(self, item: dict[str, Any], marker_name: str = HQ_MARKER) -> None:
        """Leave a small marker in the library folder: never shrink (original) or keep 4K when shrinking (uhd)."""
        path = str(item.get("path") or "")
        if not path or self.app not in ("sonarr", "radarr"):
            return
        for inside, outside in HOST_ROOTS.items():
            if path.startswith(inside) and not Path(inside).is_dir():
                path = outside + path[len(inside):]
        folder = Path(path).expanduser()
        if folder.suffix.lower() in (".mkv", ".mp4", ".m4v", ".avi", ".ts", ".webm"):
            folder = folder.parent
        try:
            folder.mkdir(parents=True, exist_ok=True)
            marker = folder / marker_name
            if not marker.exists():
                marker.write_text("Homelab Higher quality: do not compact this title.\n" if marker_name == HQ_MARKER
                                  else "Homelab 4K compact: keep the resolution when compacting.\n")
        except OSError:
            pass  # a marker failure must never fail the add that already succeeded

    # 2026-11-30 (owner: "add downloading dub"): Sonarr v4 has no language profiles; it picks releases with custom
    # formats. One custom format recognises English-dub / dual-audio release names, and a copy of the normal 1080p
    # profile scores it, so a dub series takes the dub when one exists, a subbed release otherwise, and upgrades to
    # the dub later. Made once, then reused; nothing else in Sonarr changes.
    DUB_FORMAT = "English Dub (Homelab)"
    DUB_PROFILE = "Anime 1080p - English dub (Homelab)"
    DUB_REGEX = r"(?i)\b(eng(lish)?[ ._-]?dub(bed)?|dub(bed)?|dual[ ._-]?audio|multi[ ._-]?audio)\b"

    def _dub_profile_id(self) -> int | None:
        """The quality profile that prefers English-dub releases (created on first use). None if Sonarr refuses."""
        if self.app != "sonarr":
            return None
        try:
            cfs = self.http.call("/customformat") or []
            cf = next((c for c in cfs if c.get("name") == self.DUB_FORMAT), None)
            if cf is None:
                cf = self.http.call("/customformat", {
                    "name": self.DUB_FORMAT, "includeCustomFormatWhenRenaming": False,
                    "specifications": [{"name": "Dub in the release name", "implementation": "ReleaseTitleSpecification",
                                        "negate": False, "required": True,
                                        "fields": [{"name": "value", "value": self.DUB_REGEX}]}]})
            profiles = self.http.call("/qualityprofile") or []
            prof = next((p for p in profiles if p.get("name") == self.DUB_PROFILE), None)
            if prof is None:
                base = next((p for p in profiles if str(p.get("name", "")).strip().lower() == "hd-1080p"), None) \
                    or next((p for p in profiles if "1080" in str(p.get("name"))), profiles[0] if profiles else None)
                if base is None:
                    return None
                body = {k: v for k, v in base.items() if k != "id"}
                body.update(name=self.DUB_PROFILE, upgradeAllowed=True, minFormatScore=0, cutoffFormatScore=100,
                            formatItems=[{"format": cf["id"], "name": self.DUB_FORMAT, "score": 100}])
                prof = self.http.call("/qualityprofile", body)
                Arr._ttl_cache.pop((str(getattr(self.http, "base", id(self.http))), "/qualityprofile"), None)
            return int(prof["id"])
        except Exception:  # noqa: BLE001 - a failed preference must never fail the add that follows
            return None

    def _prefer_dub(self, item: dict[str, Any], labels: list[str]) -> dict[str, Any]:
        """Mark a Sonarr series for English-dub releases (the dub profile + an anime-dub tag); never touches files."""
        pid = self._dub_profile_id()
        if pid is not None:
            item["qualityProfileId"] = pid
        wanted = set(self._tag_ids(labels)) if labels else set()
        item["tags"] = sorted(set(item.get("tags") or []) | wanted)
        return item

    def add(self, ident: Any = None, term: str = "", search: bool = True,
            tags: list[str] | None = None, high: bool = False, quality: str = "", dub: bool = False) -> dict[str, Any]:  # noqa: ANN401
        """Add by id (tmdbId / tvdbId / MusicBrainz artist id) or by search text (the first hit). Already there = no-op."""
        key = ITEM[self.app]["key"]
        if ident in (None, ""):
            hits = self.http.call(ITEM[self.app]["lookup"] + "?term=" + urllib.parse.quote(term.strip())) if term.strip() else []
            if not hits:
                raise ValueError("nothing found for that")
            item = hits[0]
        else:
            q = f"{'tmdb' if self.app == 'radarr' else 'tvdb' if self.app == 'sonarr' else 'lidarr'}:{ident}"
            hits = self.http.call(ITEM[self.app]["lookup"] + "?term=" + urllib.parse.quote(q))
            item = next((h for h in hits if str(h.get(key)) == str(ident)), hits[0] if hits else None)
            if item is None:
                raise ValueError("nothing found for that id")
        if item.get("id"):
            if dub and self.app == "sonarr":
                sid = int(item["id"])
                cur = self.http.call(f"/series/{sid}") or item
                self.http.call(f"/series/{sid}", self._prefer_dub(cur, ["anime-dub"]), method="PUT")
                try:   # look for the dub now instead of waiting for the next RSS sync
                    self.http.call("/command", {"name": "SeriesSearch", "seriesId": sid})
                except Exception:  # noqa: BLE001
                    pass
                item = cur
            return {"added": False, "already": True, "item": slim(item, key)}
        q = resolve_quality(self.app, quality, high)
        high = q == "original"
        labels = [str(t) for t in (tags or []) if str(t).strip()]
        if high and self.app in ("sonarr", "radarr") and HQ_TAG not in [x.lower() for x in labels]:
            labels.append(HQ_TAG)
        if dub and self.app == "sonarr" and "anime-dub" not in [x.lower() for x in labels]:
            labels.append("anime-dub")   # 2026-11-30: remember this anime should be followed in English
        body = {**item, **self._defaults(q != "compact"), "monitored": True}
        if self.app == "radarr":
            body.update(minimumAvailability="released", addOptions={"searchForMovie": bool(search)})
        elif self.app == "sonarr":
            body.update(seasonFolder=True, addOptions={"searchForMissingEpisodes": bool(search), "monitor": "all"})
            if dub:
                pid = self._dub_profile_id()
                if pid is not None:
                    body["qualityProfileId"] = pid
            if labels:
                body["tags"] = self._tag_ids(labels)
            if labels and "anime" in [x.lower() for x in labels]:
                # 2026-11-23: anime releases use absolute episode numbers; only the "anime" type matches them
                body["seriesType"] = "anime"
        elif self.app == "lidarr":
            body.update(addOptions={"searchForMissingAlbums": bool(search), "monitor": "all"})
        else:
            body.update(addOptions={"searchForMissingBooks": bool(search), "monitor": "all"})
        if labels and self.app == "radarr":
            body["tags"] = self._tag_ids(labels)
        made = self.http.call(ITEM[self.app]["list"], body)
        if high:
            self._mark_high(made)
        elif q == "uhd" and self.app == "sonarr":
            self._mark_high(made, UHD_MARKER)
        return {"added": True, "already": False, "high": bool(high), "quality": q, "item": slim(made, key)}

    def get_season(self, ident: Any = None, term: str = "", season: int = 1,
                   tags: list[str] | None = None, high: bool = False, quality: str = "", dub: bool = False) -> dict[str, Any]:  # noqa: ANN401
        """Sonarr: get ONE season of a show (owner request 2026-11-23). Adds the show with nothing monitored when it
        is new, then monitors only that season's episodes and searches for that season. Other seasons stay as they
        were (an existing show keeps what it already had)."""
        if self.app != "sonarr":
            raise ValueError("only series have seasons")
        key = ITEM["sonarr"]["key"]
        if ident in (None, ""):
            hits = self.http.call(ITEM["sonarr"]["lookup"] + "?term=" + urllib.parse.quote(term.strip())) if term.strip() else []
        else:
            hits = self.http.call(ITEM["sonarr"]["lookup"] + "?term=" + urllib.parse.quote(f"tvdb:{ident}"))
        item = next((h for h in hits or [] if ident in (None, "") or str(h.get(key)) == str(ident)), None)
        if item is None:
            raise ValueError("nothing found for that show")
        if not any(_season_no(x) == int(season) for x in item.get("seasons") or []):
            raise ValueError(f"that show has no season {season}")
        q = resolve_quality("sonarr", quality, high)
        high = q == "original"
        labels = [str(t) for t in (tags or []) if str(t).strip()]
        if high and HQ_TAG not in [x.lower() for x in labels]:
            labels.append(HQ_TAG)
        if dub and "anime-dub" not in [x.lower() for x in labels]:
            labels.append("anime-dub")
        added = False
        if not item.get("id"):
            body = {**item, **self._defaults(q != "compact"), "monitored": True, "seasonFolder": True,
                    "seasons": [{**x, "monitored": _season_no(x) == int(season)} for x in item.get("seasons") or []],
                    "addOptions": {"searchForMissingEpisodes": False, "monitor": "none"}}
            if labels:
                body["tags"] = self._tag_ids(labels)
                if "anime" in [x.lower() for x in labels]:
                    body["seriesType"] = "anime"
            if dub:
                pid = self._dub_profile_id()
                if pid is not None:
                    body["qualityProfileId"] = pid
            item = self.http.call(ITEM["sonarr"]["list"], body)
            added = True
        sid = int(item["id"])
        cur = self.http.call(f"/series/{sid}") or item
        if dub:
            # An already-followed anime can still be switched to English-dub releases. Tags/profiles only guide
            # future downloads; nothing already on disk is changed or removed.
            cur = self._prefer_dub(cur, labels)
        if q != "compact":
            cur["qualityProfileId"] = self._defaults(True)["qualityProfileId"]
            wanted = set(self._tag_ids(labels)) if labels else set()
            cur["tags"] = sorted(set(cur.get("tags") or []) | wanted)
        cur["monitored"] = True
        cur["seasons"] = [{**x, "monitored": True if _season_no(x) == int(season) else bool(x.get("monitored")) and not added}
                          for x in cur.get("seasons") or []]
        self.http.call(f"/series/{sid}", cur, method="PUT")
        eps = self.http.call(f"/episode?seriesId={sid}&seasonNumber={int(season)}") or []
        if eps:
            self.http.call("/episode/monitor", {"episodeIds": [e["id"] for e in eps], "monitored": True}, method="PUT")
        self.http.call("/command", {"name": "SeasonSearch", "seriesId": sid, "seasonNumber": int(season)})
        if high:
            self._mark_high(cur)
        elif q == "uhd":
            self._mark_high(cur, UHD_MARKER)
        return {"added": added, "season": int(season), "episodes": len(eps),
                "high": bool(high), "quality": q, "item": slim(cur, key)}

    def get_episode(self, episode_id: int) -> dict[str, Any]:
        """Sonarr: get ONE episode (2026-12-14, owner: "episodes not downloaded yet show a status and a button to
        download"). Monitors just that episode (relayed ones were unmonitored) and searches for it."""
        ep = self.http.call(f"/episode/{int(episode_id)}") or {}
        if not ep.get("id"):
            raise ValueError("that episode is not in Sonarr")
        self.http.call("/episode/monitor", {"episodeIds": [int(episode_id)], "monitored": True}, method="PUT")
        self.http.call("/command", {"name": "EpisodeSearch", "episodeIds": [int(episode_id)]})
        return {"ok": True, "season": ep.get("seasonNumber"), "episode": ep.get("episodeNumber"), "title": str(ep.get("title") or "")}

    def search(self, item_id: int) -> dict[str, Any]:
        """Look for a download again (an item already in the library)."""
        # Easy Librarian is a Lidarr fork: its "search again" command uses the same artist id. Leaving it out
        # used to raise a KeyError on the Book downloads page.
        cmd = {"radarr": {"name": "MoviesSearch", "movieIds": [int(item_id)]},
               "sonarr": {"name": "SeriesSearch", "seriesId": int(item_id)},
               "lidarr": {"name": "ArtistSearch", "artistId": int(item_id)},
               "lazylibrarian": {"name": "ArtistSearch", "artistId": int(item_id)}}[self.app]
        r = self.http.call("/command", cmd)
        return {"ok": True, "command": r.get("id")}

    # Prowlarr's own search (2.83 app "Search all indexers"): every enabled indexer at once, newest first.
    # Owner request 2026-11-21: anime is its own download category, in the same style as movies/tv.
    CATEGORY = {"movies": "2000", "tv": "5000", "music": "3000", "books": "7000", "audiobooks": "3030",
                "anime": "8000", "": ""}
    # Owner request 2026-11-22: the phone search must finish in ~15 s. Some indexers take minutes; waiting for all of
    # them is worse than showing the local library and a clear "Prowlarr didn't answer" message.
    SEARCH_TIMEOUT = 12

    _idx_cache: tuple[float, list[dict[str, Any]]] = (0.0, [])

    _search_pool: Any = None

    def _indexers_for(self, cat: str) -> list[int]:
        """Enabled indexers whose categories include `cat` (or a sub-category of it); cached for 10 minutes."""
        import time as _t
        at, rows = Arr._idx_cache
        if _t.time() - at > 600 or not rows:
            # Review API-02: a 3 s cap (was the 60 s default) and keep the last good list when Prowlarr is slow,
            # so the 13 s search deadline is never spent waiting for the indexer list itself.
            h = Http(self.http.base, self.http.headers, timeout=3) if isinstance(self.http, Http) else self.http
            try:
                fresh = h.call("/indexer") or []
            except Exception:  # noqa: BLE001
                fresh = []
            if fresh:
                rows = fresh
                Arr._idx_cache = (_t.time(), rows)
            elif rows:
                Arr._idx_cache = (_t.time() - 540, rows)   # stale but usable; retry in a minute
        out = []
        for i in rows:
            if not i.get("enable"):
                continue
            cats = (i.get("capabilities") or {}).get("categories") or []
            ids = {int(c.get("id", 0)) for c in cats} | {int(sc.get("id", 0)) for c in cats for sc in (c.get("subCategories") or [])}
            want = {int(cat), int(cat) // 1000 * 1000} if cat else set()   # e.g. 3030 audiobooks: 3030 or its parent 3000
            if not cat or ids & want or any(int(cat) <= x < int(cat) // 1000 * 1000 + 1000 for x in ids if x // 1000 == int(cat) // 1000 and int(cat) % 1000 == 0):
                out.append(int(i["id"]))
        return out

    def _search_each(self, params: dict[str, Any], cat: str) -> list[dict[str, Any]]:
        from concurrent.futures import ThreadPoolExecutor, wait
        ids = self._indexers_for(cat)
        if not ids:
            return []

        def one(iid: int) -> list[dict[str, Any]]:
            h = Http(self.http.base, self.http.headers, timeout=self.SEARCH_TIMEOUT) if isinstance(self.http, Http) else self.http
            try:
                return h.call("/search?" + urllib.parse.urlencode({**params, "indexerIds": iid})) or []
            except Exception:  # noqa: BLE001 - one slow or broken site never spoils the rest
                return []
        # Review API-02/DL-04: one shared, bounded pool instead of a new 8-thread pool per search that was never
        # joined. Every call carries its own SEARCH_TIMEOUT, so a slow site frees its thread by itself.
        if Arr._search_pool is None:
            Arr._search_pool = ThreadPoolExecutor(max_workers=12, thread_name_prefix="prowlarr")
        futs = [Arr._search_pool.submit(one, i) for i in ids]
        done, pending = wait(futs, timeout=self.SEARCH_TIMEOUT - 1)   # answer before the route's 13 s deadline
        for f in pending:
            f.cancel()   # not started yet: drop it
        return [r for f in done for r in (f.result() or [])]

    def find(self, q: str, kind: str = "") -> list[dict[str, Any]]:
        """Results as the app shows them, plus `link` (magnet or Prowlarr's download link) the server keeps."""
        if self.app != "prowlarr":
            raise ValueError("only Prowlarr searches every indexer")
        params = {"query": q[:120], "type": "search", "limit": 100}
        if self.CATEGORY.get(kind):
            params["categories"] = self.CATEGORY[kind]
        out = []
        # 2026-11-22: one combined search waited ~100 s on indexers that don't carry the category (they answer 400
        # and Prowlarr retries); asking only the indexers that support it, all at once, takes ~1 s.
        found = self._search_each(params, self.CATEGORY.get(kind, ""))
        for r in found:
            link = r.get("magnetUrl") or r.get("downloadUrl") or ""
            if not link:
                continue
            out.append({"title": r.get("title", ""), "size": r.get("size", 0), "seeders": r.get("seeders"), "leechers": r.get("leechers"),
                        "indexer": r.get("indexer", ""), "age_days": r.get("age"), "protocol": r.get("protocol", ""),
                        "categories": [c.get("name") for c in r.get("categories", []) if isinstance(c, dict)][:2], "link": link})
        out.sort(key=lambda x: (x["seeders"] or 0), reverse=True)
        return out

    def remove(self, item_id: int, files: bool = False) -> dict[str, Any]:
        self.http.call(f"{ITEM[self.app]['list']}/{int(item_id)}?deleteFiles={'true' if files else 'false'}", method="DELETE")
        return {"ok": True}


# --------------------------------------------------------------------------- status helpers
APP_LABELS = {"radarr": "Movies (Radarr)", "sonarr": "TV (Sonarr)", "lidarr": "Music (Lidarr)",
              "lazylibrarian": "Books (Easy Librarian)", "prowlarr": "Indexers (Prowlarr)"}


def app_label(app: str) -> str:
    """A friendly name for an *arr app, for a settings row."""
    return APP_LABELS.get(str(app), str(app or "unknown").title())


def app_kind(app: str) -> str:
    """The kind of media an *arr app manages."""
    return ITEM.get(str(app), {}).get("kind", "indexers" if app == "prowlarr" else "unknown")


def item_line(item: dict[str, Any]) -> str:
    """One line for a library item from slim(): title, year and whether its file is present."""
    i = item or {}
    name = str(i.get("title") or "?")
    year = f" ({i['year']})" if i.get("year") else ""
    state = "on disk" if i.get("has_file") else "wanted"
    return f"{name}{year} - {state}"


def queue_line(row: dict[str, Any]) -> str:
    """One line for a download-queue row: title, percent and status."""
    r = row or {}
    name = str(r.get("title") or r.get("release") or "?")
    pct = float(r.get("progress") or 0)
    state = str(r.get("state") or r.get("status") or "")
    return f"{name} - {pct:.0f}%" + (f" - {state}" if state else "")


def status_line(status: dict[str, Any]) -> str:
    """One-line health for an *arr app: version, queue count and any issues."""
    s = status or {}
    bits = [f"{app_label(s.get('app'))}"]
    if s.get("version"):
        bits.append(f"v{s['version']}")
    if "queue" in s:
        bits.append(f"{s.get('queue', 0)} in queue")
    issues = s.get("issues") or []
    if s.get("queue_errors") or issues:
        bits.append(f"{len(issues) + (1 if s.get('queue_errors') else 0)} issue(s)")
    if s.get("indexers") is not None:
        bits.append(f"{s.get('indexers_enabled', 0)}/{s.get('indexers', 0)} indexers")
    return " · ".join(bits)


# --------------------------------------------------------------------------- status helpers
def health_word(status: dict[str, Any]) -> str:
    """A plain health word for an *arr app: healthy, issues or unknown."""
    s = status or {}
    issues = s.get("issues") or []
    if s.get("queue_errors") or issues:
        return "issues"
    if not s:
        return "unknown"
    return "healthy"


def app_summary(status: dict[str, Any]) -> dict[str, Any]:
    """A status card for an *arr app: version, queue and health."""
    s = status or {}
    queue = int(s.get("queue") or 0)
    issues = len(s.get("issues") or []) + (1 if s.get("queue_errors") else 0)
    return {"app": app_label(s.get("app")), "version": str(s.get("version") or "?"), "queue": queue,
            "issues": issues, "health": health_word(s),
            "text": f"{app_label(s.get('app'))} - {health_word(s)} - {queue} in queue"}


def progress_text(pct: float) -> str:
    """A download's progress as a whole percent, clamped to 0-100."""
    n = max(0, min(100, int(float(pct or 0))))
    return f"{n}%"


def items_summary(items: list[dict[str, Any]]) -> dict[str, Any]:
    """A card for library items: total and how many are on disk vs wanted."""
    rows = items or []
    have = sum(1 for i in rows if i.get("has_file"))
    return {"total": len(rows), "on_disk": have, "wanted": len(rows) - have,
            "text": f"{have} of {len(rows)} on disk"}


def queue_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """A card for the download queue: count, downloading and issues."""
    q = rows or []
    downloading = sum(1 for r in q if str(r.get("state") or r.get("status") or "").lower() == "downloading")
    errors = sum(1 for r in q if str(r.get("state") or r.get("status") or "").lower() in ("error", "failed"))
    return {"total": len(q), "downloading": downloading, "errors": errors,
            "text": f"{len(q)} queued, {downloading} downloading" + (f", {errors} error{'s' if errors != 1 else ''}" if errors else "")}

