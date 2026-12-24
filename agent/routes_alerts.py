"""Alert rules from the phone (F8): limits per disk and for the temperature, which containers to watch,
quiet hours, and delivery by email or Telegram. Managers only.

Dismissing (swipe an alert away on the phone), any paired device that sees the server's alerts:
  POST /v1/alerts/{id}/dismiss   {} -> {ok, dismissed: n}   hides that active alert on every device until it goes away
                                 (alerts about access and security - alert_dismiss.MANAGER_ONLY - need a manager device)
  POST /v1/alerts/restore        {id?} -> {ok, restored: n}   shows every hidden alert again, or only that one
The status payload (/v1/sync) carries "dismissed": how many active alerts are hidden."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import Depends, HTTPException, Request

import alert_dismiss
import alert_rules as alert_rules_mod
from host_monitor import docker, hub, stats
from server_app import (
    active_alerts, alert_delivery, alert_rules, alerts_view, app, auth, dismissed_alerts, manager_auth, security,
)


def _may_see_alerts(request: Request) -> None:
    """Server alerts are for the server's own devices, not for cloud accounts."""
    if request.headers.get("x-profile-session"):
        raise HTTPException(403, "server alerts are not part of an account")


@app.post("/v1/alerts/restore", dependencies=[Depends(auth)])
async def alerts_restore(request: Request) -> Any:  # noqa: ANN401
    _may_see_alerts(request)
    try:
        body = await request.json()
    except ValueError:
        body = None   # older phones send nothing: all of them
    n = dismissed_alerts.restore(str(body.get("id") or "") if isinstance(body, dict) else "")
    await hub.bump(True)
    return {"ok": True, "restored": n}


@app.post("/v1/alerts/{aid:path}/dismiss", dependencies=[Depends(auth)])
async def alerts_dismiss(aid: str, request: Request) -> Any:  # noqa: ANN401
    _may_see_alerts(request)
    if alert_dismiss.manager_only(aid):
        manager_auth(request)
    every = await asyncio.to_thread(active_alerts)
    if not dismissed_alerts.dismiss(aid, (a["id"] for a in every)):
        raise HTTPException(404, "that alert is not active any more")
    await hub.bump(True)
    return {"ok": True, "dismissed": dismissed_alerts.hidden(every)}


@app.get("/v1/manager/alerts", dependencies=[Depends(manager_auth)])
async def alerts_rules() -> Any:  # noqa: ANN401
    """The rules (secrets masked), what they apply to (disks, containers), the alerts now and the last sends."""
    shown, hidden = await asyncio.to_thread(alerts_view)
    return {"rules": alert_rules.public(),
            "disks": [{"m": d["m"], "p": d["p"], "n": d.get("n")} for d in stats.data.get("disks", [])],
            "containers": sorted(c["n"] for c in docker.containers.values()),
            "temp": stats.data.get("temp"), "alerts": shown, "dismissed": hidden, "sent": alert_delivery.sent[::-1]}


@app.put("/v1/manager/alerts", dependencies=[Depends(manager_auth)])
async def alerts_save(request: Request) -> Any:  # noqa: ANN401
    try:
        out = alert_rules.update(dict(await request.json()))
    except alert_rules_mod.RuleError as e:
        raise HTTPException(400, str(e)) from None
    security.log("alerts", "alert rules changed", request.headers.get("x-device-id", ""))
    return {"rules": out}


@app.post("/v1/manager/alerts/test/{channel}", dependencies=[Depends(manager_auth)])
async def alerts_test(channel: str) -> Any:  # noqa: ANN401
    """Send a test message now by email or Telegram (with the saved settings)."""
    try:
        return await asyncio.to_thread(alert_delivery.test, channel)
    except alert_rules_mod.RuleError as e:
        raise HTTPException(400, str(e)) from None
