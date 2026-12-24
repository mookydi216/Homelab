"""Mesh data hub (T1000-E handoff §2.4): what the T1000 Companion app pushes about the mesh - messages,
positions, nodes/telemetry and GPS routes - stored so a phone can be replaced without losing any of it,
and so the web UI / other devices can see it too.

Everything lives in one small SQLite file (`mesh.db`, like `metrics_store.py`'s `metrics.db`) except the
GPX route files and Meshtastic config backups themselves, which go through the normal cloud store
(`cloud.py`) so they count against quota, get trash-restore on delete, and show up next to the owner's
other files if they ever want to look.

Dedupe rules (so a phone that re-sends is always safe), straight from the handoff:
  * positions:  (src, t)
  * messages:   (conv, from, packetId, ts) - re-upserted, so a status change (sent -> delivered) updates
                the row instead of creating a new one
  * nodes:      the node key (`m:<num>` / `p:<id>`)
  * routes:     the route id (same id = replace, because a card sync appends points to the same route)
  * events:     (device, kind, t) - everything else (SOS, check-in, alerts, status, node pings)
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from cloud import CloudError

ROUTES_DIR = "T1000/Routes"
BACKUPS_DIR = "T1000/Backups"
KEEP_BACKUPS = 10
_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")


def _safe_name(s: str) -> str:
    return _SAFE.sub("_", s.strip())[:80] or "route"


def _clean(text: Any, limit: int = 200) -> str:
    """Display text: no NULs/control bytes (card event texts carry fixed-width padding)."""
    return "".join(ch for ch in str(text or "") if ch >= " " or ch == "\n")[:limit]


def _haversine_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    from math import asin, cos, radians, sin, sqrt
    lat1, lon1, lat2, lon2 = radians(a[0]), radians(a[1]), radians(b[0]), radians(b[1])
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371000 * asin(min(1, sqrt(h)))


def gpx_stats(data: bytes) -> dict[str, Any]:
    """Best-effort stats for a GPX file we didn't write ourselves (the owner dropped it in by hand):
    point count, start/end time, and a rough distance from consecutive trkpt coordinates."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return {"points": 0, "distance_m": 0.0, "start": 0, "end": 0}
    ns = {"g": root.tag.split("}")[0].strip("{")} if root.tag.startswith("{") else {"g": ""}
    tag = (lambda n: f"g:{n}") if ns["g"] else (lambda n: n)
    pts = root.findall(f".//{tag('trkpt')}", ns) or root.findall(f".//{tag('wpt')}", ns)
    coords, times = [], []
    for p in pts:
        try:
            coords.append((float(p.attrib["lat"]), float(p.attrib["lon"])))
        except (KeyError, ValueError):
            continue
        t = p.find(tag("time"), ns)
        if t is not None and t.text:
            times.append(t.text)
    dist = sum(_haversine_m(coords[i], coords[i + 1]) for i in range(len(coords) - 1))
    return {"points": len(coords), "distance_m": round(dist, 1),
            "start": times[0] if times else "", "end": times[-1] if times else ""}



# The T1000 Companion app sends each sample as a compact array (TelemetrySample.toJson() in
# T1000E/app/.../data/Models.kt): [time, battery, voltage, chUtil, airUtil, tempC, humidity, pressure].
# Found 2026-11-15: treating it as a dict made every node upload with telemetry fail (HTTP 500).
_TELEMETRY_FIELDS = ("t", "battery", "voltage", "chUtil", "airUtil", "tempC", "humidity", "pressure")


def _telemetry_sample(s: Any, now: int) -> dict[str, Any] | None:
    if isinstance(s, list):
        s = {k: v for k, v in zip(_TELEMETRY_FIELDS, s) if v is not None}
    if not isinstance(s, dict):
        return None
    s = dict(s)
    t = s.get("t", now)
    try:
        t = int(t)
    except (TypeError, ValueError):
        t = now
    if t > 10**12:  # unix milliseconds -> seconds (prune() compares seconds)
        t //= 1000
    s["t"] = t
    return s


class MeshHub:
    def __init__(self, path: str | Path, cloud: Any, owner: Any) -> None:
        self.path = Path(path)
        self.cloud = cloud      # cloud.CloudStore - where GPX/backup files actually live
        self.owner = owner      # callable () -> profile name whose cloud they land in
        self.db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS events (device TEXT, kind TEXT, t INTEGER, data TEXT,
                PRIMARY KEY (device, kind, t));
            CREATE TABLE IF NOT EXISTS positions (src TEXT, t INTEGER, lat REAL, lon REAL,
                alt REAL, acc REAL, batt REAL, device TEXT, PRIMARY KEY (src, t));
            CREATE TABLE IF NOT EXISTS messages (conv TEXT, frm TEXT, p TEXT, ts INTEGER, data TEXT,
                PRIMARY KEY (conv, frm, p, ts));
            CREATE TABLE IF NOT EXISTS nodes (key TEXT PRIMARY KEY, data TEXT,
                first_seen INTEGER, last_heard INTEGER);
            CREATE TABLE IF NOT EXISTS telemetry (key TEXT, t INTEGER, data TEXT, PRIMARY KEY (key, t));
            CREATE TABLE IF NOT EXISTS routes (id TEXT PRIMARY KEY, name TEXT, source TEXT,
                start TEXT, end TEXT, distance_m REAL, points INTEGER, steps INTEGER,
                size INTEGER, sha256 TEXT, uploaded_by TEXT, rel TEXT);
        """)
        self.db.commit()

    # ------------------------------------------------------------------ #1 positions, generic events

    def ingest(self, device: str, events: list[dict[str, Any]]) -> int:
        """Generic events: SOS, check-in, alerts, status, waypoints - anything that isn't a position,
        message or node (those have their own richer routes). Returns how many were new."""
        n = 0
        for e in events:
            t = int(e.get("t", 0))
            kind = str(e.get("kind", ""))
            cur = self.db.execute("INSERT OR IGNORE INTO events VALUES (?,?,?,?)",
                                  (device, kind, t, json.dumps(e)))
            n += cur.rowcount
        self.db.commit()
        return n

    def add_positions(self, device: str, points: list[dict[str, Any]]) -> int:
        n = 0
        for p in points:
            cur = self.db.execute(
                "INSERT OR REPLACE INTO positions VALUES (?,?,?,?,?,?,?,?)",
                (str(p["src"]), int(p["t"]), float(p["lat"]), float(p["lon"]),
                 p.get("alt"), p.get("acc"), p.get("batt"), device))
            n += cur.rowcount
        self.db.commit()
        return n

    def positions(self, src: str = "", since: int = 0) -> list[dict[str, Any]]:
        q = "SELECT src,t,lat,lon,alt,acc,batt FROM positions WHERE t >= ?"
        args: list[Any] = [since]
        if src:
            q += " AND src = ?"
            args.append(src)
        rows = self.db.execute(q + " ORDER BY t", args).fetchall()
        return [{"src": r[0], "t": r[1], "lat": r[2], "lon": r[3], "alt": r[4], "acc": r[5], "batt": r[6]} for r in rows]

    def latest_position(self, src: str = "") -> dict[str, Any] | None:
        r = self.db.execute("SELECT src,t,lat,lon,alt,acc,batt FROM positions" + (" WHERE src = ?" if src else "")
                            + " ORDER BY t DESC LIMIT 1", (src,) if src else ()).fetchone()
        return dict(zip(("src", "t", "lat", "lon", "alt", "acc", "batt"), r)) if r else None

    # ------------------------------------------------------------------ #4 messages

    def add_messages(self, device: str, messages: list[dict[str, Any]]) -> int:
        """Upserts on (conv, from, packetId, ts) - a status change (sent -> delivered) overwrites the row."""
        n = 0
        for m in messages:
            conv, frm, pid, ts = str(m.get("c", "")), str(m.get("f", "")), str(m.get("p", "")), int(m.get("ts", 0))
            if pid not in ("", "0"):
                # The same radio packet heard by two receivers (the phone app, the USB radio, a watch on
                # Bluetooth) gets each one's own receive time, so (conv, from, p, ts) alone would store it
                # twice. Same conv + sender + packet id within 15 min = the same message: keep the first row.
                dup = self.db.execute(
                    "SELECT ts FROM messages WHERE conv=? AND frm=? AND p=? AND ts<>? AND ABS(ts-?)<900000 LIMIT 1",
                    (conv, frm, pid, ts, ts)).fetchone()
                if dup:
                    ts = dup[0]
                    m = {**m, "ts": ts}
            self.db.execute(
                "INSERT OR REPLACE INTO messages VALUES (?,?,?,?,?)",
                (conv, frm, pid, ts, json.dumps({**m, "_device": device})))
            n += 1
        self.db.commit()
        return n

    def messages(self, conv: str = "", since: int = 0, limit: int = 200) -> list[dict[str, Any]]:
        q = "SELECT data FROM messages WHERE ts >= ?"
        args: list[Any] = [since]
        if conv:
            q += " AND conv = ?"
            args.append(conv)
        rows = self.db.execute(q + " ORDER BY ts DESC LIMIT ?", (*args, limit)).fetchall()
        return [json.loads(r[0]) for r in rows][::-1]

    def convs(self) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT conv, COUNT(*), MAX(ts) FROM messages GROUP BY conv ORDER BY MAX(ts) DESC").fetchall()
        out = []
        for conv, count, last_ts in rows:
            last: dict[str, Any] = {}
            row = self.db.execute("SELECT data FROM messages WHERE conv=? ORDER BY ts DESC LIMIT 1", (conv,)).fetchone()
            if row:
                last = json.loads(row[0])
            # "n" is a title only when it is text: in the phone app's ChatMessage JSON it is the SNR.
            given = last.get("title") or (last.get("n") if isinstance(last.get("n"), str) else "")
            out.append({"conv": conv, "title": given or self.conv_title(conv), "count": count, "last_ts": last_ts,
                        "last_text": _clean(last.get("t", ""), 80), "last_from": last.get("f"), "last_mine": bool(last.get("m") is True)})
        return out

    def conv_title(self, conv: str) -> str:
        """A readable name for a conversation id (the T1000 Companion app's own naming, `MeshRepo.convTitle`)."""
        if conv == "events":
            return "Card events"
        if conv == "p:all":
            return "Personal mesh"
        if conv.startswith("p:g:"):
            return "#" + conv[4:]
        if conv.startswith("m:ch:"):
            return "Primary channel" if conv[5:] == "0" else f"Channel {conv[5:]}"
        for prefix, key in (("m:dm:", "m:"), ("p:dm:", "p:")):
            if conv.startswith(prefix):
                node = self.get_node(key + conv[len(prefix):]) or {}
                return str(node.get("l") or node.get("s") or conv[len(prefix):])
        return conv

    # ------------------------------------------------------------------ #5 nodes + telemetry

    def upsert_nodes(self, device: str, nodes: list[dict[str, Any]],
                     telemetry: dict[str, list[dict[str, Any]]] | None = None) -> int:
        now = int(time.time())
        n = 0
        for node in nodes:
            # Found 2026-11-09 writing the MQTT bridge: the real wire format - the Android app's own
            # `NodeEntry.toJson()` (T1000E/app/.../data/Models.kt) - uses "k", not "key". `node["key"]`
            # alone would KeyError/500 on every real app upload; this had never been hit because
            # nothing had exercised node sync against this server yet. Accept both: "key" stays valid
            # for anything that already (correctly, per this method's own prior contract) sends it.
            key = str(node.get("key", node.get("k")))
            row = self.db.execute("SELECT first_seen FROM nodes WHERE key=?", (key,)).fetchone()
            first_seen = row[0] if row else now
            self.db.execute("INSERT OR REPLACE INTO nodes VALUES (?,?,?,?)",
                            (key, json.dumps({**node, "_device": device}), first_seen, now))
            n += 1
        for key, samples in (telemetry or {}).items():
            for s in samples:
                s = _telemetry_sample(s, now)
                if s is None:
                    continue
                self.db.execute("INSERT OR REPLACE INTO telemetry VALUES (?,?,?)",
                                (key, int(s["t"]), json.dumps(s)))
        self.db.commit()
        return n

    def get_node(self, key: str) -> dict[str, Any] | None:
        """A single stored node's data, for a caller that only learned part of it (e.g. a position or
        telemetry packet) and needs to merge into what's already known rather than blanking the rest -
        `upsert_nodes` replaces each row wholesale, it doesn't merge fields itself."""
        row = self.db.execute("SELECT data FROM nodes WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def nodes(self) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT data, first_seen, last_heard FROM nodes ORDER BY last_heard DESC").fetchall()
        out = []
        for data, first_seen, last_heard in rows:
            d = json.loads(data)
            d["first_seen"], d["last_heard"] = first_seen, last_heard
            out.append(d)
        return out

    # ------------------------------------------------------------------ #2 / #3 routes (GPX in the cloud)

    def put_route(self, route_id: str, data: bytes, name: str = "", source: str = "",
                 points: int = 0, distance_m: float = 0.0, steps: int = 0, uploaded_by: str = "") -> dict[str, Any]:
        rel = f"{ROUTES_DIR}/{_safe_name(name or route_id)}-{route_id}.gpx"
        old = self.db.execute("SELECT rel FROM routes WHERE id=?", (route_id,)).fetchone()
        meta = self.cloud.write(self.owner(), rel, data)
        if old and old[0] != rel:                    # renamed: the old file goes only once the new one is stored
            try:
                self.cloud.delete(self.owner(), old[0])
            except CloudError:                       # deleted by hand before
                pass
        stats = gpx_stats(data)
        self.db.execute("INSERT OR REPLACE INTO routes VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (route_id, name or route_id, source, stats["start"], stats["end"],
                         distance_m or stats["distance_m"], points or stats["points"], steps,
                         meta.get("size", len(data)), hashlib.sha256(data).hexdigest(), uploaded_by, rel))
        self.db.commit()
        return self._route_rows("WHERE id=?", route_id)[0]

    _ROUTE_COLS = ("id", "name", "source", "start", "end", "distance_m", "points", "steps", "size", "sha256", "uploaded_by")

    def _route_rows(self, rest: str, *args: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        return [dict(zip(self._ROUTE_COLS, r))
                for r in self.db.execute(f"SELECT {','.join(self._ROUTE_COLS)} FROM routes {rest}", args).fetchall()]

    def routes(self) -> list[dict[str, Any]]:
        """Indexed routes, plus any GPX the owner dropped straight into the cloud folder by hand."""
        indexed = {r[0] for r in self.db.execute("SELECT rel FROM routes").fetchall()}
        out = self._route_rows("ORDER BY end DESC, id DESC")
        try:
            folder = self.cloud.profile_root(self.owner()) / ROUTES_DIR
            for f in sorted(folder.glob("*.gpx")) if folder.is_dir() else []:
                rel = f"{ROUTES_DIR}/{f.name}"
                if rel in indexed:
                    continue
                data = f.read_bytes()
                stats = gpx_stats(data)
                out.append({"id": f"manual-{f.stem}", "name": f.stem, "source": "manual", "start": stats["start"],
                           "end": stats["end"], "distance_m": stats["distance_m"], "points": stats["points"],
                           "steps": 0, "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "uploaded_by": ""})
        except OSError:
            pass
        return out

    def route_gpx(self, route_id: str) -> bytes:
        row = self.db.execute("SELECT rel FROM routes WHERE id=?", (route_id,)).fetchone()
        if row:
            return self.cloud.read(self.owner(), row[0])
        if route_id.startswith("manual-"):
            return self.cloud.read(self.owner(), f"{ROUTES_DIR}/{route_id[len('manual-'):]}.gpx")
        raise FileNotFoundError(route_id)

    def delete_route(self, route_id: str) -> None:
        row = self.db.execute("SELECT rel FROM routes WHERE id=?", (route_id,)).fetchone()
        rel = row[0] if row else (f"{ROUTES_DIR}/{route_id[len('manual-'):]}.gpx" if route_id.startswith("manual-") else None)
        if not rel:
            raise FileNotFoundError(route_id)
        try:
            self.cloud.delete(self.owner(), rel)  # trash-restorable, like any other cloud delete
        except CloudError:
            if not row:
                raise FileNotFoundError(route_id) from None      # deleted by hand before: the listed row still has to go
        self.db.execute("DELETE FROM routes WHERE id=?", (route_id,))
        self.db.commit()

    # ------------------------------------------------------------------ Meshtastic config backups

    def save_backup(self, data: bytes) -> str:
        name = f"{BACKUPS_DIR}/backup-{int(time.time())}-{uuid.uuid4().hex[:6]}.cfg"
        self.cloud.write(self.owner(), name, data)
        try:
            folder = self.cloud.profile_root(self.owner()) / BACKUPS_DIR
            backups = sorted(folder.glob("backup-*.cfg")) if folder.is_dir() else []
            for old in backups[:-KEEP_BACKUPS]:
                old.unlink(missing_ok=True)
        except OSError:
            pass
        return name

    # ------------------------------------------------------------------ summary + retention

    def summary(self, mine: list[str] | tuple[str, ...] = ()) -> dict[str, Any]:
        """`mine`: node keys (`m:<num>`) the owner said are theirs (config `[mesh] my_nodes`, plus the
        server's own USB radio); nodes the phone app flagged `me` count as the owner's too."""
        card_pos = self.latest_position("card")
        phone_pos = self.latest_position("phone")
        unread_sos = self.db.execute(
            "SELECT COUNT(*) FROM events WHERE kind IN ('sos','sos_received')").fetchone()[0]
        node_count = self.db.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
        # "lh" (the node's own last-heard, epoch ms) - not the row's last_heard, which is just when a
        # client last re-uploaded the node (the USB radio re-copies its whole node list every 15 min).
        cutoff = (int(time.time()) - 2 * 3600) * 1000
        heard_2h = self.db.execute(
            "SELECT COUNT(*) FROM nodes WHERE CAST(json_extract(data,'$.lh') AS INTEGER) >= ?", (cutoff,)).fetchone()[0]
        last = self.db.execute("SELECT conv, data FROM messages WHERE conv <> 'events' ORDER BY ts DESC LIMIT 1").fetchone()
        last_message = None
        if last:
            d = json.loads(last[1])
            frm = self.get_node(f"m:{d.get('f')}") or {}
            last_message = {"conv": last[0], "title": self.conv_title(last[0]), "t": _clean(d.get("t", "")), "ts": d.get("ts"),
                            "from": frm.get("l") or frm.get("s") or str(d.get("f", "")), "mine": d.get("m") is True}
        events = [{"kind": "card", "t": _clean(d.get("t", "")), "ts": d.get("ts"), "urgent": bool(d.get("u"))}
                  for d in (json.loads(r[0]) for r in self.db.execute(
                      "SELECT data FROM messages WHERE conv='events' ORDER BY ts DESC LIMIT 5").fetchall())]
        events += [{"kind": k, "t": _clean(json.loads(dt).get("msg") or json.loads(dt).get("text") or k), "ts": t,
                    "urgent": k in ("sos", "sos_received")}
                   for k, t, dt in self.db.execute(
                       "SELECT kind, t, data FROM events WHERE kind IN ('sos','sos_received','checkin','check_in','alert') "
                       "ORDER BY t DESC LIMIT 5").fetchall()]
        events.sort(key=lambda e: int(e.get("ts") or 0), reverse=True)
        wanted = set(mine)
        my_nodes = [n for n in self.nodes() if n.get("k") in wanted or n.get("key") in wanted or n.get("me") is True]
        for n in my_nodes:
            p = self.latest_position(str(n.get("k") or n.get("key")))
            if p and int(p["t"]) > int(n.get("pt") or 0):
                n["la"], n["lo"], n["pt"] = p["lat"], p["lon"], p["t"]
        return {"card_position": card_pos, "phone_position": phone_pos,
               "sos_count": unread_sos, "node_count": node_count, "heard_2h": heard_2h,
               "last_message": last_message, "events": events[:5], "mine": my_nodes}

    def prune(self, messages_days: int = 365, positions_days: int = 90, telemetry_days: int = 30) -> None:
        now = int(time.time())
        for table, col, days in (("messages", "ts", messages_days), ("positions", "t", positions_days), ("telemetry", "t", telemetry_days)):
            cut = now - days * 86400                 # the app sends milliseconds, the card seconds
            self.db.execute(f"DELETE FROM {table} WHERE {col} < ? OR ({col} > 1000000000000 AND {col} < ?)", (cut, cut * 1000))
        self.db.commit()
