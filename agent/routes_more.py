"""Owner picks of 2026-11-22 ("20 new features"): small server features, each with a panel the phone draws.

  GET  /v1/memories                   photos taken on this day in earlier years (Immich)        - feature 8
  GET  /v1/reports/backups            every backup plan, its last run and its restore test       - feature 9
  GET  /v1/reports/storage            cloud space per account                                    - feature 11
  GET  /v1/library/dupes?kind=        films / music that are probably the same thing twice       - feature 17
  POST /v1/pages/{pid}/to-books       a saved web page into Books as an EPUB ("read it later")   - feature 4
  POST /v1/maps/prefetch {place|lat,lon, km, zoom}  map tiles of an area kept for a trip         - feature 14
  GET  /v1/maps/trips                 the areas kept
Manager devices only.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import html
import json
import math
import os
import re
import threading
import time
import urllib.parse
import urllib.request
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request

import jsonfile
import profiles as profiles_mod
from server_app import ALERT_SOURCES, CONFIG_PATH, app, auth, backup_plans, library, manager_auth, profiles

UA = {"User-Agent": "Homelab-self-hosted/1.0 (personal use)"}


# --------------------------------------------------------------------------- 8 photo memories
def _immich() -> Any:  # noqa: ANN401
    import routes_immich
    return routes_immich.client() if hasattr(routes_immich, "client") else routes_immich.im


@app.get("/v1/memories", dependencies=[Depends(manager_auth)])
async def memories(days: int = 0) -> Any:  # noqa: ANN401
    """On this day: for each earlier year, the photos taken on today's date (± `days`)."""
    def run() -> list[dict[str, Any]]:
        im = _immich()
        today = dt.date.today()

        def year(back: int) -> list[dict[str, Any]]:
            try:
                d = today.replace(year=today.year - back)
            except ValueError:   # 29 Feb
                d = today.replace(year=today.year - back, day=28)
            a = dt.datetime.combine(d - dt.timedelta(days=days), dt.time.min).isoformat() + "Z"
            b = dt.datetime.combine(d + dt.timedelta(days=days), dt.time.max).isoformat() + "Z"
            try:
                r = im.http.call("/search/metadata", {"takenAfter": a, "takenBefore": b, "size": 24, "type": "IMAGE"}, "POST")
            except Exception:  # noqa: BLE001 - a year with nothing / an older Immich
                return []
            items = ((r or {}).get("assets") or {}).get("items") or []
            return [{"name": f"{back} year{'s' if back > 1 else ''} ago · {d.strftime('%d %b %Y')}",
                     "image": f"/v1/immich/assets/{it.get('id')}/thumb", "caption": it.get("originalFileName", ""),
                     "year": d.year} for it in items[:12]]
        with ThreadPoolExecutor(5) as pool:
            return [row for rows in pool.map(year, range(1, 21)) for row in rows]
    try:
        return {"items": await asyncio.to_thread(run)}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Immich: {str(e)[:160]}") from None


# --------------------------------------------------------------------------- 9 backup verification report
@app.get("/v1/reports/backups", dependencies=[Depends(manager_auth)])
async def backup_report() -> Any:  # noqa: ANN401
    import extras
    rows = []
    for p in backup_plans.public():
        last = p.get("last") or {}
        sim = extras.sim_log.data.get(p["id"]) or {}
        age_h = round((time.time() - last["t"]) / 3600, 1) if last.get("t") else None
        ok = bool(last.get("ok")) and (sim.get("ok") is not False)
        rows.append({
            "name": p.get("name") or p["id"], "ok": "✓ fine" if ok else "✕ needs a look",
            "last": (f"{age_h} h ago" if age_h is not None else "never") + (" · OK" if last.get("ok") else " · FAILED" if last else ""),
            "restore": ("restore test passed" if sim.get("ok") else "restore test FAILED" if sim.get("ok") is False else "no restore test yet")
                       + (f" ({time.strftime('%d %b', time.localtime(sim['t']))})" if sim.get("t") else ""),
            "where": str(p.get("repo") or p.get("dest") or ""),
        })
    good = sum(1 for r in rows if r["ok"].startswith("✓"))
    return {"summary": {"plans": len(rows), "good": good, "verdict": "All backups verified" if rows and good == len(rows)
                        else "No backup plans" if not rows else f"{len(rows) - good} plan(s) need a look"}, "items": rows}


# --------------------------------------------------------------------------- 11 storage per account
@app.get("/v1/reports/storage", dependencies=[Depends(manager_auth)])
async def storage_report() -> Any:  # noqa: ANN401
    def gb(n: int | float) -> str:
        return f"{n / 1e9:.1f} GB"
    rows = []
    for p in await asyncio.to_thread(profiles.list):
        q, u = int(p.get("quota") or 0), int(p.get("used") or 0)
        rows.append({"name": p["name"], "used": gb(u), "limit": gb(q) if q else "no limit",
                     "line": f"{gb(u)} of {gb(q) if q else 'no limit'}" + (f" · {u * 100 // q}%" if q else ""), "bytes": u})
    rows.sort(key=lambda r: -r["bytes"])
    return {"items": rows, "total": gb(sum(r["bytes"] for r in rows))}


# --------------------------------------------------------------------------- 17 duplicate films / music
def _norm(s: str) -> str:
    s = re.sub(r"\.(mkv|mp4|avi|m4v|mov|mp3|flac|m4a|ogg|opus|wav)$", "", s.lower())
    s = re.sub(r"[\[(].*?[\])]", " ", s)
    s = re.sub(r"\b(1080p|2160p|720p|480p|x264|x265|h264|h265|hevc|bluray|web-?dl|webrip|hdr|remux|aac|dts|proper|repack)\b", " ", s)
    s = re.sub(r"^\d{1,3}\s*[-.]\s*", "", s)   # track numbers
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


@app.get("/v1/library/dupes", dependencies=[Depends(manager_auth)])
async def library_dupes(kind: str = "movies") -> Any:  # noqa: ANN401
    if kind not in ("movies", "music"):
        raise HTTPException(400, "kind: movies or music")

    def run() -> list[dict[str, Any]]:
        groups: dict[str, list[dict[str, Any]]] = {}
        for it in library.scan(kind):
            key = _norm(it.get("title") or it.get("name") or "")
            year = re.search(r"\b(19|20)\d{2}\b", str(it.get("title", "")) + " " + str(it.get("folder", "")))
            if kind == "movies" and year:
                key += " " + year.group(0)
            if len(key) >= 3:
                groups.setdefault(key, []).append(it)
        out = []
        for key, items in groups.items():
            if len(items) < 2:
                continue
            items.sort(key=lambda i: -int(i.get("size") or 0))
            waste = sum(int(i.get("size") or 0) for i in items[1:])
            out.append({"name": items[0].get("title", key), "count": len(items), "waste_gb": round(waste / 1e9, 2),
                        "line": f"{len(items)} copies · {round(waste / 1e9, 2)} GB could be freed",
                        "files": " | ".join(f"{i.get('folder', '')}/{i.get('title', '')}.{i.get('ext', '')} ({round(int(i.get('size') or 0) / 1e9, 2)} GB)" for i in items)})
        out.sort(key=lambda g: -g["waste_gb"])
        return out[:200]
    return {"items": await asyncio.to_thread(run)}


# --------------------------------------------------------------------------- 4 read it later -> Books
class _Xhtml(HTMLParser):
    """The text of a web page as well-formed XHTML: a book reader refuses an open <br>, a lone & or a missing </p>."""
    KEEP = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "blockquote", "em", "strong", "b", "i", "pre", "code"}
    BLOCKS = KEEP - {"em", "strong", "b", "i", "code", "li"}
    DROP = {"script", "style", "svg", "iframe", "noscript", "head"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.open: list[str] = []
        self.hidden = 0

    def _close(self, tag: str) -> None:
        while self.open:
            t = self.open.pop()
            self.out.append(f"</{t}>")
            if t == tag:
                return

    def handle_starttag(self, tag: str, attrs: Any) -> None:  # noqa: ANN401
        if tag in self.DROP:
            self.hidden += 1
        elif self.hidden:
            return
        elif tag == "br":
            self.out.append("<br/>")
        elif tag in self.KEEP:
            if tag in self.BLOCKS and "p" in self.open:
                self._close("p")
            if tag == "li" and "li" in self.open and not {"ul", "ol"} & set(self.open[len(self.open) - self.open[::-1].index("li"):]):
                self._close("li")
            self.open.append(tag)
            self.out.append(f"<{tag}>")

    def handle_startendtag(self, tag: str, attrs: Any) -> None:  # noqa: ANN401
        if tag == "br":
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag in self.DROP:
            self.hidden = max(0, self.hidden - 1)
        elif not self.hidden and tag in self.open:
            self._close(tag)

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.out.append(html.escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", data), quote=False))


def _xhtml(page: str) -> str:
    p = _Xhtml()
    p.feed(page)
    p.close()
    p._close("")
    return "".join(p.out)


@app.post("/v1/pages/{pid}/to-books", dependencies=[Depends(manager_auth)])
async def page_to_books(pid: str) -> Any:  # noqa: ANN401
    import routes_pages
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,40}", pid):
        raise HTTPException(404, "no such page")

    def run() -> str:
        page = routes_pages.pages.read(routes_pages.OWNER, pid).decode("utf-8", "replace")
        meta_p = routes_pages.pages._path(routes_pages.OWNER, pid, "json")
        meta = json.loads(meta_p.read_text()) if meta_p.exists() else {}
        title = str(meta.get("title") or "Saved page")[:120]
        body = re.search(r"(?is)<body[^>]*>(.*)</body>", page)
        text = _xhtml(body.group(1) if body else page)         # without pictures: inline ones make EPUBs huge
        books = (library.dirs.get("books") or [Path.home() / "Books"])[0] / "Saved pages"
        books.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9 ._-]+", "", title).strip()[:80] or pid
        out = books / f"{safe}.epub"
        title, link = html.escape(title), html.escape(str(meta.get("url", "")))
        x = (f'<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>{title}</title></head>'
             f"<body><h1>{title}</h1><p><em>{link}</em></p>{text}</body></html>")
        with zipfile.ZipFile(out, "w") as z:
            z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
            z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                       '<rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
            z.writestr("content.opf", f'<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">'
                       f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">urn:uuid:{uuid.uuid4()}</dc:identifier>'
                       f'<dc:title>{title}</dc:title><dc:language>en</dc:language></metadata>'
                       '<manifest><item id="c" href="page.xhtml" media-type="application/xhtml+xml"/>'
                       '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/></manifest>'
                       '<spine><itemref idref="c"/></spine></package>')
            z.writestr("nav.xhtml", '<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
                       f'<body><nav epub:type="toc"><ol><li><a href="page.xhtml">{title}</a></li></ol></nav></body></html>')
            z.writestr("page.xhtml", x)
        try:
            library.scan("books", True)
        except Exception:  # noqa: BLE001
            pass
        return out.name
    try:
        name = await asyncio.to_thread(run)
    except FileNotFoundError:
        raise HTTPException(404, "no such page") from None
    return {"ok": True, "message": f"Added to Books › Saved pages: {name}"}


# --------------------------------------------------------------------------- 14 trip maps
TRIPS = CONFIG_PATH.parent / "map-trips.json"
_trip_jobs: dict[str, dict[str, Any]] = {}


_trips_lock = threading.Lock()


def _get_json(req: urllib.request.Request) -> Any:  # noqa: ANN401
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def _tiles_around(lat: float, lon: float, km: float, zmin: int, zmax: int) -> list[tuple[int, int, int]]:
    out = []
    dlat = km / 111.0
    dlon = km / (111.0 * max(0.2, math.cos(math.radians(lat))))
    for z in range(zmin, zmax + 1):
        def xy(la: float, lo: float) -> tuple[int, int]:
            n = 2 ** z
            x = int((lo + 180) / 360 * n)
            y = int((1 - math.asinh(math.tan(math.radians(la))) / math.pi) / 2 * n)
            return max(0, min(n - 1, x)), max(0, min(n - 1, y))
        x0, y1 = xy(lat - dlat, lon - dlon)
        x1, y0 = xy(lat + dlat, lon + dlon)
        out += [(z, x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]
    return out


@app.post("/v1/maps/prefetch", dependencies=[Depends(manager_auth)])
async def maps_prefetch(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """Keep an area's map for a trip: {place?: "Porto", lat?, lon?, km: 10, zoom: 15}. Tiles are kept until removed."""
    place = str(body.get("place") or "").strip()
    try:
        lat, lon = (None if body.get(k) is None else float(body[k]) for k in ("lat", "lon"))
        km = max(1.0, min(float(body.get("km") or 10), 40.0))
        zoom = max(10, min(int(body.get("zoom") or 15), 16))
    except (TypeError, ValueError):
        raise HTTPException(400, "lat, lon, km and zoom must be numbers") from None
    if place and (lat is None or lon is None):
        q = urllib.parse.urlencode({"q": place, "format": "json", "limit": 1})
        req = urllib.request.Request("https://nominatim.openstreetmap.org/search?" + q, headers=UA)
        try:
            hit = await asyncio.to_thread(_get_json, req)
        except (OSError, ValueError) as e:
            raise HTTPException(502, f"the place search did not answer: {str(e)[:120]}") from None
        if not hit:
            raise HTTPException(404, f"could not find {place}")
        lat, lon, place = float(hit[0]["lat"]), float(hit[0]["lon"]), hit[0].get("display_name", place)[:80]
    if lat is None or lon is None:
        raise HTTPException(400, "give a place, or lat and lon")
    tiles = _tiles_around(lat, lon, km, 6, zoom)
    if len(tiles) > 12000:
        raise HTTPException(400, f"that is {len(tiles)} tiles - make the area or the zoom smaller")
    tid = uuid.uuid4().hex[:8]
    job = {"id": tid, "place": place or f"{lat:.3f},{lon:.3f}", "km": km, "zoom": zoom, "total": len(tiles), "done": 0, "running": True}
    _trip_jobs[tid] = job
    import routes_data

    def run() -> None:
        far = time.time() + 10 * 365 * 86400     # mtime in the future: the 14-day cache never drops trip tiles
        for z, x, y in tiles:
            f = routes_data.TILE_DIR / str(z) / str(x) / f"{y}.png"
            try:
                if not f.is_file():
                    req = urllib.request.Request(routes_data._TILE_URL.format(z=z, x=x, y=y), headers=UA)
                    with urllib.request.urlopen(req, timeout=15) as r:
                        data = r.read(500_000)
                    f.parent.mkdir(parents=True, exist_ok=True)
                    jsonfile.write_bytes(f, data)
                    time.sleep(0.05)   # be gentle with the OpenStreetMap tile servers
                os.utime(f, (far, far))
            except Exception:  # noqa: BLE001
                pass
            job["done"] += 1
        job["running"] = False
        with _trips_lock:
            trips = jsonfile.load(TRIPS, [])
            trips.append({k: job[k] for k in ("id", "place", "km", "zoom", "total")} | {"at": time.strftime("%d %b %Y")})
            jsonfile.save(TRIPS, trips)
    threading.Thread(target=run, name=f"trip-{tid}", daemon=True).start()
    return {"ok": True, "message": f"Keeping {len(tiles)} map tiles around {job['place']} - it runs in the background", **job}


@app.get("/v1/maps/trips", dependencies=[Depends(manager_auth)])
async def maps_trips() -> Any:  # noqa: ANN401
    trips = jsonfile.load(TRIPS, [])
    running = [{"place": j["place"], "line": f"downloading {j['done']}/{j['total']} tiles"} for j in _trip_jobs.values() if j["running"]]
    return {"items": running + [{"place": t["place"], "line": f"{t['total']} tiles · {t['km']} km · zoom {t['zoom']} · {t['at']}"} for t in trips]}


# --------------------------------------------------------------------------- review 2 #16: ask for an account
# Someone opens a mini app (or the phone app) on a paired device, fills in a name, a password and what they would like
# (films, music, books, ...). The request waits - and raises an alert - until a manager approves it (with the access
# the manager chooses) or turns it down. The password is kept only until then, in a file only this user can read.
REQUESTS = CONFIG_PATH.parent / "profile-requests.json"
WANTS = {"watch": ["stream"], "books": ["books"], "photos": ["cloud", "media"], "ai": ["ai_local"], "notes": ["notes"],
         "music": ["stream"]}


def _req_load() -> dict[str, Any]:
    return jsonfile.load(REQUESTS, {})


def _req_save(d: dict[str, Any]) -> None:
    jsonfile.save(REQUESTS, d, private=True)


@app.post("/v1/profile/request", dependencies=[Depends(auth)])
async def profile_request(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        name = profiles_mod.check_name(str(body.get("name") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    pw = str(body.get("password") or "")
    if len(pw) < 6:
        raise HTTPException(400, "the password needs at least 6 characters")
    if profiles.exists(name):
        raise HTTPException(409, "that account already exists - sign in instead")
    want = [w for w in (body.get("want") or []) if w in WANTS]
    d = _req_load()
    d[name] = {"password": pw, "want": want, "note": str(body.get("note") or "")[:200], "t": int(time.time()),
               "device": request.headers.get("x-device-id", "")[:40]}
    _req_save(d)
    return {"ok": True, "message": "Asked - a manager approves it, then you can sign in with that name and password."}


@app.get("/v1/manager/profile-requests", dependencies=[Depends(manager_auth)])
async def profile_requests() -> Any:  # noqa: ANN401
    return {"items": [{"name": k, "want": v.get("want", []), "note": v.get("note", ""), "t": v.get("t", 0),
                       "perms": sorted({"view"} | {p for w in v.get("want", []) for p in WANTS[w]})}
                      for k, v in sorted(_req_load().items(), key=lambda kv: kv[1].get("t", 0))]}


@app.post("/v1/manager/profile-requests/{name}", dependencies=[Depends(manager_auth)])
async def profile_request_decide(name: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    d = _req_load()
    req = d.pop(name, None)
    if req is None:
        raise HTTPException(404, "no such request")
    if body.get("approve"):
        perms = body.get("perms") or sorted({"view"} | {p for w in req.get("want", []) for p in WANTS[w]})
        try:
            profiles.create(name, req["password"], perms=perms)
            off = [k for k in ("movies", "series", "anime", "music", "youtube") if k in (body.get("media_off") or [])]
            if "watch" not in req.get("want", []):
                off = sorted(set(off) | {"movies", "series", "anime", "youtube"})
            if "music" not in req.get("want", []):
                off = sorted(set(off) | {"music"})
            profiles.set_media_rules(name, off, [])
        except ValueError as e:
            d[name] = req
            _req_save(d)
            raise HTTPException(400, str(e)) from None
        _req_save(d)
        return {"ok": True, "message": f"Account '{name}' made - they can sign in now."}
    _req_save(d)
    return {"ok": True, "message": f"Turned down '{name}'."}


def _request_alerts() -> list[dict[str, Any]]:
    return [{"id": f"acctreq:{k}", "x": f"Account request: {k} would like " + (", ".join(v.get("want") or []) or "an account")
             + " - approve it in Manager › Accounts"} for k, v in _req_load().items()]


ALERT_SOURCES.append(_request_alerts)
