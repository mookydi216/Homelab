"""Local artwork for the phone (owner pick 2026-12-09, Ideas VI 12: "phones never fetch posters from the internet").

  GET /v1/art?u=<poster URL>&w=360   the picture, from (in order):
      1. Sonarr / Radarr's own saved artwork (MediaCover/<id>/<poster|fanart|banner>[-500].jpg), matched to the URL
         through their databases (read-only);
      2. the server's cache (/fast/homelab-hot/art);
      3. the web - only while the data hold is off; the copy is then cached for every device.
  404 when none has it (the phone then falls back to the web itself, as before).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Response

from server_app import app, auth

ARR = Path.home() / "services" / "arr"
CACHE = Path("/fast/homelab-hot/art") if Path("/fast/homelab-hot").is_dir() else Path.home() / ".cache" / "homelab-art"
HOSTS = ("artworks.thetvdb.com", "thetvdb.com", "image.tmdb.org", "static.tvmaze.com", "assets.fanart.tv", "covers.openlibrary.org")
_index: dict[str, Path] = {}
_index_at = 0.0
_lock = threading.Lock()


def _db_images(app_name: str) -> list[tuple[int, str]]:
    db_path = ARR / app_name / f"{app_name}.db"
    if not db_path.is_file():
        return []
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2)
    try:
        if app_name == "sonarr":
            return list(db.execute("select Id, Images from Series"))
        # Radarr v4+: the pictures live on MovieMetadata, the cover folder is named after the Movies id
        return list(db.execute("select m.Id, mm.Images from Movies m join MovieMetadata mm on mm.Id = m.MovieMetadataId"))
    except sqlite3.DatabaseError as e:   # e.g. radarr.db damaged (found 2026-12-09): skip it, keep the rest
        print(f"art: {app_name} database unreadable: {e}", flush=True)
        return []
    finally:
        db.close()


def build_index() -> dict[str, Path]:
    idx: dict[str, Path] = {}
    for app_name in ("sonarr", "radarr"):
        covers = ARR / app_name / "MediaCover"
        for item_id, images in _db_images(app_name):
            try:
                imgs = json.loads(images or "[]")
            except ValueError:
                continue
            for im in imgs:
                url, kind = str(im.get("remoteUrl") or ""), str(im.get("coverType") or "")
                if not url.startswith("http") or not kind:
                    continue
                folder = covers / str(item_id)
                for name in (f"{kind}-500.jpg", f"{kind}.jpg"):
                    if (folder / name).is_file():
                        idx[url] = folder / name
                        break
    return idx


def local_for(url: str) -> Path | None:
    global _index, _index_at
    with _lock:
        if time.time() - _index_at > 1800:
            _index, _index_at = build_index(), time.time()
        p = _index.get(url)
    if p is not None:
        return p
    c = CACHE / (hashlib.sha1(url.encode()).hexdigest() + ".img")
    return c if c.is_file() else None


def _held() -> bool:
    try:
        import net_hold
        return bool(net_hold.held())
    except Exception:  # noqa: BLE001
        return False


def fetch_and_keep(url: str) -> Path | None:
    host = url.split("/")[2].lower() if url.count("/") >= 2 else ""
    if not any(host == h or host.endswith("." + h) for h in HOSTS) or _held():
        return None
    req = urllib.request.Request(url, headers={"User-Agent": "Homelab/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 - poster hosts only (HOSTS)
        data = r.read(8 * 1024 * 1024)
    if not data:
        return None
    CACHE.mkdir(parents=True, exist_ok=True)
    out = CACHE / (hashlib.sha1(url.encode()).hexdigest() + ".img")
    tmp = out.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(out)
    return out


@app.get("/v1/art", dependencies=[Depends(auth)])
async def art(u: str, w: int = 0) -> Any:  # noqa: ANN401
    if not u.startswith("http"):
        raise HTTPException(400, "u: a picture URL")
    p = await asyncio.to_thread(local_for, u)
    if p is None:
        try:
            p = await asyncio.to_thread(fetch_and_keep, u)
        except Exception:  # noqa: BLE001 - the web copy is optional
            p = None
    if p is None:
        raise HTTPException(404, "not on the server")
    data = await asyncio.to_thread(p.read_bytes)
    return Response(data, media_type="image/jpeg", headers={"cache-control": "private, max-age=604800"})
