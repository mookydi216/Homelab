"""One downloads inbox (owner pick 4, 2026-11-16): everything coming in, in one list - qBittorrent torrents and the
Radarr / Sonarr / Lidarr queues - plus what finished lately; a big torrent (2 GB and up) also notifies the phone.

  GET  /v1/inbox      {items: [{src, id, title, detail, pct, state, eta_s, size, done, category}], ready: [...], errors: {src: why}}
                      src: torrent | radarr | sonarr | lidarr | manga (2026-12-07: chapters the server is fetching)
Manager devices only. A finished download stays in `ready` for 12 h.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import sys
import threading
import time
from typing import Any

from fastapi import Depends

import background
import jsonfile
from server_app import ALERT_SOURCES, CONFIG_PATH, app, manager_auth

STATE = CONFIG_PATH.parent / "inbox.json"
READY_FOR = 12 * 3600
try:
    _st: dict[str, Any] = json.loads(STATE.read_text(encoding="utf-8"))
except (OSError, ValueError):
    _st = {}
_st.setdefault("done", {})     # hash -> last seen finished (epoch, to the day)
_st.setdefault("ready", {})    # hash -> {name, at}
_lock = threading.Lock()


def _torrents() -> list[dict[str, Any]]:
    import routes_torrents
    return routes_torrents.client().torrents()


def _manga() -> list[dict[str, Any]]:
    """2026-12-07 (owner: "there is no place to see all the downloads progress"): manga chapters the server is
    fetching right now, from manga.download_progress(), named by the follow list."""
    import manga
    prog = manga.download_progress()
    if not prog:
        return []
    names = {}
    try:
        names = {str(f.get("id")): str(f.get("title") or "") for f in manga.following()}
    except Exception:  # noqa: BLE001 - a title is nice to have
        pass
    out = []
    for mid, p in prog.items():
        total, done = int(p.get("total") or 0), int(p.get("done") or 0)
        finished = bool(p.get("finished"))
        out.append({"src": "manga", "id": mid, "title": names.get(mid) or "Manga " + mid[:8],
                    "detail": f"{done} of {total} chapters" if total else "looking for chapters",
                    "pct": round(done * 100 / total, 1) if total else 0, "state": p.get("error") or ("finished" if finished else "downloading"),
                    "eta_s": None, "size": None, "done": finished, "category": "manga"})
    return out


def _arr(name: str) -> list[dict[str, Any]]:
    import routes_arr
    return routes_arr.client(name).queue()


# DL-01: four independent services used to be polled one after another, so one slow *arr app held the whole
# inbox past the phone's 30 s timeout. Fan them out together, cap each at 10 s, and share a 2 s answer between
# overlapping 5 s polls. The payload shape (items / ready / errors) is unchanged.
_CACHE_FOR = 2.0
_GATHER_CACHE: tuple[float, dict[str, Any]] = (0.0, {})
_GATHER_LOCK = threading.Lock()
_SOURCE_TIMEOUT = 10.0


async def _source_rows(name: str, fn: Any) -> tuple[str, list[dict[str, Any]], str]:  # noqa: ANN401
    try:
        rows = await asyncio.wait_for(asyncio.to_thread(fn), timeout=_SOURCE_TIMEOUT)
        return name, list(rows), ""
    except TimeoutError:
        return name, [], "timed out"
    except Exception as e:  # noqa: BLE001 - one broken integration must not hide the other three
        return name, [], str(getattr(e, "detail", e))[:200]


async def gather_async() -> dict[str, Any]:
    global _GATHER_CACHE
    now = time.time()
    with _GATHER_LOCK:
        cached = _GATHER_CACHE[1]
        if cached and now - _GATHER_CACHE[0] < _CACHE_FOR:
            return cached

    jobs = [_source_rows("torrent", _torrents), _source_rows("manga", _manga)]
    jobs += [_source_rows(name, lambda name=name: _arr(name)) for name in ("radarr", "sonarr", "lidarr")]
    results = await asyncio.gather(*jobs)
    items: list[dict[str, Any]] = []
    errors: dict[str, str] = {}
    for name, rows, err in results:
        if err:
            errors[name] = err
        elif name == "manga":
            items.extend(rows)
        elif name == "torrent":
            for t in rows:
                items.append({"src": "torrent", "id": t.get("hash"), "title": t.get("name"), "detail": t.get("category") or "",
                              "pct": t.get("pct", 0), "state": t.get("state"), "eta_s": t.get("eta"),
                              "size": t.get("size") or t.get("total_size"), "done": bool(t.get("done")),
                              "category": t.get("category") or "", "added": t.get("added_on") or 0})
        else:
            for q in rows:
                items.append({"src": name, "id": str(q.get("id")), "title": q.get("title"),
                              "detail": q.get("detail") or q.get("release") or "", "pct": q.get("progress", 0),
                              "state": q.get("state") or q.get("status"), "eta_s": None, "size": q.get("size"),
                              "done": False, "category": name, "messages": q.get("messages") or []})
    items.sort(key=lambda i: (i["done"], -(i.get("added") or 0)))
    with _lock:
        ready = [{"id": h, **v} for h, v in _st["ready"].items()]
    out = {"items": items, "ready": sorted(ready, key=lambda r: -r["at"]), "errors": errors}
    with _GATHER_LOCK:
        _GATHER_CACHE = (time.time(), out)
    return out


def gather() -> dict[str, Any]:
    """Sync entry point for callers/tests that are not already on an event loop."""
    return asyncio.run(gather_async())


def _check_finished() -> None:
    ts = _torrents()
    now = time.time()
    first = not _st["done"]
    with _lock:
        before = json.dumps(_st)
        for t in ts:
            h = str(t.get("hash"))
            if t.get("done") and h not in _st["done"]:
                _st["done"][h] = now
                if not first:   # the first look only learns what was already finished
                    _st["ready"][h] = {"name": t.get("name"), "at": now, "category": t.get("category") or ""}
                    if int(t.get("size") or t.get("total_size") or 0) >= 2 * 1024**3:   # Q3: a big one -> notify
                        import jobs_done
                        jobs_done.done(f"torrent:{h[:12]}", f"Download finished: {t.get('name')}")
            elif t.get("done") and now - _st["done"][h] > 86400:
                _st["done"][h] = now   # still there: a restarting qBittorrent that lists nothing must not make it "new" again
        _st["ready"] = {h: v for h, v in _st["ready"].items() if now - v["at"] < READY_FOR}
        live = {str(t.get("hash")) for t in ts}
        _st["done"] = {h: v for h, v in _st["done"].items() if h in live or now - v < 30 * 86400}
        after = json.dumps(_st)
        if after != before:
            jsonfile.write(STATE, after, private=True)


def alerts() -> list[dict[str, Any]]:
    # 2026-11-23 (owner: "stop the finished downloading warnings"): a finished download is news, not a warning -
    # it stays in the Downloads inbox, it no longer becomes an alert on Home.
    return []


ALERT_SOURCES.append(alerts)


def _loop() -> None:
    # DL-12: a small jitter on startup and exponential backoff after an outage; a healthy poll stays at 120 s.
    time.sleep(60 + random.uniform(0, 10))
    failures = 0
    while True:
        ok = False
        try:
            _check_finished()
            ok = True
        except Exception as e:  # noqa: BLE001 - qBittorrent may be down or not set up
            import routes_downloads
            if "not connected" not in str(e) and not routes_downloads._held_off():
                print(f"inbox: {e}", file=sys.stderr)
        failures = 0 if ok else min(8, failures + 1)
        base = 120 if ok else min(120 * 16, 120 * (2 ** failures))
        time.sleep(base * random.uniform(0.85, 1.15))


if os.environ.get("HOMELAB_FILES_INDEX", "1") != "0":
    background.start(_loop, "inbox")  # review START-04: starts after the server listens


@app.get("/v1/inbox", dependencies=[Depends(manager_auth)])
async def inbox() -> Any:  # noqa: ANN401
    return await gather_async()
