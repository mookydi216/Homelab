"""The "care" pages (2026-12-19, owner's picks): manga care, server care, container care, dead links. The work is in
manga_care.py, server_care.py, container_care.py and link_check.py; the phone draws the pages below (panels.py)."""

from __future__ import annotations

import asyncio
import threading
from typing import Any

from fastapi import Depends, HTTPException

import container_care
import manga_care
import panels
import server_care
import upkeep
from panels import _a
from server_app import ALERT_SOURCES, CONFIG_PATH, app, manager_auth

M = [Depends(manager_auth)]


async def _do(fn: Any, *a: Any) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(fn, *a)
    except (ValueError, KeyError, OSError) as e:
        raise HTTPException(400, str(e)[:400]) from None


# ---- manga
@app.get("/v1/care/manga", dependencies=M)
async def care_manga() -> Any:  # noqa: ANN401
    return await _do(manga_care.status)


@app.post("/v1/care/manga/{what}", dependencies=M)
async def care_manga_do(what: str) -> Any:  # noqa: ANN401
    if what not in ("on", "off", "start"):
        raise HTTPException(404)
    await _do(manga_care.start if what == "start" else manga_care.switch, *([] if what == "start" else [what == "on"]))
    return {"message": {"on": "On. Pages are looked at in the background.", "off": "Off. The chapter being worked on is finished first.", "start": "Looking for new chapters."}[what]}


@app.get("/v1/care/manga/missing", dependencies=M)
async def care_manga_missing() -> Any:  # noqa: ANN401
    return await _do(manga_care.report)


@app.get("/v1/care/manga/missing/{mid}", dependencies=M)
async def care_manga_missing_one(mid: str) -> Any:  # noqa: ANN401
    """One series: every missing chapter with its reason (the series page shows these rows)."""
    return await _do(manga_care.missing, mid)


# ---- server
@app.get("/v1/care/server", dependencies=M)
async def care_server() -> Any:  # noqa: ANN401
    st = upkeep._state
    c = st.get("copies") or {}
    return {**await _do(server_care.starts), "databases": (st.get("databases") or {}).get("rows") or [],
            "copies": f"{c.get('left', 0)} kept, {c.get('removed', 0)} removed last time" if c else "not looked yet"}


@app.post("/v1/care/server/{what}", dependencies=M)
async def care_server_do(what: str) -> Any:  # noqa: ANN401
    if what in ("databases", "copies"):
        upkeep._spawn(what, server_care.job_databases if what == "databases" else server_care.job_copies)
        return {"message": "Started. Open this page again in a moment."}
    if what in ("safe", "normal"):
        import os
        server_care.ask_safe(what == "safe")
        threading.Timer(1.5, lambda: os.kill(os.getpid(), 15)).start()
        return {"message": "The server restarts. It is back in under a minute."}
    raise HTTPException(404)


# ---- containers
@app.get("/v1/care/containers", dependencies=M)
async def care_containers() -> Any:  # noqa: ANN401
    return await _do(container_care.listing)


@app.post("/v1/care/containers/lock", dependencies=M)
async def care_containers_lock() -> Any:  # noqa: ANN401
    return await _do(container_care.lock_all)


@app.post("/v1/care/containers/holes", dependencies=M)
async def care_containers_holes() -> Any:  # noqa: ANN401
    upkeep._spawn("holes", lambda: container_care.job_holes(0))
    return {"message": "Checking one container after the other. This takes a while and waits while you read, watch or play."}


@app.get("/v1/care/container/{name}", dependencies=M)
async def care_container(name: str) -> Any:  # noqa: ANN401
    return await _do(container_care.detail, name)


@app.post("/v1/care/container/{name}/{what}", dependencies=M)
async def care_container_do(name: str, what: str) -> Any:  # noqa: ANN401
    if what == "unlock":
        return await _do(container_care.unlock, name)
    if what not in ("look", "update", "back"):
        raise HTTPException(404)
    return await _do(container_care.run, name, what)


# ---- saved pages
def job_links() -> dict[str, Any]:
    import link_check
    return link_check.check(CONFIG_PATH.parent / "pages", (upkeep._state.get("links") or {}).get("bad") or {})


@app.get("/v1/care/links", dependencies=M)
async def care_links() -> Any:  # noqa: ANN401
    s = upkeep._state.get("links") or {}
    return {"rows": s.get("rows") or [], "line": f"{s.get('checked', 0)} links checked, {len(s.get('rows') or [])} dead" if s else "The first check runs in the background."}


@app.post("/v1/care/links/check", dependencies=M)
async def care_links_check() -> Any:  # noqa: ANN401
    upkeep._spawn("links", job_links)
    return {"message": "Checking. A link is listed once it was gone on two different days."}


def _container_panel(name: str) -> dict[str, Any]:
    p = f"/v1/care/container/{name}"
    return {"id": f"container-{name}", "title": name, "mgr": True, "hidden": True, "blocks": [
        {"t": "kv", "src": p, "rows": [["State", "{state}"], ["Version", "{version}"], ["Made on", "{made}"], ["Locked", "{locked}"], ["Newer", "{to}"], ["Known holes", "{holes_line}"]]},
        {"t": "button", "label": "Look for a newer version", "action": _a("Look", p + "/look")},
        {"t": "list", "src": p, "path": "notes", "title": "{title} · {date}", "sub": "{text}", "empty": ""},
        {"t": "button", "label": "Update to that version", "action": _a("Update", p + "/update", confirm=f"Update {name} to the version shown? It restarts. If it does not start, the old version comes back by itself.")},
        {"t": "list", "src": p, "path": "old", "title": "Kept: {version} {made}", "sub": "", "empty": "", "row_actions": []},
        {"t": "button", "label": "Go back to the previous version", "action": _a("Go back", p + "/back", confirm=f"Put {name} back on its previous version? If it changed its own data since, the old version may not read it.")},
        {"t": "list", "src": p, "path": "holes", "title": "{level}: {id}", "sub": "{in} fixed in: {fix}", "empty": ""},
        {"t": "button", "label": "Unlock this version", "action": _a("Unlock", p + "/unlock")}]}


PANELS = [
    {"id": "mangacare", "title": "Manga care", "sub": "Smaller pages, damaged chapters, why chapters are missing", "mgr": True, "place": "library", "blocks": [
        {"t": "kv", "src": "/v1/care/manga", "rows": [["Now", "{line}"], ["Done", "{progress}"], ["Space saved", "{saved}"], ["Size", "{from_to}"], ["Chapters repaired", "{fixed}"]]},
        {"t": "button", "label": "Turn on", "action": _a("On", "/v1/care/manga/on")}, {"t": "button", "label": "Turn off", "action": _a("Off", "/v1/care/manga/off")},
        {"t": "text", "text": "Pages are saved in a smaller format and empty margins are cut. Each new file is compared with the old one before it takes its place."},
        {"t": "list", "src": "/v1/care/manga", "path": "damaged", "title": "{chapter}", "sub": "{what}", "empty": "No damaged chapters found so far."},
        {"t": "kv", "src": "/v1/care/manga/missing", "rows": [["Missing chapters", "{line}"]]},
        {"t": "list", "src": "/v1/care/manga/missing", "path": "rows", "title": "{title} · {count} missing", "sub": "{text}", "empty": "",
         "row_actions": [_a("Search again", "/v1/manga/{id}/download-all")]}]},
    {"id": "servercare", "title": "Server care", "sub": "Start time, safe mode, database checks, clean-up", "mgr": True, "place": "server", "blocks": [
        {"t": "kv", "src": "/v1/care/server", "rows": [["Mode", "{mode}"], ["Last start took", "{last}"], ["Usually", "{usual}"], ["Old safety copies", "{copies}"]]},
        {"t": "chart", "src": "/v1/care/server", "y": "seconds", "label": "Seconds until the server answered, each start"},
        {"t": "list", "src": "/v1/care/server", "path": "slow", "title": "{name}", "sub": "{s} s of the last start", "empty": "No slow parts."},
        {"t": "list", "src": "/v1/care/server", "path": "databases", "title": "{name}", "sub": "{state} · {mb} MB", "empty": "The databases are checked once a day."},
        {"t": "button", "label": "Check the databases now", "action": _a("Check", "/v1/care/server/databases")},
        {"t": "button", "label": "Remove old safety copies now", "action": _a("Remove", "/v1/care/server/copies", confirm="Remove .before- copies older than 30 days? The newest copy of each file stays.")},
        {"t": "button", "label": "Restart in safe mode", "action": _a("Safe mode", "/v1/care/server/safe", confirm="Restart with only the basics? Films, manga and the rest stay off until you go back to normal.")},
        {"t": "button", "label": "Restart in normal mode", "action": _a("Normal", "/v1/care/server/normal", confirm="Restart the server in normal mode?")}]},
    {"id": "containercare", "title": "Container care", "sub": "Locked versions, what changed, go back, known holes", "mgr": True, "place": "server", "blocks": [
        {"t": "kv", "src": "/v1/care/containers", "rows": [["Versions", "{line}"]]},
        {"t": "button", "label": "Lock all to the version they run now", "action": _a("Lock", "/v1/care/containers/lock", confirm="Lock every container to the exact version that runs now? Nothing restarts.")},
        {"t": "button", "label": "Check all for known holes", "action": _a("Check", "/v1/care/containers/holes")},
        {"t": "list", "src": "/v1/care/containers", "path": "rows", "title": "{name}", "sub": "{line} {busy}", "open": "container-{name}"}]},
    {"id": "deadlinks", "title": "Dead links", "sub": "Links in your saved pages that are gone", "mgr": True, "place": "library", "blocks": [
        {"t": "kv", "src": "/v1/care/links", "rows": [["Links", "{line}"]]},
        {"t": "button", "label": "Check now", "action": _a("Check", "/v1/care/links/check")},
        {"t": "list", "src": "/v1/care/links", "path": "rows", "title": "{url}", "sub": "{why}. {kind}", "empty": "No dead links.",
         "row_actions": [{"label": "Old copy", "native": "open", "url": "https://web.archive.org/web/{url}"}]}]},
]


_get = panels.get


def _get_with_containers(pid: str, manager: bool, perms: set[str] | None) -> dict[str, Any] | None:
    """One container's page is made when it is opened (not for every list of pages: that would ask Docker each time)."""
    if pid.startswith("container-"):
        return _container_panel(pid[10:]) if manager and all(c.isalnum() or c in "_.-" for c in pid[10:]) else None
    return _get(pid, manager, perms)


panels.get = _get_with_containers
panels.EXTRA_SOURCES.append(lambda: PANELS)
ALERT_SOURCES.append(server_care.alerts)
