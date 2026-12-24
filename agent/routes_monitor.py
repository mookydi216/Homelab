"""Monitoring extras: history charts, the dependency map, drive trends, the bit-rot sentinel, restore tests."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request

import extras
import host_monitor
import restore_sim
import sentinel
from routes_cloud import _needs, profile_session
from server_app import app, auth, backup_runner, manager_auth


def _view(request: Request, perm: str) -> None:
    """Owner devices see everything; an account needs the matching switch."""
    if request.headers.get("x-profile-session"):
        _needs(profile_session(request), perm)


# --------------------------------------------------------------------------- history
@app.get("/v1/metrics/series", dependencies=[Depends(auth)])
async def metrics_series(request: Request, days: float = 7, points: int = 168) -> Any:  # noqa: ANN401
    _view(request, "metrics")
    return await asyncio.to_thread(extras.metrics.series, days, points)


@app.get("/v1/metrics/power", dependencies=[Depends(auth)])
async def metrics_power(days: int = 7) -> Any:  # noqa: ANN401
    """2026-12-06 (P7): power use per day (kWh, average and peak watts) plus today's curve and the reading right now."""
    import datetime as dt

    import power_reader
    from server_config import CFG as _C
    price = float((_C.get("power") or {}).get("eur_per_kwh", 0) or 0)
    now = dt.datetime.now()
    midnight = int(dt.datetime(now.year, now.month, now.day).timestamp())

    def work() -> dict[str, Any]:
        rows = []
        for i in range(max(1, min(int(days), 35))):
            a = midnight - i * 86400
            d = extras.metrics.power_day(a, a + 86400 if i else int(now.timestamp()))
            d["day"] = dt.date.fromtimestamp(a).isoformat()
            if price and d["kwh"] is not None:
                d["eur"] = round(d["kwh"] * price, 2)
            rows.append(d)
        today = extras.metrics.series(1, 96)
        live = power_reader.read()
        return {"now": power_reader.best(live), "source": "wall plug" if live.get("plug_w") is not None else
                ("CPU package (RAPL)" if live.get("cpu_w") is not None else ""), "days": rows,
                "today": {"t": today["t"], "watts": today.get("watts", [])}, "price": price,
                "setup": "" if live.get("cpu_w") is not None or live.get("plug_w") is not None else
                "No power sensor yet: install tools/power/homelab-power.service (needs sudo once) or set [power] ha_entity to a smart plug."}
    return await asyncio.to_thread(work)


@app.get("/v1/metrics/disks", dependencies=[Depends(auth)])
async def metrics_disks(request: Request) -> Any:  # noqa: ANN401
    _view(request, "metrics")
    return {"forecast": await asyncio.to_thread(extras.metrics.disk_forecast, 30),
            "series": {m: pts for m, pts in (await asyncio.to_thread(extras.metrics.disk_series, 30)).items()}}


@app.get("/v1/metrics/anomalies", dependencies=[Depends(auth)])
async def metrics_anomalies(request: Request) -> Any:  # noqa: ANN401
    _view(request, "metrics")
    return {"anomalies": await asyncio.to_thread(extras.metrics.anomalies)}


# --------------------------------------------------------------------------- dependency map
@app.get("/v1/deps", dependencies=[Depends(manager_auth)])
async def deps_view() -> Any:  # noqa: ANN401
    g = extras.deps_map.graph()
    status = {n: ("down" if any(a["id"].startswith((f"c:{n}:", f"a:{n}", f"svc:{n}")) for a in extras.held_alerts) else "ok") for n in g}
    return {"layers": extras.deps_map.layers(), "needs": {k: sorted(v) for k, v in g.items()}, "manual": extras.deps_map.manual,
            "auto": extras.deps_map.auto, "ignored": sorted(extras.deps_map.ignore), "held": extras.held_alerts, "status": status}


@app.post("/v1/deps", dependencies=[Depends(manager_auth)])
async def deps_set(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{service, needs: [..]} replaces one service's hand-drawn dependencies; {ignore: name, on: bool} hides a service."""
    try:
        if "ignore" in body:
            extras.deps_map.set_ignored(str(body["ignore"]), bool(body.get("on", True)))
        else:
            extras.deps_map.set_needs(str(body.get("service", "")), [str(x) for x in body.get("needs", [])])
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return {"manual": extras.deps_map.manual}


# --------------------------------------------------------------------------- drive trends
@app.get("/v1/smart/forecast", dependencies=[Depends(auth)])
async def smart_forecast_view(request: Request) -> Any:  # noqa: ANN401
    _view(request, "pc")
    limit = int(host_monitor.CFG.get("reallocated_limit", 100)) if hasattr(host_monitor, "CFG") else 100
    return {"findings": extras.smart_findings(host_monitor.disks, max(limit, 10)), "drives": len(extras.smart_hist.data)}


# --------------------------------------------------------------------------- bit-rot sentinel
def _pairs() -> list[tuple[str, str]]:
    m = getattr(host_monitor, "mirror", None)
    return [(str(s), str(d)) for s, d in getattr(m, "pairs", [])] if m is not None else []


@app.get("/v1/sentinel", dependencies=[Depends(manager_auth)])
async def sentinel_view() -> Any:  # noqa: ANN401
    def work() -> dict[str, Any]:
        plans, pairs = [p["name"] for p in backup_runner.plans.public()], _pairs()
        issues = [{**i, **sentinel.describe(i), "options": extras.sentinel.options(i["path"], extras.mirror_copies(i["path"], pairs), plans)}
                  for i in extras.sentinel.issues()]
        return {"status": extras.sentinel.status(), "config": extras.sentinel_cfg, "running": extras.running.get("sentinel", False), "issues": issues}
    return await asyncio.to_thread(work)


@app.post("/v1/sentinel/config", dependencies=[Depends(manager_auth)])
async def sentinel_config(body: dict[str, Any]) -> Any:  # noqa: ANN401
    roots = body.get("roots")
    if roots is not None:
        bad = [r for r in roots if not Path(str(r)).is_dir()]
        if bad:
            raise HTTPException(400, f"not a folder on the server: {bad[0]}")
    return {"config": extras.save_sentinel_cfg([str(r) for r in roots] if roots is not None else None,
                                              hour=body.get("hour"), gb_per_run=body.get("gb_per_run"), max_minutes=body.get("max_minutes"))}


@app.post("/v1/sentinel/clean", dependencies=[Depends(manager_auth)])
async def sentinel_clean(body: dict[str, Any] | None = None) -> Any:  # noqa: ANN401
    """One tap to clear stale file-health warnings (a moved/deleted file is forgotten, not re-flagged).
    {"only": "missing"} keeps the bit-rot warnings (the Home summary card uses that)."""
    if (body or {}).get("only") == "missing":
        return await asyncio.to_thread(extras.sentinel.clean_missing)
    return await asyncio.to_thread(extras.sentinel.clean_all)


@app.post("/v1/sentinel/audit", dependencies=[Depends(manager_auth)])
async def sentinel_now() -> Any:  # noqa: ANN401
    if extras.running.get("sentinel"):
        raise HTTPException(409, "an audit is already running")
    extras._spawn(extras.run_sentinel())
    return {"started": True}


@app.post("/v1/sentinel/resolve", dependencies=[Depends(manager_auth)])
async def sentinel_resolve(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{path, how: mirror|accept|forget|dismiss, source?}"""
    path, how = str(body.get("path", "")), str(body.get("how", ""))
    try:
        if how == "mirror":
            src = str(body.get("source", ""))
            if src not in extras.mirror_copies(path, _pairs()):
                raise ValueError("that is not a known mirror copy")
            await asyncio.to_thread(extras.sentinel.repair_from, path, src)
        else:
            await asyncio.to_thread(extras.sentinel.resolve, path, how)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return {"ok": True}


# --------------------------------------------------------------------------- restore simulator
@app.get("/v1/restore-sim", dependencies=[Depends(manager_auth)])
async def sim_view() -> Any:  # noqa: ANN401
    results = {pid: {"name": pid, **r, "summary": r.get("summary") or restore_sim.summary(r)} for pid, r in extras.sim_log.data.items()}
    return {"results": results, "running": extras.running.get("sim", False), "docker": bool(shutil.which("docker")),
            "every_days": extras.sim_log.every / 86400}


@app.post("/v1/restore-sim/run", dependencies=[Depends(manager_auth)])
async def sim_run(body: dict[str, Any]) -> Any:  # noqa: ANN401
    if extras.running.get("sim"):
        raise HTTPException(409, "a restore test is already running")
    pid = str(body.get("plan", ""))
    ids = [p["id"] for p in backup_runner.plans.public()]
    plans = [pid] if pid else ids
    if any(p not in ids for p in plans):
        raise HTTPException(404, "no such backup plan")
    extras._spawn(extras.run_sim(backup_runner, plans))
    return {"started": plans}
