"""The morning briefing (briefing.py). Manager devices only.

  GET  /v1/briefing                     a fresh preview: {t, place: {lat, lon} | null, weather: {now_c, min_c, max_c, rain_pct, sky} | null,
                                        health: {disks: [{m, p}], temp, smart_ok, smart_bad}, backups: [{name, ok, age_h, restore_ok}],
                                        downloads: [names filed in the last 24 h], alerts: [texts], documents: n, text}
  GET  /v1/briefing/last                the last one sent {day, t, text, briefing} (or {} )
  GET  /v1/briefing/settings            {enabled, time: "HH:MM", tz, lat, lon}   (lat/lon null = the phone's last position)
  POST /v1/briefing/settings {enabled?, time?, tz?, lat?, lon?}   -> the settings
  POST /v1/briefing/send                build and send it now -> the briefing
At the set time it is sent as an alert {id: "brief:<YYYY-MM-DD>", kind: "briefing", x: "Good morning - ...", actions: [Open]}
(push to the phones, email / Telegram when on), shown for 4 hours.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from typing import Any

from fastapi import Depends, HTTPException

import background
import briefing as br
import extras
from host_monitor import disks, stats
from server_app import ALERT_SOURCES, CFG, CONFIG_PATH, app, backup_plans, current_alerts, locator, manager_auth
from smart import integrations

brief = br.Briefing(CONFIG_PATH.parent / "briefing.json", dict(CFG.get("briefing") or {}))
ALERT_SOURCES.append(brief.alerts)


def _phone_fix() -> tuple[float, float] | None:
    best = None
    for r in (locator.state.get("reporters") or {}).values():
        if r.get("lat") is not None and r.get("lon") is not None and (best is None or r.get("fix_ts", 0) > best.get("fix_ts", 0)):
            best = r
    return (float(best["lat"]), float(best["lon"])) if best else None


def _documents_since(t: float) -> int:
    c = integrations.get("paperless")
    if not c:
        return 0
    try:
        import paperless
        iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
        return int(paperless.Paperless(c["url"], c.get("token", "")).http.call(f"/api/documents/?page_size=1&added__gt={iso}").get("count", 0))
    except Exception:  # noqa: BLE001
        return 0


def facts() -> dict[str, Any]:
    since = time.time() - 86400
    backups = []
    for p in backup_plans.public():
        last = p.get("last") or {}
        sim = extras.sim_log.data.get(p["id"]) or {}
        backups.append({"name": p.get("name") or p["id"], "ok": bool(last.get("ok")),
                        "age_h": round((time.time() - last["t"]) / 3600, 1) if last.get("t") else None,
                        "restore_ok": sim.get("ok") if sim else None})
    try:
        import routes_downloads
        downloads = [r["name"] for r in routes_downloads.sorter.since(since)]
    except Exception:  # noqa: BLE001
        downloads = []
    disk_rows = [{"m": d["m"], "p": d["p"], "n": d.get("n")} for d in stats.data.get("disks", [])]
    if not disk_rows:  # the monitor had not sampled yet (briefing right after a restart): measure the main mounts now
        import shutil
        for m in ("/", *(x for x in ("/home", "/fast") if os.path.ismount(x))):
            try:
                u = shutil.disk_usage(m)
            except OSError:
                continue
            disk_rows.append({"m": m, "p": round(u.used * 100 / u.total, 1)})
    return {"disks": disk_rows, "temp": stats.data.get("temp"),
            "drives": disks.drives, "backups": backups, "downloads": downloads,
            "alerts": [a["x"] for a in current_alerts() if not str(a.get("id", "")).startswith("brief:")], "documents": _documents_since(since)}


def make() -> dict[str, Any]:
    return br.build(facts(), brief.place(_phone_fix), brief.s.get("tz") or "Europe/Lisbon")


def _loop() -> None:
    time.sleep(90)
    while True:
        try:
            day = brief.due()
            if day:
                brief.record(day, make())
        except Exception as e:  # noqa: BLE001
            print(f"briefing: {e}", file=sys.stderr)
        time.sleep(60)


if os.environ.get("HOMELAB_FILES_INDEX", "1") != "0":  # (tests switch background work off)
    background.start(_loop, "briefing")  # review START-04: starts after the server listens


@app.get("/v1/briefing", dependencies=[Depends(manager_auth)])
async def briefing_preview() -> Any:  # noqa: ANN401
    return await asyncio.to_thread(make)


@app.get("/v1/briefing/summary", dependencies=[Depends(manager_auth)])
async def briefing_summary() -> Any:  # noqa: ANN401
    """A tiny status card: status word, weather, worst backup, disk line and things to fix."""
    return br.brief_summary(await asyncio.to_thread(make))


@app.get("/v1/briefing/attention", dependencies=[Depends(manager_auth)])
async def briefing_attention() -> Any:  # noqa: ANN401
    """Plain-language list of things to fix from the latest facts."""
    return {"items": br.needs_attention(await asyncio.to_thread(make))}


@app.get("/v1/briefing/disk-health", dependencies=[Depends(manager_auth)])
async def briefing_disk_health(limit: int = 4) -> Any:  # noqa: ANN401
    """The fullest disks as a compact warning line."""
    return {"line": br.disk_health_line((await asyncio.to_thread(facts)).get("disks"), limit)}


@app.get("/v1/briefing/last", dependencies=[Depends(manager_auth)])
async def briefing_last() -> Any:  # noqa: ANN401
    return brief.last()


@app.post("/v1/briefing/clear", dependencies=[Depends(manager_auth)])
async def briefing_clear() -> Any:  # noqa: ANN401
    """Forget the last briefing, so its alert stops being shown."""
    return brief.clear()


@app.get("/v1/briefing/weather", dependencies=[Depends(manager_auth)])
async def briefing_weather() -> Any:  # noqa: ANN401
    """Just the weather card for the configured / phone place (no disks, backups or downloads)."""
    place = brief.place(_phone_fix)
    if not place:
        return {"line": "Weather: not available", "temp": "", "weather": None}
    try:
        w = await asyncio.to_thread(br.weather, place[0], place[1], brief.s.get("tz") or "Europe/Lisbon")
    except Exception as e:  # noqa: BLE001 - the weather is optional
        return {"line": "Weather: not available", "temp": "", "weather": None, "error": str(e)[:120]}
    return {"line": br.weather_line(w), "temp": br.temperature(w.get("now_c")), "weather": w}


@app.get("/v1/briefing/settings", dependencies=[Depends(manager_auth)])
async def briefing_settings() -> Any:  # noqa: ANN401
    return brief.settings()


@app.post("/v1/briefing/settings", dependencies=[Depends(manager_auth)])
async def briefing_settings_set(body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        return brief.update(body)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from None


@app.post("/v1/briefing/send", dependencies=[Depends(manager_auth)])
async def briefing_send() -> Any:  # noqa: ANN401
    b = await asyncio.to_thread(make)
    brief.record(time.strftime("%Y-%m-%d") + "-now", b)
    return b
