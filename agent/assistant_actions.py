"""What the assistant is allowed to do (plan §2.7). Nothing outside this catalog ever runs.

Each action has an area (for the autonomy dial), a risk ("safe" = harmless and reversible, "ask" = needs a yes,
"never" = only when the owner does it), a plain-English description, a run function and, when possible, an undo.
Run functions get a `svc` object with the agent's real clients (built in routes_assistant), so this file stays
testable with fakes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable


@dataclass
class Action:
    name: str
    area: str
    risk: str                                       # safe | ask | never
    describe: Callable[[dict[str, Any]], str]
    run: Callable[[Any, dict[str, Any]], dict[str, Any]] | None = None     # None = suggestion only (phone does it)
    undo: Callable[[Any, dict[str, Any], dict[str, Any]], dict[str, Any]] | None = None


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


# ---------------------------------------------------------------- media
def _prepare_series(svc: Any, a: dict[str, Any]) -> dict[str, Any]:  # noqa: ANN401
    """Make sure the next episodes of a show being watched are coming: search Sonarr for its missing episodes and put
    its running torrents first in qBittorrent. Nothing is deleted or replaced."""
    title = str(a.get("title") or "")
    series = next((s for s in svc.sonarr_series() if _norm(s.get("title")) == _norm(title)), None)
    out: dict[str, Any] = {"title": title}
    if series is not None:
        stats = series.get("statistics") or {}
        missing = int(stats.get("episodeCount") or 0) - int(stats.get("episodeFileCount") or 0)
        if missing > 0 and series.get("monitored", True):
            svc.sonarr_command({"name": "SeriesSearch", "seriesId": series["id"]})
            out["searched"] = missing
    boosted = svc.qb_top_priority(title)
    out["boosted"] = boosted
    return out


def _prepare_manga(svc: Any, a: dict[str, Any]) -> dict[str, Any]:  # noqa: ANN401
    """Fetch new chapters of a followed manga before the usual reading time."""
    return {"started": bool(svc.manga_download_all(str(a.get("mid") or ""))), "title": a.get("title", "")}


# ---------------------------------------------------------------- home / power
def _light(svc: Any, a: dict[str, Any]) -> dict[str, Any]:  # noqa: ANN401
    before = svc.ha_state(a["entity"])
    svc.ha_call(a["entity"].split(".", 1)[0], "turn_on" if a.get("on", True) else "turn_off", {"entity_id": a["entity"]})
    return {"before": before}


def _light_undo(svc: Any, a: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:  # noqa: ANN401
    was_on = str(result.get("before") or "") == "on"
    svc.ha_call(a["entity"].split(".", 1)[0], "turn_on" if was_on else "turn_off", {"entity_id": a["entity"]})
    return {"restored": "on" if was_on else "off"}


def _pc_wake(svc: Any, a: dict[str, Any]) -> dict[str, Any]:  # noqa: ANN401
    return {"woken": bool(svc.pc_wake())}


def _download_pick(svc: Any, a: dict[str, Any]) -> dict[str, Any]:  # noqa: ANN401
    """The owner said yes to a taste pick: add it to Radarr / Sonarr (compact quality; anime in English dub)."""
    return svc.add_media(str(a.get("kind") or ""), a.get("key"), str(a.get("title") or ""))


def _free_longstore(svc: Any, a: dict[str, Any]) -> dict[str, Any]:  # noqa: ANN401
    """Owner said yes: remember it (ids, size, path) first, then long-storage Delete (.trash + unmonitor)."""
    return svc.longstore_free(str(a.get("kind") or ""), str(a.get("key") or ""), str(a.get("title") or ""))


# ---------------------------------------------------------------- torrents (assistant_torrents.py)
def _t_retry(svc: Any, a: dict[str, Any]) -> dict[str, Any]:  # noqa: ANN401
    svc.qb_verb("reannounce", a["hash"])
    return {"asked": True}


def _t_recheck(svc: Any, a: dict[str, Any]) -> dict[str, Any]:  # noqa: ANN401
    svc.qb_verb("recheck", a["hash"])
    return {"rechecking": True}


def _t_park(svc: Any, a: dict[str, Any]) -> dict[str, Any]:  # noqa: ANN401
    """To the back of the queue: qBittorrent gives its slot to a waiting download; it is tried again later."""
    svc.qb_verb("bottom", a["hash"])
    return {"moved": "back of the queue"}


def _t_unpark(svc: Any, a: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:  # noqa: ANN401
    svc.qb_verb("top", a["hash"])
    return {"moved": "front of the queue"}


def _t_replace(svc: Any, a: dict[str, Any]) -> dict[str, Any]:  # noqa: ANN401
    """Sonarr/Radarr: remove from the queue with blocklist, so the app searches for another release."""
    return svc.arr_replace(a["hash"], a.get("name", ""))


def _t_remove(svc: Any, a: dict[str, Any]) -> dict[str, Any]:  # noqa: ANN401
    svc.qb_remove(a["hash"])
    return {"removed": a.get("name", "")}


# ---------------------------------------------------------------- server (assistant_rules.py)
def _heal_container(svc: Any, a: dict[str, Any]) -> dict[str, Any]:  # noqa: ANN401
    """Restart one unhealthy container. Nothing is removed or recreated; its data and settings stay."""
    return {"restarted": str(a.get("name") or ""), "out": str(svc.docker_restart(str(a.get("name") or "")))[:200]}


CATALOG: dict[str, Action] = {a.name: a for a in (
    Action("prepare_series", "media", "safe", lambda a: f"Get the next episodes of {a.get('title')} ready",
           _prepare_series),
    Action("prepare_manga", "reading", "safe", lambda a: f"Download new chapters of {a.get('title')}", _prepare_manga),
    Action("continue_watch", "media", "safe", lambda a: f"Continue {a.get('title')}"),            # phone opens it
    Action("continue_read", "reading", "safe", lambda a: f"Continue reading {a.get('title')}"),
    Action("continue_listen", "reading", "safe", lambda a: f"Continue listening to {a.get('title')}"),  # phone/watch opens it
    Action("play_music", "music", "safe", lambda a: f"Play {a.get('title') or 'your usual music'}"),
    Action("open_app", "media", "safe", lambda a: f"Open {a.get('title')}"),
    Action("light", "home", "safe", lambda a: f"Turn {'on' if a.get('on', True) else 'off'} {a.get('name') or a.get('entity')}",
           _light, _light_undo),
    Action("pc_wake", "power", "safe", lambda a: "Wake the gaming PC", _pc_wake),
    Action("heal_container", "server", "safe", lambda a: f"Restart {a.get('name')} (it was unhealthy)", _heal_container),
    Action("download_pick", "downloads", "ask",
           lambda a: f"Download the {a.get('label') or 'title'} {a.get('title')}" + (f" ({a.get('year')})" if a.get("year") else "") + "?",
           _download_pick),
    Action("free_longstore", "server", "ask",
           lambda a: f"Free the disk: delete {a.get('title')} from long storage (kept on your list to get it again)?",
           _free_longstore),
    # 2026-12-02: report-only entries for "What I did" (the work was done by Sonarr / a background job, the log says so)
    Action("dub_radar", "media", "safe", lambda a: str(a.get("text") or "An English dub arrived")),
    Action("trip_pack", "reading", "safe", lambda a: str(a.get("text") or "Packed chapters for your trip")),
    Action("torrent_retry", "downloads", "safe", lambda a: f"Ask for seeds again: {a.get('name')}", _t_retry),
    Action("torrent_recheck", "downloads", "safe", lambda a: f"Re-check the files of {a.get('name')}", _t_recheck),
    Action("torrent_park", "downloads", "safe", lambda a: f"Move the stuck download {a.get('name')} to the back of the queue",
           _t_park, _t_unpark),
    Action("torrent_replace", "downloads", "ask",
           lambda a: f"{a.get('name')} has had no seeds for {a.get('days')} days - find another release?", _t_replace),
    Action("torrent_remove", "downloads", "ask",
           lambda a: f"{a.get('name')} has had no seeds for {a.get('days')} days ({a.get('pct')}% done) - remove it?",
           _t_remove),
    Action("disk_full_soon", "server", "safe",
           lambda a: f"Running out of space: {a.get('mount')} - open Space saver"),
)}


def from_prediction(p: dict[str, Any], resolve: Callable[[str, str], dict[str, Any] | None]) -> tuple[str, dict[str, Any]] | None:
    """Turn one predicted habit {kind, subject} into (action, args). `resolve` maps names to ids (manga mid, light name)."""
    kind, subj = p.get("kind"), str(p.get("subject") or "")
    # 2026-12-06 (owner): "stop recommending stuff like downloading chapters, that is automatic". Followed manga and
    # Sonarr shows already download on their own, so a habit only ever offers to CONTINUE them, never to fetch them.
    # (prepare_series / prepare_manga stay in the catalog so old log rows still read, but are no longer proposed.)
    if kind == "watch" and subj:
        return "continue_watch", {"title": subj}
    if kind == "read_manga" and subj:
        return "continue_read", {"title": subj}
    if kind == "read_book" and subj:
        return "continue_read", {"title": subj}
    if kind == "listen" and subj:   # 2026-12-01: audiobooks heard on the phone or the watch
        return "continue_listen", {"title": subj}
    if kind in ("light_on", "light_off") and subj:
        info = resolve("light", subj) or {}
        return "light", {"entity": subj, "name": info.get("name", subj), "on": kind == "light_on"}
    if kind == "pc_on":
        return "pc_wake", {}
    if kind == "music" and subj:
        return "play_music", {"title": subj}
    if kind == "app" and subj:
        return "open_app", {"title": subj}
    return None
