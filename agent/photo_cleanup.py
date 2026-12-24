"""Photo clean-up (2026-12-20, owner's pick 10). Looks at the small preview Immich already has of each photo and finds pictures that are almost
the same (taken within ten minutes of each other) and blurry ones. It only lists: the owner chooses, and what is chosen goes to Immich's
bin, where it stays 30 days. The sharpest of a group is marked as the one to keep."""

from __future__ import annotations

import io
import json
import sqlite3
import threading
import time
from datetime import datetime
from typing import Any

from server_config import CONFIG_PATH

DB = CONFIG_PATH.parent / "photo-cleanup.db"
NEAR, APART, BLUR = 7, 600, 22.0            # different bits of 64; seconds; sharpness under this = blurry
_lock = threading.Lock()
_now = {"busy": False, "line": ""}


def _db() -> sqlite3.Connection:
    db = sqlite3.connect(DB, timeout=20)
    db.executescript("CREATE TABLE IF NOT EXISTS photo(id TEXT PRIMARY KEY, name TEXT, taken REAL, hash TEXT, sharp REAL, bytes INTEGER, fav INTEGER, keep INTEGER DEFAULT 0);"
                     "CREATE TABLE IF NOT EXISTS conf(k TEXT PRIMARY KEY, v TEXT);")
    return db


def measure(jpeg: bytes) -> tuple[str, float]:
    """(64-bit look of the picture, sharpness). Sharpness = the strongest tenth of the picture, so a portrait with a soft background is not called blurry."""
    import imagehash
    import numpy as np
    from PIL import Image
    im = Image.open(io.BytesIO(jpeg)).convert("L")
    h = str(imagehash.phash(im))
    im.thumbnail((720, 720))
    a = np.asarray(im, dtype=np.float32)
    lap = np.abs(4 * a[1:-1, 1:-1] - a[:-2, 1:-1] - a[2:, 1:-1] - a[1:-1, :-2] - a[1:-1, 2:])
    k = 24
    b = lap[:lap.shape[0] // k * k, :lap.shape[1] // k * k]
    if not b.size:
        return h, 0.0
    blocks = b.reshape(b.shape[0] // k, k, b.shape[1] // k, k).mean(axis=(1, 3)).ravel()
    return h, round(float(np.sort(blocks)[-max(1, len(blocks) // 10):].mean()), 2)


def _time(a: dict[str, Any]) -> float:
    try:
        return datetime.fromisoformat(str(a.get("localDateTime") or a.get("fileCreatedAt")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def scan(im: Any, most: int = 4000, held: Any = None) -> dict[str, Any]:  # noqa: ANN401 - immich.Immich
    """New photos only; photos deleted in Immich leave the list."""
    with _lock:
        if _now["busy"]:
            return {"line": "already looking"}
        _now.update(busy=True, line="starting")
    db = None
    try:
        db = _db()
        known = {r[0] for r in db.execute("SELECT id FROM photo")}
        seen, new, page = set(), 0, 1
        while True:
            r = (im.http.call("/search/metadata", {"type": "IMAGE", "size": 500, "page": page, "withExif": True}, "POST") or {}).get("assets") or {}
            for a in r.get("items") or []:
                if a.get("isTrashed") or a.get("isArchived"):
                    continue
                seen.add(a["id"])
                if a["id"] in known or new >= most:
                    continue
                if held and held():
                    return {"line": f"paused after {new} photos"}
                try:
                    h, s = measure(im.asset_thumb(a["id"], "preview")[0])
                except Exception:  # noqa: BLE001 - no preview made yet: next time
                    continue
                db.execute("INSERT OR REPLACE INTO photo(id,name,taken,hash,sharp,bytes,fav) VALUES(?,?,?,?,?,?,?)",
                           (a["id"], a.get("originalFileName", ""), _time(a), h, s, int((a.get("exifInfo") or {}).get("fileSizeInByte") or 0), int(bool(a.get("isFavorite")))))
                new += 1
                _now["line"] = f"{new} new photos looked at"
                if new % 50 == 0:
                    db.commit()
            if not r.get("nextPage"):
                break
            page = int(r["nextPage"])
        if seen:
            db.executemany("DELETE FROM photo WHERE id=?", [(x,) for x in known - seen])
        db.execute("INSERT OR REPLACE INTO conf VALUES('last',?)", (str(int(time.time())),))
        return {"line": f"{new} new photos looked at"}
    finally:
        if db is not None:
            db.commit()
            db.close()
        _now.update(busy=False, line="")


def groups() -> list[list[dict[str, Any]]]:
    db = _db()
    rows = [dict(zip(("id", "name", "taken", "hash", "sharp", "bytes", "fav"), r)) for r in db.execute("SELECT id,name,taken,hash,sharp,bytes,fav FROM photo WHERE keep=0 AND taken>0 ORDER BY taken")]
    db.close()
    out: list[list[dict[str, Any]]] = []
    used: set[str] = set()
    nums = [int(r["hash"], 16) for r in rows]
    for i, a in enumerate(rows):
        if a["id"] in used:
            continue
        g = [a]
        for j in range(i + 1, len(rows)):
            if rows[j]["taken"] - a["taken"] > APART:
                break
            if rows[j]["id"] not in used and (nums[i] ^ nums[j]).bit_count() <= NEAR:
                g.append(rows[j])
        if len(g) > 1:
            used |= {x["id"] for x in g}
            out.append(sorted(g, key=lambda x: (-x["fav"], -x["sharp"], -x["bytes"])))
    return out[::-1]


def _row(r: dict[str, Any], best: bool = False) -> dict[str, Any]:
    day = time.strftime("%d %b %Y %H:%M", time.localtime(r["taken"])) if r["taken"] else ""
    return {"id": r["id"], "name": r["name"], "thumb": f"/v1/immich/assets/{r['id']}/thumb", "best": best, "bytes": r["bytes"],
            "line": " · ".join(x for x in ("Best one" if best else "", day, f"{r['bytes'] / 1e6:.1f} MB" if r["bytes"] else "") if x)}


def listing(limit: int = 60) -> dict[str, Any]:
    g = groups()
    db = _db()
    n, last = db.execute("SELECT COUNT(*) FROM photo").fetchone()[0], db.execute("SELECT v FROM conf WHERE k='last'").fetchone()
    blur = [dict(zip(("id", "name", "taken", "hash", "sharp", "bytes", "fav"), r)) for r in
            db.execute("SELECT id,name,taken,hash,sharp,bytes,fav FROM photo WHERE keep=0 AND fav=0 AND sharp<? ORDER BY sharp LIMIT 200", (BLUR,))]
    twice = {x["id"] for grp in g for x in grp}
    blur = [b for b in blur if b["id"] not in twice]             # shown once, in its group
    db.close()
    save = sum(x["bytes"] for grp in g for x in grp[1:])
    return {"groups": [[_row(x, i == 0) for i, x in enumerate(grp)] for grp in g[:limit]], "blurry": [_row(b) for b in blur], "photos": n, "group_count": len(g), "blurry_count": len(blur),
            "could_free": f"{save / 1e6:.0f} MB", "now": _now["line"] or (time.strftime("last look %d %b %H:%M", time.localtime(int(last[0]))) if last else "not looked yet")}


def remove(im: Any, ids: list[str]) -> dict[str, Any]:  # noqa: ANN401
    """To Immich's bin (30 days). Only photos from this list, and never a whole group."""
    ids = list(dict.fromkeys(str(i) for i in ids))[:500]
    if not ids:
        raise ValueError("Choose photos first.")
    chosen = set(ids)
    for g in groups():
        if all(x["id"] in chosen for x in g):
            raise ValueError("Keep at least one photo of each group.")
    db = _db()
    try:
        known = {r[0] for r in db.execute(f"SELECT id FROM photo WHERE id IN ({','.join('?' * len(ids))})", ids)}
        if known != chosen:
            raise ValueError("The list has changed. Open it again.")
        im.http.call("/assets", {"ids": ids, "force": False}, "DELETE")
        db.executemany("DELETE FROM photo WHERE id=?", [(i,) for i in ids])
        db.commit()
    finally:
        db.close()
    return {"message": f"{len(ids)} photo{'s' if len(ids) > 1 else ''} moved to the Immich bin. They stay there 30 days."}


def leave(ids: list[str]) -> dict[str, Any]:
    db = _db()
    db.executemany("UPDATE photo SET keep=1 WHERE id=?", [(str(i),) for i in ids[:500]])
    db.commit()
    db.close()
    return {"message": "Kept. They are not shown here again."}
