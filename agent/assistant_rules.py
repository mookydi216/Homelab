"""Rule-based proposals for the assistant (plan phase 4 "self-healing" + 9.2 "forecast & act"), next to the learned
habits. They go through the same gate as predictions in assistant_core.decide: autonomy dial, trust, daily budget,
quiet hours for home/power, the "What I did" log with Undo/feedback.

- heal_container: a Docker container that has been *unhealthy* for 10+ minutes is restarted (Docker itself never
  restarts unhealthy containers). Paused, stopped or exited containers are left alone: someone did that on purpose
  (the release build pauses immich_machine_learning, for example). At most once a day per container.
- download_pick (plan 8.2): once a day, the best For You row that is there "Because you liked X" (taste.py) per kind
  (films, series, anime) becomes a card "Download X?". Always a question, never automatic (auto-downloads were
  stopped on purpose to save disk); a title is offered at most once a month. Anime are added in English dub.
- free_longstore (plan 8.1, proposals first): something hidden in long storage for 90+ days and not 👍-liked ->
  "Free N GB: delete X, keep a record to get it again". Only on a yes: the record (ids, size, path) is kept in
  assistant.db `kept`, then long-storage Delete runs (library .trash + unmonitor). One card a day, oldest first.
- disk_full_soon: the existing disk forecast (metrics_store.disk_forecast) says a disk is full within 14 days -> a
  suggestion card once a day. Suggestion only: freeing space is the owner's / Space saver's call.
"""

from __future__ import annotations

import shutil
import time
from typing import Any

UNHEALTHY_S = 600
DISK_DAYS = 14
LIVE_FULL_PCT = 85
PICK_KINDS = (("movies", "film"), ("tv", "series"), ("anime", "anime"))
PICK_AGAIN_S = 30 * 86400
LONGSTORE_DAYS = 90

Proposal = tuple[str, dict[str, Any], float, str, str]  # name, args, confidence, why, key


def live_used_pct(mount: str) -> int | None:
    try:
        u = shutil.disk_usage(mount)
    except OSError:
        return None
    return int(round(100 * u.used / u.total)) if u.total else None


def proposals(svc: Any, state: dict[str, Any], now: float | None = None, taste: Any = None,  # noqa: ANN401
              parked: set[str] | None = None) -> list[Proposal]:
    now = now or time.time()
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    out: list[Proposal] = []

    # ---- containers
    try:
        rows = svc.containers()
    except Exception:  # noqa: BLE001 - no Docker: nothing to heal
        rows = None
    if rows is not None:
        seen: dict[str, float] = state.setdefault("unhealthy_since", {})
        bad = {str(c.get("n")) for c in rows if c.get("h") == "unhealthy" and c.get("st") == "running"}
        for n in list(seen):
            if n not in bad:
                seen.pop(n, None)
        for n in sorted(bad):
            first = seen.setdefault(n, now)
            mins = (now - first) / 60
            if now - first >= UNHEALTHY_S:
                out.append(("heal_container", {"name": n}, 0.95,
                            f"{n} has been unhealthy for {mins:.0f} minutes", f"heal_container|{n}|{day}"))

    # ---- disks
    try:
        fc = svc.disk_forecast() or []
    except Exception:  # noqa: BLE001
        fc = []
    # One card for every disk at risk (2026-12-01: five per-disk cards filled every suggestion slot). The 30-day
    # forecast is skewed by big clean-ups, so a disk only counts when it is ALSO really 85 %+ full right now.
    risky = []
    for f in fc:
        days, m = f.get("full_in_days"), str(f.get("m") or "")
        if days is None or days > DISK_DAYS or not m or m.startswith("/mnt/"):
            continue
        used = live_used_pct(m)
        if used is None or used < LIVE_FULL_PCT:
            continue
        risky.append(f"{m} {used}%")
    # 2026-12-06 (owner): the same disk was on Home twice - in the alerts AND as a "For now" card. A disk that already
    # has a "Disk ... is N% full" alert is left to the alert.
    try:
        alerted = set(svc.alerted_disks()) if hasattr(svc, "alerted_disks") else set()
    except Exception:  # noqa: BLE001
        alerted = set()
    risky = [r for r in risky if r.rsplit(" ", 1)[0] not in alerted]
    if risky:
        out.append(("disk_full_soon", {"mount": ", ".join(risky), "days": DISK_DAYS, "now": None}, 0.9,
                    "nearly full and still filling: " + ", ".join(risky), f"disk_full_soon|{day}"))
    # ---- torrent doctor (assistant_torrents.py), every 15 minutes
    if now - float(state.get("torrents_at") or 0) >= 900:
        state["torrents_at"] = now
        try:
            import assistant_torrents
            out += assistant_torrents.proposals(svc.qb_torrents(), state, int(svc.qb_slots()), now, parked)
        except Exception:  # noqa: BLE001 - qBittorrent down: nothing to doctor
            pass
    # ---- long storage: keep the memory, free the disk (one card a day)
    if state.get("free_day") != day:
        state["free_day"] = day
        try:
            hidden = svc.longstore_hidden() or {}
        except Exception:  # noqa: BLE001
            hidden = {}
        cands = [(float(v.get("at") or now), kind, str(key), str(v.get("title") or key))
                 for kind, rows in hidden.items() for key, v in (rows or {}).items()
                 if now - float(v.get("at") or now) >= LONGSTORE_DAYS * 86400]
        for at, kind, key, title in sorted(cands):
            if taste is not None and taste.protected(kind, key, title):
                continue
            out.append(("free_longstore", {"kind": kind, "key": key, "title": title,
                                           "days": int((now - at) / 86400)}, 0.5,
                        f"in long storage for {int((now - at) / 86400)} days", f"free_longstore|{kind}|{key}"))
            break
    # ---- taste-based picks (once a day)
    if state.get("pick_day") != day:
        state["pick_day"] = day
        offered: dict[str, float] = state.setdefault("picked", {})
        for t in [t for t, ts in offered.items() if now - float(ts) > PICK_AGAIN_S]:
            offered.pop(t, None)
        for kind, label in PICK_KINDS:
            try:
                rows = svc.foryou(kind) or []
            except Exception:  # noqa: BLE001 - recommendations not loaded yet
                continue
            for r in rows:
                why = str(r.get("why") or "")
                title = str(r.get("title") or "")
                if not why.startswith("Because you liked") or not title or f"{kind}|{title}" in offered:
                    continue
                offered[f"{kind}|{title}"] = now
                out.append(("download_pick", {"kind": kind, "key": r.get("key"), "title": title, "label": label,
                                              "year": r.get("year")}, 0.6, why, f"download_pick|{kind}|{title}"))
                break
    return out
