"""Activity log + security watch (2026-12-09, Ideas VI 19/20; sec_watch.py does the work).
  GET /v1/audit?days=7&q=      {rows: [{t, when, m, p, s, dev, who, ip}], chain: {ok, lines, broken_at}}  manager only
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import Depends, Request

import sec_watch
from server_app import ALERT_SOURCES, app, manager_auth, security

ALERT_SOURCES.append(sec_watch.THROTTLE.alerts)
ALERT_SOURCES.append(lambda: sec_watch.pairing_alerts(security))


@app.middleware("http")
async def _audit(request: Request, call_next: Any) -> Any:  # noqa: ANN401
    resp = await call_next(request)
    try:
        if not sec_watch.quiet(request.method, request.url.path):
            dev = request.headers.get("x-device-id", "")
            who = ((security.device(dev) or {}).get("name", "") if dev else "") or request.headers.get("x-account", "")
            sec_watch.record(request.method, request.url.path, resp.status_code, dev, who,
                             request.client.host if request.client else "")
    except Exception:  # noqa: BLE001 - the log must never break a request
        pass
    return resp


@app.get("/v1/audit", dependencies=[Depends(manager_auth)])
async def audit_view(days: float = 7, q: str = "") -> Any:  # noqa: ANN401
    rows = await asyncio.to_thread(sec_watch.read, max(0.1, min(days, 90)), q[:80])
    for r in rows:
        r["when"] = time.strftime("%d %b %H:%M", time.localtime(r["t"]))
        r["what"] = f"{r['m']} {r['p']}"
        r["by"] = r.get("who") or r.get("dev", "")[:8] or r.get("ip", "")
    return {"rows": rows, "chain": await asyncio.to_thread(sec_watch.verify)}
