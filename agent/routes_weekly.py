"""2026-12-08 (improvement 20): the weekly report (weekly.py) - gathers the week's facts and sends it on Sunday evening.

  GET  /v1/weekly          a preview built now (managers)
  GET  /v1/weekly/last     the last report sent
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from typing import Any

from fastapi import Depends

import background
import jsonfile
import weekly as wk
from server_app import ALERT_SOURCES, CFG, CONFIG_PATH, app, auth, current_alerts, manager_auth

rep = wk.Weekly(CONFIG_PATH.parent / "weekly.json", dict(CFG.get("weekly") or {}))
ALERT_SOURCES.append(rep.alerts)


def _reading(since_ms: int) -> tuple[int, int]:
    """Manga chapters and books whose reading place moved this week (from every person's books state)."""
    ch = bk = 0
    root = CONFIG_PATH.parent / "books-state"
    for f in root.glob("*/state.json"):
        try:
            pos = (json.loads(f.read_text()) or {}).get("pos") or {}
        except Exception:  # noqa: BLE001
            continue
        for k, v in pos.items():
            if isinstance(v, dict) and int(v.get("at") or 0) >= since_ms:
                if "manga" in k or k.endswith(".cbz") or "/" in k and "Manga" in k:
                    ch += 1
                else:
                    bk += 1
    return ch, bk


def facts() -> dict[str, Any]:
    now = time.time()
    since = now - 7 * 86400
    out: dict[str, Any] = {}
    try:
        import routes_downloads
        out["downloads"] = [r["name"] for r in routes_downloads.sorter.since(since)]
    except Exception:  # noqa: BLE001
        out["downloads"] = []
    out["chapters_read"], out["books_read"] = _reading(int(since * 1000))
    try:
        import extras
        kwh = 0.0
        seen = False
        for i in range(7):
            d = extras.metrics.power_day(int(now - (i + 1) * 86400), int(now - i * 86400))
            if d.get("kwh") is not None:
                kwh += float(d["kwh"]); seen = True
        if seen:
            out["kwh"] = kwh
            price = float((CFG.get("power") or {}).get("eur_per_kwh", 0) or 0)
            if price:
                out["eur"] = kwh * price
    except Exception:  # noqa: BLE001
        pass
    try:
        import routes_briefing
        out["backups"] = routes_briefing.facts().get("backups") or []
    except Exception:  # noqa: BLE001
        pass
    # 2026-12-09 (idea 3): the nightly self-test and the upkeep jobs in the weekly report
    try:
        import routes_assistant_tools
        cc = jsonfile.load(routes_assistant_tools.CODECHECK, {}) or {}
        res = (cc.get("last") or {}).get("results") or {}
        out["tests"] = {"files": len(res), "failing": sum(v == "fail" for v in res.values()), "new": cc.get("new_failures") or []}
    except Exception:  # noqa: BLE001
        pass
    try:
        import upkeep
        out["upkeep"] = upkeep.summary()
    except Exception:  # noqa: BLE001
        pass
    out["alerts"] = [str(a.get("x", "")) for a in current_alerts() if not str(a.get("id", "")).startswith("brief:")]
    return out


def _loop() -> None:
    time.sleep(120)
    while True:
        try:
            week = rep.due()
            if week:
                rep.record(week, wk.text(facts()))
        except Exception as e:  # noqa: BLE001
            print(f"weekly: {e}", file=sys.stderr)
        time.sleep(300)


if os.environ.get("HOMELAB_FILES_INDEX", "1") != "0":   # tests switch background work off
    background.start(_loop, "weekly")


@app.get("/v1/weekly", dependencies=[Depends(manager_auth)])
async def weekly_preview() -> Any:  # noqa: ANN401
    return {"lines": wk.text(await asyncio.to_thread(facts))}


@app.get("/v1/weekly/last", dependencies=[Depends(auth)])
async def weekly_last() -> Any:  # noqa: ANN401
    return rep.last()
