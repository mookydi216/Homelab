"""Uptime history (2026-12-20, owner's pick 26). Once a minute: which services run. Only changes are stored, so months fit in a small file.

up, down, paused (stopped on purpose: game mode, short memory) and off (this server itself was not running). Percentages count only the
time a service should have run: paused and off are shown apart, never as a fault."""

from __future__ import annotations

import sqlite3
import subprocess
import time
from typing import Any

import game_mode_state
from server_config import CONFIG_PATH

DB = CONFIG_PATH.parent / "uptime.db"
GAP = 240                                   # no sample for this long = the server was off
KEEP = 400 * 86400


def _db() -> sqlite3.Connection:
    db = sqlite3.connect(DB, timeout=20)
    db.executescript("CREATE TABLE IF NOT EXISTS span(name TEXT, state TEXT, a INTEGER, b INTEGER); CREATE INDEX IF NOT EXISTS s ON span(name, b);")
    return db


def look(docker: Any = None, net: Any = None) -> dict[str, str]:  # noqa: ANN401
    out = {"Homelab server": "up"}
    try:
        text = docker() if docker else subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}\t{{.State}}\t{{.Status}}"], capture_output=True, text=True, timeout=30, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return {**out, "Docker": "down"}
    out["Docker"] = "up"
    held = game_mode_state.held()
    for ln in text.splitlines():
        name, st, status = (ln.split("\t") + ["", ""])[:3]
        if st == "created":
            continue
        out[name] = ("down" if "unhealthy" in status else "up") if st == "running" else "paused" if name in held or st == "paused" else "down"
    return {**out, "Internet": "up" if (net or _net)() else "down"}


def _net() -> bool:
    import socket
    for host in ("1.1.1.1", "9.9.9.9"):
        try:
            socket.create_connection((host, 443), 3).close()
            return True
        except OSError:
            pass
    return False


def note(now: dict[str, str], t: float | None = None) -> None:
    t = int(t or time.time())
    db = _db()
    with db:
        for name, st in now.items():
            last = db.execute("SELECT rowid, state, b FROM span WHERE name=? ORDER BY b DESC LIMIT 1", (name,)).fetchone()
            if last and t - last[2] > GAP:
                db.execute("INSERT INTO span VALUES(?,?,?,?)", (name, "off", last[2], t))
                last = None
            if last and last[1] == st:
                db.execute("UPDATE span SET b=? WHERE rowid=?", (t, last[0]))
            else:
                db.execute("INSERT INTO span VALUES(?,?,?,?)", (name, st, last[2] if last else t, t))
        db.execute("DELETE FROM span WHERE b<?", (t - KEEP,))
    db.close()


def tick() -> dict[str, Any]:
    now = look()
    note(now)
    return {"line": f"{sum(v == 'up' for v in now.values())} up"}


def _long(s: float) -> str:
    s = int(s)
    return f"{s // 86400} d {s % 86400 // 3600} h" if s >= 86400 else f"{s // 3600} h {s % 3600 // 60} min" if s >= 3600 else f"{max(1, s // 60)} min"


def _sum(rows: list[tuple[str, int, int]], a: float) -> dict[str, float]:
    out: dict[str, float] = {}
    for st, x, y in rows:
        if y > a:
            out[st] = out.get(st, 0) + y - max(x, a)
    return out


def listing(days: int = 30, t: float | None = None) -> dict[str, Any]:
    t = t or time.time()
    db = _db()
    rows = []
    for (name,) in db.execute("SELECT DISTINCT name FROM span WHERE b>?", (t - 7 * 86400,)).fetchall():
        sp = db.execute("SELECT state, a, b FROM span WHERE name=? AND b>? ORDER BY b", (name, t - days * 86400)).fetchall()
        s = _sum(sp, t - days * 86400)
        want = s.get("up", 0) + s.get("down", 0)
        pct = 100 * s.get("up", 0) / want if want else 100.0
        downs = sum(1 for x in sp if x[0] == "down")
        bits = [f"{pct:.2f} %".replace("100.00", "100"), f"down {downs}x, {_long(s['down'])}" if s.get("down") else "never down"]
        if s.get("paused"):
            bits.append("paused " + _long(s["paused"]))
        if s.get("off"):
            bits.append("server off " + _long(s["off"]))
        rows.append({"name": name, "now": sp[-1][0], "pct": round(pct, 2), "line": sp[-1][0] + " now · " + " · ".join(bits)})
    first = db.execute("SELECT MIN(a) FROM span").fetchone()[0]
    db.close()
    rows.sort(key=lambda r: (r["pct"], r["name"].lower()))
    return {"rows": rows, "since": time.strftime("%d %b %Y", time.localtime(first)) if first else "now", "days": days, "worst": f"{rows[0]['name']} ({rows[0]['pct']} %)" if rows and rows[0]["pct"] < 100 else "none was down"}


def detail(name: str, t: float | None = None) -> dict[str, Any]:
    t = t or time.time()
    db = _db()
    sp = db.execute("SELECT state, a, b FROM span WHERE name=? ORDER BY b", (name,)).fetchall()
    db.close()
    if not sp:
        raise KeyError(name)
    pct = lambda s: round(100 * s.get("up", 0) / ((s.get("up", 0) + s.get("down", 0)) or 1), 2) if s.get("up") or s.get("down") else 100.0  # noqa: E731
    days = []
    for d in range(29, -1, -1):
        a = t - (d + 1) * 86400
        days.append(pct(_sum([(s, max(x, a), min(y, a + 86400)) for s, x, y in sp if x < a + 86400], a)))
    out = {f"d{n}": f"{pct(_sum(sp, t - n * 86400))} %" for n in (1, 7, 30, 90, 365)}
    stops = [{"title": time.strftime("%a %d %b %H:%M", time.localtime(a)), "line": {"down": "down", "paused": "paused on purpose", "off": "the server was off"}[s] + " for " + _long(b - a)} for s, a, b in reversed(sp) if s != "up"][:60]
    return {"name": name, "now": sp[-1][0], **out, "days": days, "stops": stops}
