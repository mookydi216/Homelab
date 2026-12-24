"""Weekly fleet digest (M): one summary of the last 7 days across the features that already track
their own activity - no new tracking invented here except what retro_sync.py already records.
"""

from __future__ import annotations

import datetime
import time
from typing import Any

from fastapi import Depends

from server_app import app, auth, backup_plans, retro_library
from server_config import CONFIG_PATH

BOOKS_STATE_DIR = CONFIG_PATH.parent / "books-state"
WEEK = 7 * 86400


@app.get("/v1/digest/week", dependencies=[Depends(auth)])
async def digest_week() -> Any:  # noqa: ANN401
    now = time.time()

    activity = retro_library.activity(8)
    retro_days = {d: n for d, n in activity.items() if (now - _parse_day(d)) < WEEK}
    retro = {"active_days": len(retro_days), "saves_synced": sum(retro_days.values())}

    plans = backup_plans.public()
    ran = [p["name"] for p in plans if (p.get("last") or {}).get("t", 0) >= now - WEEK]
    overdue = [p["name"] for p in plans if p.get("next") is not None and p["next"] <= now]
    backups = {"plans_total": len(plans), "ran_this_week": ran, "overdue": overdue}

    active_profiles = 0
    if BOOKS_STATE_DIR.is_dir():
        for f in BOOKS_STATE_DIR.glob("*/state.json"):
            try:
                if now - f.stat().st_mtime < WEEK:
                    active_profiles += 1
            except OSError:
                continue
    books = {"profiles_active": active_profiles}

    return {"retro": retro, "backups": backups, "books": books,
            "screenshots": None}  # not tracked yet - honest gap, not a fabricated zero


def _parse_day(iso_date: str) -> float:
    try:
        d = datetime.datetime.strptime(iso_date, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc)
        return d.timestamp()
    except ValueError:
        return 0.0
