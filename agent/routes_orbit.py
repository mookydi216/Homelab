"""Small read-only helpers for the phone app's 2026-12-07 picks (Orbit Picks II):

  GET /v1/upcoming?days=7          {days: [{date, items: [{kind, title, sub, at}]}]}   week strip of releases (Sonarr + Radarr)
  GET /v1/files/smart?kind=        {results: [...file rows]}   big | screens | pdf | week | recent  (no files are moved)
  GET /v1/devices/strip            {devices: [{id, name, kind, level, charging, age}], dongle: {online, line}}

All of them only read local services and the file index: nothing here touches the internet.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import time
from typing import Any

from fastapi import Depends, HTTPException

from server_app import app, auth, locator, manager_auth

SMART = ("big", "screens", "pdf", "week", "recent")


def _arr_calendar(name: str, start: dt.date, end: dt.date) -> list[dict[str, Any]]:
    import routes_arr
    try:
        c = routes_arr.client(name)
        rows = c.http.call(f"/calendar?start={start.isoformat()}&end={end.isoformat()}&unmonitored=false&includeSeries=true") or []
    except Exception:  # noqa: BLE001 - not connected / paused: that app simply adds nothing
        return []
    out = []
    for r in rows if isinstance(rows, list) else []:
        if name == "sonarr":
            when = r.get("airDateUtc") or r.get("airDate") or ""
            series = (r.get("series") or {}).get("title") or ""
            tags = (r.get("series") or {}).get("seriesType") == "anime"
            out.append({"kind": "anime" if tags else "episode", "title": series,
                        "sub": f"S{int(r.get('seasonNumber') or 0):02d}E{int(r.get('episodeNumber') or 0):02d} · {r.get('title') or ''}".strip(" ·"),
                        "at": when})
        else:
            dates = [str(r[k]) for k in ("digitalRelease", "physicalRelease", "inCinemas") if r.get(k)]
            # the one that put the film in this week: its other dates may be months away
            when = next((d for d in dates if start.isoformat() <= d[:10] < end.isoformat()), dates[0] if dates else "")
            out.append({"kind": "film", "title": r.get("title") or "", "sub": str(r.get("year") or ""), "at": when})
    return out


def upcoming(days: int = 7, today: dt.date | None = None,
             fetch: Any = None) -> dict[str, Any]:  # noqa: ANN401
    """Releases grouped by local day, today first. `fetch(name, start, end)` is replaceable for tests."""
    today = today or dt.date.today()
    days = max(1, min(int(days), 14))
    end = today + dt.timedelta(days=days)
    get = fetch or _arr_calendar
    rows = get("sonarr", today, end) + get("radarr", today, end)
    by: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        at = str(r.get("at") or "")
        try:
            d = dt.datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone().date() if "T" in at else dt.date.fromisoformat(at[:10])
        except ValueError:
            continue
        if today <= d < end:
            by.setdefault(d.isoformat(), []).append(r)
    return {"days": [{"date": (today + dt.timedelta(days=i)).isoformat(), "items": by.get((today + dt.timedelta(days=i)).isoformat(), [])}
                     for i in range(days)]}


@app.get("/v1/upcoming", dependencies=[Depends(auth)])
async def upcoming_route(days: int = 7) -> Any:  # noqa: ANN401
    return await asyncio.to_thread(upcoming, days)


def smart_sql(kind: str, now: float | None = None) -> tuple[str, list[Any], str]:
    """(extra WHERE, args, ORDER BY) for one smart folder."""
    now = time.time() if now is None else now
    if kind == "big":
        return "size >= ?", [100 * 1024 * 1024], "size DESC"
    if kind == "screens":
        return "(lname LIKE ? OR lower(rel) LIKE ?)", ["%screenshot%", "%screenshots/%"], "mtime DESC"
    if kind == "pdf":
        return "lname LIKE ?", ["%.pdf"], "mtime DESC"
    if kind == "week":
        return "mtime >= ?", [int(now - 7 * 86400)], "mtime DESC"
    if kind == "recent":
        return "1 = 1", [], "mtime DESC"
    raise ValueError(kind)


@app.get("/v1/files/smart", dependencies=[Depends(manager_auth)])
async def files_smart(kind: str = "recent", limit: int = 120) -> Any:  # noqa: ANN401
    import file_index
    import routes_files
    try:
        where, args, order = smart_sql(kind)
    except ValueError:
        raise HTTPException(400, "kind: " + ", ".join(SMART)) from None
    idx = routes_files.index

    def run() -> dict[str, Any]:
        with idx._con() as c:  # noqa: SLF001 - same module family, read-only
            rows = c.execute(f"SELECT root, rel, name, dir, size, mtime, kind FROM files WHERE dir = 0 AND {where} "
                             f"ORDER BY {order} LIMIT ?", args + [max(1, min(int(limit), 300))]).fetchall()
        return {"results": [file_index._row(r) for r in rows], "kind": kind}  # noqa: SLF001
    return await asyncio.to_thread(run)


@app.get("/v1/devices/strip", dependencies=[Depends(auth)])
async def devices_strip() -> Any:  # noqa: ANN401
    now = time.time()
    devs = []
    for did, e in (locator.state.get("reporters") or {}).items():
        if now - float(e.get("ts") or 0) > 3 * 86400:
            continue
        devs.append({"id": did, "name": e.get("name") or "Device", "kind": e.get("kind") or "",
                     "level": e.get("batt"), "charging": bool(e.get("chg")), "age": int(now - float(e.get("ts") or now))})
    dongle: dict[str, Any] = {}
    try:
        import routes_dongle
        st = routes_dongle._state  # noqa: SLF001 - last known only; no network call here
        dongle = {"found": bool(st.get("ip")), "online": bool(st.get("last")) and bool(st.get("ip"))}
    except Exception:  # noqa: BLE001
        pass
    return {"devices": devs, "dongle": dongle}
