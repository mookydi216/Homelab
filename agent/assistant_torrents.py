"""Torrent doctor for the assistant (owner 2026-11-30: "add the torrent management for no seeds and problems").

Reads qBittorrent through the agent and proposes actions that go through the assistant's normal gate (autonomy dial
"downloads", trust, budget, "What I did" with Undo):

  torrent_retry    stalled / waiting for metadata with no data for 1 h+   -> ask the trackers for peers again
                   (automatic, at most every 6 h per torrent)
  torrent_recheck  "missing files" / error                                -> re-check the data (automatic, daily)
  torrent_park     the download slots are jammed: torrents are queued while dead ones (no data for 24 h+) hold
                   the slots -> move the dead ones to the back of the queue, so qBittorrent gives their slots to
                   waiting downloads; they are tried again when the queue drains (automatic, Undo = front)
  torrent_replace  no data for 3+ days and Sonarr/Radarr sent it          -> card: blocklist this release and let
                   Sonarr/Radarr find another (removes only the unfinished download)
  torrent_remove   no data for 3+ days, added by hand / books / other     -> card: remove it and its partial files

Never touched: finished torrents, and torrents someone stopped (the 2026-11-29 freeze). Nothing is ever stopped.
"""

from __future__ import annotations

import time
from typing import Any

RETRY_AFTER_S = 3600
RETRY_EVERY_S = 6 * 3600
PARK_AFTER_S = 86400
GIVE_UP_S = 3 * 86400
OFFER_AGAIN_S = 7 * 86400
ARR_CATEGORIES = {"sonarr", "radarr", "tv", "movies", "anime", "lidarr", "tv-sonarr", "radarr-movies"}
DEAD = ("stalledDL", "metaDL", "forcedMetaDL")
BROKEN = ("error", "missingFiles")


def _idle_s(t: dict[str, Any], now: float) -> float:
    """Seconds since the torrent last moved data (qBittorrent's last_activity), else since it was added."""
    last = float(t.get("last_activity") or 0) or float(t.get("added_on") or 0)
    return max(0.0, now - last) if last > 0 else 0.0


def proposals(rows: list[dict[str, Any]], state: dict[str, Any], slots: int, now: float | None = None,
              parked: set[str] | None = None) -> list[tuple]:
    """`parked`: hashes the doctor stopped (park actions that ran and were not undone, from the actions log)."""
    now = now or time.time()
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    tried: dict[str, float] = state.setdefault("torrent_tried", {})
    parked = parked or set()
    offered: dict[str, float] = state.setdefault("torrent_offered", {})
    for d in (tried, offered):
        for k in [k for k, ts in d.items() if now - float(ts) > 30 * 86400]:
            d.pop(k, None)
    out: list[tuple] = []
    queued = sum(1 for t in rows if str(t.get("state")) == "queuedDL")
    moving = sum(1 for t in rows if str(t.get("state")) in ("downloading", "forcedDL") and int(t.get("dlspeed") or 0) > 2048)
    jam = queued > 0 and moving < max(1, slots)
    for t in rows:
        h, st, name = str(t.get("hash") or ""), str(t.get("state") or ""), str(t.get("name") or "")
        if not h or t.get("done") or float(t.get("progress") or 0) >= 1:
            continue
        idle = _idle_s(t, now)
        is_parked = h in parked
        if st.startswith(("paused", "stopped")):
            continue                      # stopped on purpose (freeze, owner): leave it alone
        args = {"hash": h, "name": name, "category": str(t.get("category") or ""),
                "days": round(idle / 86400, 1), "pct": round(float(t.get("progress") or 0) * 100, 1)}
        if st in BROKEN:
            if now - float(tried.get(h + "|recheck", 0)) > 86400:
                tried[h + "|recheck"] = now
                out.append(("torrent_recheck", args, 0.9, str(t.get("reason") or st)[:120], f"torrent_recheck|{h}|{day}"))
            continue
        if st not in DEAD and not is_parked:
            continue
        if idle >= GIVE_UP_S and now - float(offered.get(h, 0)) > OFFER_AGAIN_S:
            offered[h] = now
            arr = args["category"].lower() in ARR_CATEGORIES
            out.append(("torrent_replace" if arr else "torrent_remove", args, 0.6,
                        f"no data for {int(idle / 86400)} days ({args['pct']}% done)", f"torrent_giveup|{h}"))
        if is_parked:
            continue
        if jam and idle >= PARK_AFTER_S:
            out.append(("torrent_park", args, 0.9, f"{queued} downloads are waiting while this one has had no data for "
                        f"{idle / 3600:.0f} h", f"torrent_park|{h}"))
            continue
        if idle >= RETRY_AFTER_S and now - float(tried.get(h, 0)) >= RETRY_EVERY_S:
            tried[h] = now
            out.append(("torrent_retry", args, 0.9, f"no data for {idle / 3600:.0f} h",
                        f"torrent_retry|{h}|{int(now // RETRY_EVERY_S)}"))
    return out
