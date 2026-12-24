"""Photo search: when and where a picture was taken (EXIF), and what is in it (optional local-AI keywords).

`Index.scan()` walks the folders, reads each new or changed picture's date and GPS position, and stores a row in
SQLite. `search()` filters by date range, a map rectangle or distance from a point, and keyword. `Index.next_untagged()`
and `set_tags()` let a background worker add keywords from a small local vision model, one picture at a time.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterable

IMG = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".gif", ".tif", ".tiff", ".bmp"}
TAG_PROMPT = ("List up to 8 short lowercase keywords for this photo: the main objects, the scene and the setting "
              "(for example: sunset, beach, dog, receipt, document, birthday cake, mountains). Reply with the keywords only, separated by commas.")


def _deg(v: Any, ref: str) -> float | None:  # noqa: ANN401
    try:
        d, m, s = (float(x) for x in v)
    except (TypeError, ValueError):
        return None
    out = d + m / 60 + s / 3600
    return -out if ref in ("S", "W") else out


def exif_info(path: Path) -> dict[str, Any]:
    """{"taken": epoch|None, "lat": float|None, "lon": float|None, "w": int, "h": int}"""
    info: dict[str, Any] = {"taken": None, "lat": None, "lon": None, "w": 0, "h": 0}
    try:
        from PIL import Image
        try:  # HEIC when pillow-heif is there
            import pillow_heif  # type: ignore
            pillow_heif.register_heif_opener()
        except Exception:  # noqa: BLE001
            pass
        with Image.open(path) as im:
            info["w"], info["h"] = im.size
            ex = im.getexif()
            when = ex.get_ifd(0x8769).get(0x9003) or ex.get(0x0132)  # DateTimeOriginal, else DateTime
            if when:
                try:
                    info["taken"] = time.mktime(time.strptime(str(when).strip()[:19], "%Y:%m:%d %H:%M:%S"))
                except ValueError:
                    pass
            gps = ex.get_ifd(0x8825)
            if gps and 2 in gps and 4 in gps:
                info["lat"], info["lon"] = _deg(gps[2], gps.get(1, "N")), _deg(gps[4], gps.get(3, "E"))
                if info["lat"] is None or info["lon"] is None or (info["lat"] == 0 and info["lon"] == 0):
                    info["lat"] = info["lon"] = None
    except Exception:  # noqa: BLE001 - not an image Pillow can read: still indexed by file date
        pass
    return info


def haversine_km(a: float, b: float, c: float, d: float) -> float:
    p = math.pi / 180
    h = math.sin((c - a) * p / 2) ** 2 + math.cos(a * p) * math.cos(c * p) * math.sin((d - b) * p / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def photo_id(path: str) -> str:
    return hashlib.sha1(path.encode()).hexdigest()[:16]


class Index:
    def __init__(self, db_path: str | Path) -> None:
        self.db = sqlite3.connect(str(db_path), check_same_thread=False, timeout=30)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS p (id TEXT PRIMARY KEY, path TEXT, owner TEXT, taken REAL, lat REAL, lon REAL, w INTEGER, h INTEGER,
                                          size INTEGER, mtime REAL, tags TEXT DEFAULT '', tagged INTEGER DEFAULT 0);
            CREATE INDEX IF NOT EXISTS p_taken ON p(taken); CREATE INDEX IF NOT EXISTS p_owner ON p(owner);""")
        self.db.commit()

    def scan(self, roots: Iterable[tuple[str, Path]], budget_s: float = 120) -> dict[str, int]:
        """`roots`: (owner, folder). New or changed pictures are read; deleted ones are dropped."""
        t0, new, gone = time.time(), 0, 0
        roots = [(o, Path(r)) for o, r in roots if Path(r).is_dir()]     # an unplugged disk must not wipe its rows and keywords
        seen: set[str] = set()
        known = {r[0]: (r[1], r[2]) for r in self.db.execute("SELECT path, mtime, size FROM p")}
        for owner, root in roots:
            for dp, dn, fn in os.walk(root):
                dn[:] = [d for d in dn if not d.startswith(".") and d not in ("_trash", ".trash")]
                for name in fn:
                    if Path(name).suffix.lower() not in IMG or name.startswith("."):
                        continue
                    p = Path(dp, name)
                    sp = str(p)
                    seen.add(sp)
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    if known.get(sp) == (st.st_mtime, st.st_size):
                        continue
                    if time.time() - t0 > budget_s:
                        continue
                    e = exif_info(p)
                    self.db.execute("INSERT OR REPLACE INTO p (id,path,owner,taken,lat,lon,w,h,size,mtime,tags,tagged) VALUES (?,?,?,?,?,?,?,?,?,?,"
                                    "COALESCE((SELECT tags FROM p WHERE id=?),''),COALESCE((SELECT tagged FROM p WHERE id=?),0))",
                                    (photo_id(sp), sp, owner, e["taken"] or st.st_mtime, e["lat"], e["lon"], e["w"], e["h"], st.st_size, st.st_mtime,
                                     photo_id(sp), photo_id(sp)))
                    new += 1
        inside = tuple(str(r).rstrip("/") + "/" for _, r in roots)
        for sp in set(known) - seen:
            if sp.startswith(inside):
                self.db.execute("DELETE FROM p WHERE path=?", (sp,))
                gone += 1
        self.db.commit()
        return {"new": new, "gone": gone}

    def get(self, pid: str, owner: str | None = None) -> dict[str, Any] | None:
        r = self.db.execute("SELECT id,path,owner,taken,lat,lon,w,h,tags FROM p WHERE id=?" + (" AND owner=?" if owner else ""),
                            (pid, owner) if owner else (pid,)).fetchone()
        return _row(r) if r else None

    def search(self, owner: str | None = None, start: float | None = None, end: float | None = None, q: str = "",
               box: tuple[float, float, float, float] | None = None, near: tuple[float, float, float] | None = None,
               has_gps: bool = False, limit: int = 120, offset: int = 0) -> list[dict[str, Any]]:
        sql, args = "SELECT id,path,owner,taken,lat,lon,w,h,tags FROM p WHERE 1=1", []
        if owner:
            sql += " AND owner=?"
            args.append(owner)
        if start is not None:
            sql += " AND taken>=?"
            args.append(start)
        if end is not None:
            sql += " AND taken<?"
            args.append(end)
        for word in re.findall(r"[\w'-]+", q.lower())[:6]:
            sql += " AND (tags LIKE ? OR lower(path) LIKE ?)"
            args += [f"%{word}%", f"%{word}%"]
        if box:
            sql += " AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?"
            args += [min(box[0], box[2]), max(box[0], box[2]), min(box[1], box[3]), max(box[1], box[3])]
        if has_gps or near:
            sql += " AND lat IS NOT NULL"
        if not near:  # the database can stop at the page asked for
            return [_row(r) for r in self.db.execute(sql + " ORDER BY taken DESC LIMIT ? OFFSET ?", (*args, int(limit), int(offset)))]
        rows = [_row(r) for r in self.db.execute(sql + " ORDER BY taken DESC", args)]
        rows = [r for r in rows if haversine_km(near[0], near[1], r["lat"], r["lon"]) <= near[2]]
        return rows[offset:offset + limit]

    def clusters(self, owner: str | None, zoom: int, box: tuple[float, float, float, float] | None = None) -> list[dict[str, Any]]:
        """GPS pictures grouped into map cells for the zoom level: [{lat, lon, n, id (a sample)}]."""
        cell = 360 / (2 ** max(1, min(zoom, 18))) / 3
        groups: dict[tuple[int, int], list[dict[str, Any]]] = {}
        for r in self.search(owner, box=box, has_gps=True, limit=100000):
            groups.setdefault((int(r["lat"] // cell), int(r["lon"] // cell)), []).append(r)
        return [{"lat": sum(r["lat"] for r in g) / len(g), "lon": sum(r["lon"] for r in g) / len(g), "n": len(g), "id": g[0]["id"]} for g in groups.values()]

    def stats(self, owner: str | None = None) -> dict[str, int]:
        w = " WHERE owner=?" if owner else ""
        a = (owner,) if owner else ()
        n, gps, tagged = self.db.execute(f"SELECT COUNT(*), COUNT(lat), COALESCE(SUM(tagged),0) FROM p{w}", a).fetchone()  # noqa: S608
        return {"photos": n, "with_place": gps, "tagged": tagged}

    def timeline(self, owner: str | None = None) -> list[dict[str, Any]]:
        """Photos grouped by year / month (a timeline shelf), newest first, from their taken time."""
        groups: dict[str, int] = {}
        for r in self.db.execute("SELECT taken FROM p" + (" WHERE owner=?" if owner else ""), (owner,) if owner else ()):
            key = time.strftime("%Y-%m", time.localtime(r[0] or 0)) if r[0] else "unknown"
            groups[key] = groups.get(key, 0) + 1
        return [{"month": k, "count": v} for k, v in sorted(groups.items(), reverse=True)]

    def recent(self, owner: str | None = None, days: float = 7, limit: int = 50) -> list[dict[str, Any]]:
        """Pictures taken in the last `days` (for a 'recently added' card), newest first."""
        since = time.time() - max(0, float(days)) * 86400
        return self.search(owner, start=since, limit=limit)

    def top_tags(self, owner: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        """The most-used AI keywords and their counts, for a tag-cloud / filter row."""
        counts: dict[str, int] = {}
        for r in self.db.execute("SELECT tags FROM p" + (" WHERE owner=?" if owner else ""), (owner,) if owner else ()):
            for t in (r[0] or "").split(", "):
                if t.strip():
                    counts[t.strip()] = counts.get(t.strip(), 0) + 1
        return [{"tag": k, "count": v} for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[: max(1, min(int(limit), 100))]]

    # -- tags
    def next_untagged(self) -> dict[str, Any] | None:
        r = self.db.execute("SELECT id,path,owner,taken,lat,lon,w,h,tags FROM p WHERE tagged=0 ORDER BY taken DESC LIMIT 1").fetchone()
        return _row(r) if r else None

    def set_tags(self, pid: str, tags: list[str]) -> None:
        self.db.execute("UPDATE p SET tags=?, tagged=1 WHERE id=?", (", ".join(tags), pid))
        self.db.commit()

    def reset_tags(self) -> None:
        self.db.execute("UPDATE p SET tags='', tagged=0")
        self.db.commit()


def _row(r: tuple) -> dict[str, Any]:
    return {"id": r[0], "path": r[1], "owner": r[2], "taken": r[3], "lat": r[4], "lon": r[5], "w": r[6], "h": r[7],
            "tags": [t for t in (r[8] or "").split(", ") if t]}


def parse_tags(text: str, limit: int = 8) -> list[str]:
    """A model's answer -> clean keywords."""
    out: list[str] = []
    text = re.sub(r"^[^:\n]{0,60}\bkeywords?\b[^:\n]*:", "", text.lower())  # "Here are the keywords: a, b"
    for part in re.split(r"[,\n;]", text):
        t = re.sub(r"^[\s\-*\d.)]+|[^a-z0-9 '\-]", "", part).strip()
        if 2 <= len(t) <= 30 and t not in out and not t.startswith(("here", "keywords", "the photo", "this")):
            out.append(t)
    return out[:limit]
