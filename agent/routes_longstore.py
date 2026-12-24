"""Long storage for books, films and series (owner request 2026-11-23).

Like the manga "long storage" shelf: a finished book, film or series is HIDDEN from the app's lists, not moved
("Don't need to move the films, series... just hide it"). One exception: a file that sits on the SSD is moved to
the hard drive (`~/Long storage/<kind>/`), and moved back when it is restored. Today every library is already on
the hard drive, so that only matters for a library folder added on the SSD later.

  GET  /v1/longstore                       {hidden: {kind: {key: {title, at, moved?}}}, auto: {kind: bool}}
  POST /v1/longstore/hide  {kind, key, title, hide}   hide (or restore) one item
  POST /v1/longstore/auto  {kind, on}                 "always send finished ones" for that kind
  POST /v1/longstore/delete {kind, key}               delete instead: into the library's .trash folder (undo from the
                                                      PC); a film/series is also unmonitored in Radarr/Sonarr so it is
                                                      not downloaded again

kind: books | movies | tv. key: the library book id, or the Jellyfin item id.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request

import archive_plan
import taste
from server_app import app, auth, library, manager_auth, profiles
from server_config import CONFIG_PATH

KINDS = ("books", "movies", "tv")
STATE = CONFIG_PATH.parent / "longstore.json"
LONG_DIR = Path.home() / "Long storage"
HDD_DEV = os.stat(Path.home()).st_dev          # the big hard drive (/home)
# Jellyfin sees the libraries under /media; these are the same folders on the server (docker mounts)
JF_MOUNTS = {"/media/movies": Path.home() / "Movies", "/media/tv": Path.home() / "TV", "/media/tvshows": Path.home() / "Videos" / "TV Shows",
             "/media/books": Path.home() / "Books",
             "/media/music": Path.home() / "Music", "/media/downloads": Path.home() / "Downloads" / "torrents"}
_lock = threading.Lock()


def load() -> dict[str, Any]:
    try:
        d = json.loads(STATE.read_text())
    except (OSError, ValueError):
        d = {}
    d.setdefault("hidden", {})
    d.setdefault("auto", {})
    for k in KINDS:
        d["hidden"].setdefault(k, {})
        # 2026-11-23 (owner): watched films / series / anime go to the hidden Watched page by themselves;
        # books still ask. Each switch can be turned off in that page.
        d["auto"].setdefault(k, k != "books")
    return d


def save(d: dict[str, Any]) -> None:
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1))
    tmp.replace(STATE)


def on_ssd(p: Path) -> bool:
    try:
        return os.stat(p).st_dev != HDD_DEV
    except OSError:
        return False


def host_path(jf_path: str) -> Path | None:
    for inside, outside in JF_MOUNTS.items():
        if jf_path == inside or jf_path.startswith(inside + "/"):
            return outside / jf_path[len(inside):].lstrip("/")
    return None


def _jf_path(iid: str) -> tuple[Path | None, dict[str, Any]]:
    import routes_jellyfin
    jf = routes_jellyfin.client()
    raw = jf.http.call(f"/Items/{iid}?userId={jf._user_id()}") or {}
    p = host_path(str(raw.get("Path") or ""))
    return p, raw


def item_path(kind: str, key: str) -> Path | None:
    if kind == "books":
        return library.find("books", key)
    p, _ = _jf_path(key)
    return p


def _move(src: Path, dst_dir: Path) -> Path:
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst, n = dst_dir / src.name, 1
    while dst.exists():
        dst = dst_dir / f"{src.stem} ({n}){src.suffix}"
        n += 1
    shutil.move(str(src), str(dst))
    return dst


def auto_set(kind: str, on: bool) -> dict[str, Any]:
    """Flip one auto-send switch. File moves and state writes stay on a worker, never the API loop."""
    with _lock:
        d = load()
        d["auto"][kind] = bool(on)
        save(d)
    return d


def hide(kind: str, key: str, title: str, on: bool) -> dict[str, Any]:
    with _lock:
        d = load()
        shelf = d["hidden"][kind]
        if on:
            entry = {"title": title[:200], "at": int(time.time())}
            if (shelf.get(key) or {}).get("moved"):   # hidden twice: still know where the file came from
                entry["moved"] = shelf[key]["moved"]
            try:
                p = item_path(kind, key)
            except Exception:  # noqa: BLE001 - hiding works without knowing the file
                p = None
            if p is not None and p.exists() and on_ssd(p):
                to = _move(p, LONG_DIR / kind)
                entry["moved"] = {"from": str(p), "to": str(to)}
            shelf[key] = entry
        else:
            entry = shelf.pop(key, None) or {}
            mv = entry.get("moved") or {}
            if mv.get("to") and Path(mv["to"]).exists() and not Path(mv["from"]).exists():
                Path(mv["from"]).parent.mkdir(parents=True, exist_ok=True)
                shutil.move(mv["to"], mv["from"])
        save(d)
    if kind == "books" and (on and shelf.get(key, {}).get("moved") or not on and entry.get("moved")):
        library.scan("books", True)
    return {"ok": True, "hidden": on, "moved": bool((shelf.get(key) or entry).get("moved"))}


def _unmonitor(kind: str, raw: dict[str, Any]) -> str:
    """Stop Radarr/Sonarr from fetching a deleted film/series again. Matched by title and year."""
    import routes_arr
    app_name = "radarr" if kind == "movies" else "sonarr"
    try:
        c = routes_arr.client(app_name)
        name, year = str(raw.get("Name") or "").lower(), int(raw.get("ProductionYear") or 0)
        items = c.http.call(routes_arr.arr_mod.ITEM[app_name]["list"]) or []
        hit = next((x for x in items if str(x.get("title") or "").lower() == name
                    and (not year or abs(int(x.get("year") or 0) - year) <= 1)), None)
        if hit is None:
            return f"not found in {app_name.title()}"
        hit["monitored"] = False
        c.http.call(f"{routes_arr.arr_mod.ITEM[app_name]['list']}/{hit['id']}", hit, method="PUT")
        return f"{app_name.title()} stopped watching it"
    except Exception as e:  # noqa: BLE001
        return f"{app_name.title()}: {str(e)[:80]}"


def delete(kind: str, key: str) -> dict[str, Any]:
    note = ""
    if kind == "books":
        f = library.find("books", key)
        if f is None:
            raise HTTPException(404, "that book is not on the server any more")
        root = next((r for r in library.dirs["books"] if r == f.parent or r in f.parents), f.parent)
        _move(f, root / ".trash")
        library.scan("books", True)
    else:
        p, raw = _jf_path(key)
        if p is None or not p.exists():
            raise HTTPException(404, "can't find that file on the server")
        root = next((r for r in JF_MOUNTS.values() if r in p.parents), p.parent)
        # a film inside its own folder ("Name (Year)/Name.mkv") goes as the whole folder; a series path is its folder
        target = p.parent if kind == "movies" and p.parent != root and p.is_file() else p
        _move(target, root / ".trash")
        note = _unmonitor(kind, raw)
        try:
            import routes_jellyfin
            routes_jellyfin.client().scan()
        except Exception:  # noqa: BLE001
            pass
    with _lock:
        d = load()
        d["hidden"][kind].pop(key, None)
        save(d)
    return {"ok": True, "note": note}


def _gate(request: Request, kind: str, delete: bool = False) -> None:
    """The manager device, or (2026-11-23: the Books mini app is its own device, signed in as the owner's account)
    a signed-in account allowed that kind. Deleting needs the manager or an account with the Manage switch."""
    try:
        manager_auth(request)
        return
    except HTTPException:
        pass
    if request.headers.get("x-profile-session"):
        from routes_cloud import profile_session
        who = profile_session(request)
        if delete:
            ok = profiles.has_perm(who, "manage")
        elif kind == "books":
            ok = profiles.has_perm(who, "books")
        else:
            ok = profiles.can_media(who, "movies" if kind == "movies" else "series")
        if ok:
            return
    raise HTTPException(403, "this account can't change long storage" if not delete else "only the manager can delete")


def _kind(v: Any) -> str:  # noqa: ANN401
    k = str(v or "")
    if k not in KINDS:
        raise HTTPException(400, "kind: books, movies or tv")
    return k


@app.get("/v1/longstore", dependencies=[Depends(auth)])
async def longstore_get() -> Any:  # noqa: ANN401
    return await asyncio.to_thread(load)


@app.post("/v1/longstore/hide", dependencies=[Depends(auth)])
async def longstore_hide(request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    _gate(request, _kind(b.get("kind")))
    key = str(b.get("key") or "").strip()
    if not key:
        raise HTTPException(400, "key missing")
    return await asyncio.to_thread(hide, _kind(b.get("kind")), key, str(b.get("title") or ""), bool(b.get("hide", True)))


@app.post("/v1/longstore/auto", dependencies=[Depends(auth)])
async def longstore_auto(request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    kind = _kind(b.get("kind"))
    _gate(request, kind)
    return await asyncio.to_thread(auto_set, kind, bool(b.get("on")))


@app.post("/v1/longstore/delete", dependencies=[Depends(auth)])
async def longstore_delete(request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    _gate(request, _kind(b.get("kind")), delete=True)
    key = str(b.get("key") or "").strip()
    if not key:
        raise HTTPException(400, "key missing")
    # Owner 2026-11-30: a 👍 liked film / series / book is protected from clean-up. Deleting it needs force (or
    # removing the like first), so a bulk "delete watched" can never take it by accident.
    if not b.get("force") and taste.Taste.load().protected(_kind(b.get("kind")), key, str(b.get("title") or "")):
        raise HTTPException(409, "You liked this (👍), so it is protected. Remove the like first to delete it.")
    return await asyncio.to_thread(delete, _kind(b.get("kind")), key)


@app.post("/v1/longstore/archive/plan", dependencies=[Depends(auth)])
async def longstore_archive_plan(request: Request) -> Any:  # noqa: ANN401
    """Preview safe ZIP candidates only; the trial zip is made on /fast and removed."""
    b = await request.json()
    try:
        return await asyncio.to_thread(
            archive_plan.plan,
            kinds=b.get("kinds") or archive_plan.KINDS,
            min_bytes=int(b.get("min_bytes") or archive_plan.DEFAULT_MIN_BYTES),
            min_files=int(b.get("min_files") or archive_plan.DEFAULT_MIN_FILES),
            limit=int(b.get("limit") or archive_plan.DEFAULT_LIMIT),
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, str(exc))


@app.post("/v1/longstore/archive/apply", dependencies=[Depends(manager_auth)])
async def longstore_archive_apply(request: Request) -> Any:  # noqa: ANN401
    """Owner-only: make new ZIPs for paths that are still safe in a fresh plan. No deletes."""
    b = await request.json()
    if not b.get("approve"):
        raise HTTPException(400, "approve=true required")
    paths = b.get("paths")
    if not isinstance(paths, list) or not paths:
        raise HTTPException(400, "paths: list of folders from the plan")
    try:
        return await asyncio.to_thread(
            archive_plan.apply,
            paths,
            approve=True,
            kinds=b.get("kinds") or archive_plan.KINDS,
            min_bytes=int(b.get("min_bytes") or archive_plan.DEFAULT_MIN_BYTES),
            min_files=int(b.get("min_files") or archive_plan.DEFAULT_MIN_FILES),
            limit=int(b.get("limit") or archive_plan.DEFAULT_LIMIT),
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, str(exc))
