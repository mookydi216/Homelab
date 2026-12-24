"""qBittorrent from the phone (torrents.py talks to it). Manager devices only.

  GET    /v1/torrents?filter=&category=          {version, transfer: {dl_speed, up_speed, connection, dl_limit, up_limit}, count, downloading,
                                                  seeding, torrents: [{hash, name, progress, dlspeed, upspeed, state, eta, ratio, category,
                                                  size, total_size, added_on, completion_on, num_seeds, num_leechs, save_path, amount_left, done}]}
  POST   /v1/torrents/add {magnet | url | urls: [...], category?, paused?, torrent?: base64, filename?,
                            torrents?: [{filename, data: base64}, ...]}   -> {ok, added}
                            Mass upload: repeat `torrents` in multipart/form-data with many files, or send a JSON
                            array of base64 .torrent files. Both keep the old single-file form working.
                                                  (or multipart/form-data: urls, category, torrents=<file>)  -> {ok}
  POST   /v1/torrents/{hash}/pause | resume | recheck              {ok}   ("all" = every torrent)
  POST   /v1/torrents/{hash}/category {category}                    {ok}
  POST   /v1/torrents/{hash}/novpn | vpn                            move it to the no-VPN qBittorrent (:8086) or back
  DELETE /v1/torrents/{hash}?files=0|1                              {ok}
  POST   /v1/torrents/{hash}/delete {files?}                        the same, for screens that can only POST
  GET    /v1/torrents/settings                   {seeding, ratio_limit, ratio_action, seeding_time_limit_min, dl_limit_kib, up_limit_kib, ...}
  POST   /v1/torrents/settings {seeding?, ratio_limit?, ratio_action?: stop|remove|remove_files, seeding_time_limit_min?,
                                dl_limit_kib?, up_limit_kib?}   -> the new settings
  GET    /v1/torrents/categories                 {categories: {name: {name, save_path}}}
  POST   /v1/torrents/categories {name, save_path}    POST /v1/torrents/categories/defaults (movies, music, books)
  DELETE /v1/torrents/categories/{name}
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import threading
import time
import urllib.request
from typing import Any

from fastapi import Depends, HTTPException, Request

import arr as arr_mod
import background
import game_mode
import jsonfile
import torrents as tr_mod
from integrations import short_error
from server_app import CONFIG_PATH, app, manager_auth
from smart import integrations

_cache: dict[str, Any] = {"sig": "", "obj": None}
ADD_MAX = 10 * 1024 * 1024


def client() -> tr_mod.Qbit:
    c = integrations.get("qbittorrent")
    if not c:
        raise HTTPException(409, "qBittorrent is not connected yet (Server > Integrations)")
    sig = repr(sorted(c.items()))
    if _cache["sig"] != sig:  # keep the sign-in cookie between calls
        _cache.update(sig=sig, obj=tr_mod.Qbit(c["url"], c.get("user", ""), c.get("password", "")))
    return _cache["obj"]


# 2026-12-18 (owner pick F2: "turn off the VPN, or fix it, or add a feature to disable the VPN for certain torrents"):
# a second qBittorrent (~/services/qbittorrent-direct, :8086, host network, same login and folders) runs WITHOUT the
# WARP tunnel. A torrent marked "No VPN" is moved there (its data stays where it is and is rechecked, not downloaded
# again); "Back to VPN" moves it back. The list shows both, each row with `vpn: true|false`, and every action goes to
# whichever one holds the torrent. Nothing moves on its own.
_dcache: dict[str, Any] = {"sig": "", "obj": None}
DIRECT_URL = "http://127.0.0.1:8086"


def direct_client() -> tr_mod.Qbit | None:
    c = integrations.get("qbittorrent")
    if not c:
        return None
    url = (integrations.get("qbittorrent_direct") or {}).get("url") or DIRECT_URL
    sig = repr((url, c.get("user"), c.get("password")))
    if _dcache["sig"] != sig:
        _dcache.update(sig=sig, obj=tr_mod.Qbit(url, c.get("user", ""), c.get("password", ""), timeout=5))
    return _dcache["obj"]


def _direct_rows(filter_: str = "", category: str | None = None) -> list[dict[str, Any]]:
    d = direct_client()
    if d is None:
        return []
    try:
        rows = d.torrents(filter_, category)
    except Exception:  # noqa: BLE001 - the no-VPN instance is optional; its absence never breaks the list
        return []
    for r in rows:
        r["vpn"] = False
    return rows


def _owners(hashes: str, verb: str = "") -> list[tuple[tr_mod.Qbit, str]]:
    """Which qBittorrent holds which of these torrents: the no-VPN one those it has, the normal one the rest.
    "all" is the normal one, and for pausing / resuming also the no-VPN one when it runs."""
    d = direct_client()
    if hashes == "all":
        both = d is not None and verb in ("pause", "stop", "resume", "start") and _direct_up()
        return [(client(), hashes), (d, hashes)] if both else [(client(), hashes)]
    here: set[str] = set()
    if d is not None:
        try:
            here = {str(t.get("hash")).lower() for t in d.json(f"/torrents/info?hashes={hashes}") or []}
        except Exception:  # noqa: BLE001
            pass
    asked = hashes.split("|")
    out = [(d, "|".join(h for h in asked if h in here))] if here else []
    rest = "|".join(h for h in asked if h not in here)
    return [*out, (client(), rest)] if rest else out


def move_vpn(h: str, to_direct: bool) -> dict[str, Any]:
    src, dst = (client(), direct_client()) if to_direct else (direct_client(), client())
    if src is None or dst is None:
        raise tr_mod.QbitError("the no-VPN qBittorrent isn't running (~/services/qbittorrent-direct)")
    info = src.json(f"/torrents/info?hashes={h}")
    if not info:
        raise tr_mod.QbitError("that torrent isn't in the " + ("VPN" if to_direct else "no-VPN") + " qBittorrent")
    t = info[0]
    paused = str(t.get("state") or "").startswith(("paused", "stopped"))   # a paused torrent stays paused
    try:
        data = src.call("/torrents/export", {"hash": h})
        dst.add(torrent=(f"{h}.torrent", data), category=t.get("category") or "", savepath=t.get("save_path") or "",
                paused=paused)
    except Exception:  # noqa: BLE001 - no metadata yet (magnet still resolving): hand over the magnet link instead
        dst.add(urls=[t.get("magnet_uri") or f"magnet:?xt=urn:btih:{h}"], category=t.get("category") or "",
                savepath=t.get("save_path") or "", paused=paused)
    src.delete(h, False)       # data stays on disk; the other one rechecks it and carries on
    return {"ok": True, "vpn": not to_direct, "name": t.get("name")}


async def _call(fn: Any, *a: Any, **kw: Any) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(fn, *a, **kw)
    except HTTPException:
        raise
    except (tr_mod.QbitError, ValueError) as e:
        raise HTTPException(400, str(e)) from None
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "qBittorrent: " + short_error(e)) from None


def _hash(h: str) -> str:
    try:
        return tr_mod.short_hashes(h)
    except tr_mod.QbitError as e:
        raise HTTPException(400, str(e)) from None


@app.get("/v1/torrents", dependencies=[Depends(manager_auth)])
async def torrents_list(filter: str = "", category: str | None = None) -> Any:  # noqa: ANN401, A002
    q = client()
    both = (lambda fn, *a: asyncio.gather(asyncio.to_thread(_direct_rows, filter, category), _call(fn, *a)))
    if filter or category is not None:
        extra, rows = await both(q.torrents, filter, category)
        for r in rows:
            r["vpn"] = True
        return {"torrents": tr_mod.active_first(rows + extra)}   # filter/category stay upstream; order only
    extra, view = await both(q.overview)
    for r in view.get("torrents", []):
        r["vpn"] = True
    view["torrents"] = tr_mod.active_first(view.get("torrents", []) + extra)
    view["count"] = len(view["torrents"])
    view["downloading"] = int(view.get("downloading") or 0) + sum(1 for t in extra if not t["done"])
    view["direct"] = {"running": direct_client() is not None and bool(extra or await asyncio.to_thread(_direct_up)),
                      "count": len(extra)}
    return view


def _direct_up() -> bool:
    d = direct_client()
    try:
        return bool(d and d.version())
    except Exception:  # noqa: BLE001
        return False


ADD_COUNT_MAX = 200


def _torrent_file(name: str, data: bytes) -> tuple[str, bytes]:
    """One checked .torrent file: reject junk before anything reaches qBittorrent."""
    name = str(name or "file.torrent").replace("\\", "/").split("/")[-1][:180] or "file.torrent"
    if not name.lower().endswith(".torrent"):
        name += ".torrent"
    if not data:
        raise HTTPException(400, f"{name} is empty")
    if len(data) > ADD_MAX:
        raise HTTPException(413, f"{name} is too big (limit 10 MB)")
    if data[:1] != b"d":
        raise HTTPException(400, f"{name} isn't a .torrent file")
    return name, data


@app.post("/v1/torrents/add", dependencies=[Depends(manager_auth)])
async def torrents_add(request: Request) -> Any:  # noqa: ANN401
    """Add links and/or any number of .torrent files. Accepts the old single-file body too."""
    urls: list[str] = []
    files: list[tuple[str, bytes]] = []
    if request.headers.get("content-type", "").startswith("multipart/"):
        form = await request.form()
        category, paused = str(form.get("category") or ""), str(form.get("paused") or "") in ("1", "true")
        urls = [u for u in str(form.get("urls") or "").splitlines() if u.strip()]
        # Starlette keeps every part with the same name, so a mass upload is just repeated `torrents` parts.
        for f in list(form.getlist("torrents")) + list(form.getlist("torrent")):
            if f is not None and hasattr(f, "read"):
                files.append(_torrent_file(getattr(f, "filename", "") or "file.torrent", await f.read()))
    else:
        try:
            b = await request.json()
        except Exception:  # noqa: BLE001
            raise HTTPException(400, "send JSON {magnet | url | torrent: base64, torrents: [{filename, data}], category?}") from None
        category, paused = str(b.get("category") or ""), bool(b.get("paused"))
        urls = [str(u).strip() for u in (b.get("urls") or []) if str(u).strip()]
        urls += [str(b[k]).strip() for k in ("magnet", "url") if str(b.get(k) or "").strip()]
        if b.get("torrent"):
            try:
                files.append(_torrent_file(str(b.get("filename") or "file.torrent"),
                                           base64.b64decode(str(b["torrent"]), validate=True)))
            except HTTPException:
                raise
            except Exception:  # noqa: BLE001
                raise HTTPException(400, "torrent must be the .torrent file as base64") from None
        mass = b.get("torrents") or []
        if not isinstance(mass, list):
            raise HTTPException(400, "torrents must be a list of {filename, data}")
        if len(mass) > ADD_COUNT_MAX:
            raise HTTPException(413, f"too many .torrent files at once (limit {ADD_COUNT_MAX})")
        for i, item in enumerate(mass):
            if isinstance(item, str):
                name, raw = f"file-{i + 1}.torrent", item
            elif isinstance(item, dict):
                name = str(item.get("filename") or item.get("name") or f"file-{i + 1}.torrent")
                raw = item.get("data") or item.get("torrent") or ""
            else:
                raise HTTPException(400, "each torrent needs a filename and base64 data")
            try:
                files.append(_torrent_file(name, base64.b64decode(str(raw), validate=True)))
            except HTTPException:
                raise
            except Exception:  # noqa: BLE001
                raise HTTPException(400, f"{name}: torrent data must be base64") from None
    for u in urls:
        if not u.lower().startswith(("magnet:?", "http://", "https://", "bc://bt/")):
            raise HTTPException(400, "a magnet link or an http(s) address of a .torrent file")
    if len(files) > ADD_COUNT_MAX:
        raise HTTPException(413, f"too many .torrent files at once (limit {ADD_COUNT_MAX})")
    await _call(client().add, urls, None, category, paused, files)
    return {"ok": True, "added": len(files) + len(urls)}


@app.get("/v1/torrents/settings", dependencies=[Depends(manager_auth)])
async def torrents_settings() -> Any:  # noqa: ANN401
    return await _call(client().settings)


@app.post("/v1/torrents/settings", dependencies=[Depends(manager_auth)])
async def torrents_settings_set(body: dict[str, Any]) -> Any:  # noqa: ANN401
    return await _call(client().set_settings, body)


@app.get("/v1/torrents/categories", dependencies=[Depends(manager_auth)])
async def torrents_categories() -> Any:  # noqa: ANN401
    return {"categories": await _call(client().categories)}


@app.post("/v1/torrents/categories", dependencies=[Depends(manager_auth)])
async def torrents_category_save(body: dict[str, Any]) -> Any:  # noqa: ANN401
    await _call(client().save_category, str(body.get("name", "")).strip(), str(body.get("save_path", "")).strip())
    return {"categories": await _call(client().categories)}


@app.post("/v1/torrents/categories/defaults", dependencies=[Depends(manager_auth)])
async def torrents_category_defaults() -> Any:  # noqa: ANN401
    made = await _call(client().ensure_default_categories)
    return {"made": made, "categories": await _call(client().categories)}


@app.delete("/v1/torrents/categories/{name}", dependencies=[Depends(manager_auth)])
async def torrents_category_remove(name: str) -> Any:  # noqa: ANN401
    await _call(client().remove_category, name)
    return {"ok": True}


_VERBS: dict[str, Any] = {
    "top": lambda q, h, b: q.call("/torrents/topPrio", {"hashes": h}),
    "up": lambda q, h, b: q.call("/torrents/increasePrio", {"hashes": h}),
    "down": lambda q, h, b: q.call("/torrents/decreasePrio", {"hashes": h}),
    "bottom": lambda q, h, b: q.call("/torrents/bottomPrio", {"hashes": h}),
    "pause": lambda q, h, b: q.pause(h),
    "stop": lambda q, h, b: q.pause(h),
    "resume": lambda q, h, b: q.resume(h),
    "start": lambda q, h, b: q.resume(h),
    "recheck": lambda q, h, b: q.recheck(h),
    "reannounce": lambda q, h, b: q.reannounce(h),     # "Retry" on a stalled download: ask the trackers for peers again
    "category": lambda q, h, b: q.set_category(h, str(b.get("category", ""))),
    "delete": lambda q, h, b: q.delete(h, bool(b.get("files"))),
}


@app.post("/v1/torrents/{h}/{verb}", dependencies=[Depends(manager_auth)])
async def torrents_verb(h: str, verb: str, request: Request) -> Any:  # noqa: ANN401
    hashes = _hash(h)
    if verb in ("novpn", "vpn"):
        if hashes == "all" or "|" in hashes:
            raise HTTPException(400, "move one torrent at a time")
        return await _call(move_vpn, hashes, verb == "novpn")
    if verb == "better":     # I3: look for a better-shared copy of this one torrent now
        res = await asyncio.to_thread(_swap_pass, 0, hashes)
        r = res[0] if res else {"result": "no better copy found right now"}
        return {"ok": True, **r}
    body: dict[str, Any] = {}
    if verb in ("category", "delete"):
        try:
            got = await request.json()
            body = got if isinstance(got, dict) else {}
        except Exception:  # noqa: BLE001
            pass
    if verb not in _VERBS:
        raise HTTPException(404, "pause, resume, recheck, reannounce, category, delete, novpn, vpn, better, top, up, down "
                                 "or bottom")
    for q, part in await asyncio.to_thread(_owners, hashes, verb):
        await _call(_VERBS[verb], q, part, body)
    if verb in ("top", "up"):   # a torrent the owner moves up is no longer "sent to the back of the line"
        await asyncio.to_thread(_forget_parked, hashes)
    return {"ok": True}


@app.delete("/v1/torrents/{h}", dependencies=[Depends(manager_auth)])
async def torrents_delete(h: str, files: int = 0) -> Any:  # noqa: ANN401
    for q, part in await asyncio.to_thread(_owners, _hash(h)):
        await _call(q.delete, part, bool(files))
    return {"ok": True}


# 2026-12-18 (owner: "fix these frozen downloads"): what the owner asked for himself (PC games, books, manga, music he
# picked) must never wait behind the automatic TV/anime queue. qBittorrent allows 12 active torrents and stuck ones (no
# reachable seeders behind the WARP tunnel) were holding every slot, so new wanted downloads sat "queued" for hours.
# Every 10 min: a wanted-category download that is queued is force-started; a stuck one (no data for 30 min) gets its
# trackers asked for fresh peers. Paused/stopped downloads are never touched (they resume only on the owner's word).
WANTED_FIRST = ("pc-games", "books", "manga", "audiobooks")


def _wanted_first_pass() -> dict[str, int]:
    q = client()
    rows = q.json("/torrents/info") or []
    wanted = [t for t in rows if t.get("category") in WANTED_FIRST and float(t.get("progress") or 0) < 1]
    sent_back = _sent_back()     # a stuck one waits for its turn in the line, it isn't pushed to the front again
    queued = [t["hash"] for t in wanted if t.get("state") == "queuedDL" and t["hash"] not in sent_back]
    stuck = [t["hash"] for t in wanted if str(t.get("state")) in ("stalledDL", "metaDL", "forcedMetaDL")]
    if queued:
        q.call("/torrents/setForceStart", {"hashes": "|".join(queued), "value": "true"})
    if stuck:
        q.call("/torrents/reannounce", {"hashes": "|".join(stuck)})
    return {"started": len(queued), "reannounced": len(stuck)}


# 2026-12-18 (owner picked "B and C" for the stuck downloads): a wanted download stuck for hours with (almost) nothing
# done gets a better-shared copy of the same thing added next to it (Prowlarr, same kind: audiobook vs ebook vs game,
# most seeders). The stuck one keeps running (C) - whichever finishes first is used. One swap per torrent, remembered.
_SWAP_NOISE = {"unabridged", "abridged", "audiobook", "audio", "book", "books", "m4b", "mp3", "epub", "mobi", "pdf", "azw3",
               "kbps", "64k", "128k", "retail", "repack", "v1", "the", "of", "and", "a", "by", "series", "novel",
               "unb", "multi9", "dlcs", "all", "dodi", "fitgirl", "nlch", "elamigos", "gog", "steam"}
_SWAP_CATS = {"books": ([7000, 7020, 3030], 0), "audiobooks": ([3030], 0), "pc-games": ([4000, 4050], 0)}


def _swap_words(name: str) -> list[str]:
    name = re.sub(r"\[[^\]]*\]|\([^)]*(19|20)\d\d[^)]*\)|\bv?\d+(\.\d+){1,}\b", " ", name)   # [group], (2002), v1.2.3
    return [w for w in re.findall(r"[a-z0-9]+", name.lower()) if len(w) > 1 and w not in _SWAP_NOISE
            and not re.fullmatch(r"\d{2,3}k|\d{3,4}p|x26[45]|\d+", w)][:8]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a: Any, **k: Any) -> None:  # noqa: ANN401
        return None


def _swap_pass(min_hours: float = 12.0, only: str = "") -> list[dict[str, Any]]:
    cfg = integrations.get("prowlarr")
    if not cfg:
        return []
    store_p = CONFIG_PATH.parent / "torrent-swaps.json"
    store = jsonfile.load(store_p, {})
    q = client()
    pl = arr_mod.Arr("prowlarr", cfg["url"], cfg["api_key"])
    all_rows = q.json("/torrents/info") or []
    have = {str(t.get("name", "")).lower() for t in all_rows}
    now, out = time.time(), []
    for t in all_rows:
        cat, h = t.get("category"), t.get("hash")
        prev = store.get(h) or {}
        if only:      # 2026-12-18 (I3): the owner pressed "Find a better copy" on this one - no waiting rules
            if h != only:
                continue
            if cat not in _SWAP_CATS:
                out.append({"hash": h, "name": t.get("name"), "result": "only books, audiobooks and PC games can be "
                            "swapped here - for shows and films use Sonarr/Radarr's search"})
                continue
        else:
            tried_recently = prev and (prev.get("result") == "added" or now - float(prev.get("ts") or 0) < 3 * 86400)
            if cat not in _SWAP_CATS or tried_recently or float(t.get("progress") or 0) > 0.05:
                continue
            if not str(t.get("state")).startswith(("stalledDL", "metaDL", "forcedMetaDL", "queuedDL", "forcedDL")):
                continue
            if now - float(t.get("added_on") or now) < min_hours * 3600 or int(t.get("dlspeed") or 0) > 20_000:
                continue
        words = _swap_words(str(t.get("name") or ""))
        if len(words) < 2:
            continue
        size = int(t.get("size") or t.get("total_size") or 0)
        audio = size > 60_000_000 if cat == "books" else None
        try:
            rows = pl.prowlarr_search(" ".join(words), 50, _SWAP_CATS[cat][0])
        except Exception as e:  # noqa: BLE001
            out.append({"name": t["name"], "result": "search failed: " + short_error(e)})
            continue
        best = None
        for r in rows:
            got = set(_swap_words(r.get("title") or ""))
            seeds = int(r.get("seeders") or 0)
            if r.get("protocol") not in (None, "torrent") or seeds < 3 or not got:
                continue
            need = 1.0 if len(set(words)) <= 5 else 0.85   # every word of a short title: never another book of a series
            if len(set(words) & got) / len(set(words)) < need or str(r.get("title", "")).lower() in have:
                continue
            rs = int(r.get("size") or 0)
            if audio is not None and rs and (rs > 60_000_000) != audio:      # keep audiobook vs ebook
                continue
            if cat == "pc-games" and size and rs and not (size * 0.5 <= rs <= size * 2.5):
                continue
            if best is None or seeds > int(best.get("seeders") or 0):
                best = r
        if not best:
            store[h] = {"ts": int(now), "result": "no better copy found", "name": t["name"]}
            out.append({"name": t["name"], "result": "no better copy found"})
            continue
        link = best.get("magnetUrl") or ""
        data = b""
        if not link and best.get("downloadUrl"):
            try:
                with urllib.request.build_opener(_NoRedirect).open(best["downloadUrl"], timeout=30) as resp:
                    data = resp.read(ADD_MAX)
            except Exception as e:  # noqa: BLE001 - a redirect to a magnet link lands here
                loc = getattr(e, "headers", {}).get("Location", "") if hasattr(e, "headers") else ""
                link = loc if str(loc).startswith("magnet:") else ""
        try:
            q.add(urls=[link] if link else None, torrent=("swap.torrent", data) if data and not link else None, category=cat)
        except Exception as e:  # noqa: BLE001
            out.append({"name": t["name"], "result": "couldn't add: " + short_error(e)})
            continue
        store[h] = {"ts": int(now), "result": "added", "name": t["name"], "new": best.get("title"), "seeders": best.get("seeders")}
        out.append({"name": t["name"], "result": f"added {best.get('title')} ({best.get('seeders')} sharing)"})
    try:
        jsonfile.save(store_p, store, indent=1)
    except OSError:
        pass
    return out


@app.post("/v1/torrents/swap-stuck", dependencies=[Depends(manager_auth)])
async def torrents_swap_stuck(hours: float = 12.0) -> Any:  # noqa: ANN401
    return {"items": await _call(_swap_pass, hours)}


# 2026-12-18 (owner: "make stalled stuff free up download slots" -> then: "make it go back to the line, not retry after
# another download finishes"): a download that got no data for 30 min goes to the BACK of qBittorrent's queue (bottom
# priority, force-start cleared) - it is not paused. The downloads behind it move up and take the slot; it starts again
# by itself when the line reaches it. The wanted-first pass leaves it there (torrent-parked.json "back").
PARK_AFTER_S = 30 * 60
_park_lock = threading.Lock()


def _parked() -> dict[str, Any]:
    d = jsonfile.load(CONFIG_PATH.parent / "torrent-parked.json", {})
    return d if isinstance(d, dict) else {}


def _save_parked(d: dict[str, Any]) -> None:
    try:
        jsonfile.save(CONFIG_PATH.parent / "torrent-parked.json", d, indent=1)
    except OSError:
        pass


def _park_pass() -> dict[str, int]:
    with _park_lock:
        return _park()


def _park() -> dict[str, int]:
    st = _parked()
    seen, back = st.setdefault("seen", {}), st.setdefault("back", {})
    st.pop("parked", None)
    q = client()
    rows = q.json("/torrents/info") or []
    now = time.time()
    by_hash = {t["hash"]: t for t in rows}
    to_back = []
    for t in rows:
        h, state = t["hash"], str(t.get("state") or "")
        if float(t.get("progress") or 0) >= 1:
            back.pop(h, None)
            continue
        stuck = state in ("stalledDL", "metaDL", "forcedMetaDL") or (
            state in ("downloading", "forcedDL") and int(t.get("dlspeed") or 0) < 1024)
        if not stuck:
            seen.pop(h, None)
            continue
        got = int(t.get("downloaded") or 0)
        s0 = seen.get(h)
        if not s0 or s0["got"] != got:
            seen[h] = {"got": got, "since": now}
        elif now - s0["since"] >= PARK_AFTER_S:
            to_back.append(h)
    if to_back:
        hs = "|".join(to_back)
        q.call("/torrents/setForceStart", {"hashes": hs, "value": "false"})
        q.call("/torrents/bottomPrio", {"hashes": hs})
        for h in to_back:
            back[h] = {"at": now, "name": by_hash[h].get("name", ""), "times": int((back.get(h) or {}).get("times", 0)) + 1}
            seen.pop(h, None)
    st["seen"] = {h: v for h, v in seen.items() if h in by_hash}
    st["back"] = {h: v for h, v in back.items() if h in by_hash}
    _save_parked(st)
    return {"to_back": len(to_back), "in_line": len(st["back"])}


def _sent_back() -> set[str]:
    return set(_parked().get("back") or {})


@app.get("/v1/torrents/parked", dependencies=[Depends(manager_auth)])
async def torrents_parked() -> Any:  # noqa: ANN401
    return _parked().get("back") or {}


def _wanted_first_loop() -> None:
    time.sleep(120)
    while True:
        try:
            if integrations.get("qbittorrent"):
                _park_pass()
                _wanted_first_pass()
                if int(time.time()) % 3600 < 600:      # about once an hour
                    _swap_pass()
        except Exception:  # noqa: BLE001 - qBittorrent down / VPN reconnecting: try again next round
            pass
        time.sleep(600)


background.start(_wanted_first_loop, "torrents-wanted-first")


def _forget_parked(hashes: str) -> None:
    """The owner moved it up himself: drop it from "back of the line" so the next pass doesn't send it back."""
    with _park_lock:
        d = _parked()
        back, seen = d.get("back") or {}, d.get("seen") or {}
        found = [h for h in hashes.split("|") if h in back or h in seen]
        for h in found:
            back.pop(h, None)
            seen.pop(h, None)
        if found:
            _save_parked(d)


# 2026-12-18 (Q2): while game mode holds things, both qBittorrents use their alternative (slow) speed limits - only if
# this turned them on, so an alternative mode the owner chose himself is left as it was.
_ALT_BY_US: set[str] = set()


def _gamemode_hook(on: bool) -> None:
    for name, q in (("vpn", _safe(client)), ("direct", direct_client())):
        if q is None:
            continue
        try:
            alt = q.call("/transfer/speedLimitsMode").strip() == b"1"
            if on:
                prefs = q.json("/app/preferences") or {}
                if not prefs.get("alt_dl_limit") and not prefs.get("alt_up_limit"):   # 0 = unlimited: give them a meaning
                    q.call("/app/setPreferences", {"json": json.dumps({"alt_dl_limit": 1024 * 1024, "alt_up_limit": 200 * 1024})})
            if on and not alt:
                q.call("/transfer/toggleSpeedLimitsMode")
                _ALT_BY_US.add(name)
            elif not on and alt and name in _ALT_BY_US:
                q.call("/transfer/toggleSpeedLimitsMode")
                _ALT_BY_US.discard(name)
        except Exception:  # noqa: BLE001
            continue


def _safe(fn: Any) -> Any:  # noqa: ANN401
    try:
        return fn()
    except Exception:  # noqa: BLE001
        return None


game_mode.HOOKS.append(_gamemode_hook)
