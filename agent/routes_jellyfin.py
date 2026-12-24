"""Jellyfin for the phone's own player (jellyfin.py does the talking). Owner devices and accounts with the "stream" switch.

  GET  /v1/jellyfin/libraries                        {libraries: [{id, name, type, image}]}
  GET  /v1/jellyfin/items?parent=&type=Movie,Series,Episode&q=&start=&limit=&sort=SortName|DateCreated|PremiereDate&desc=0|1
                                                     {items: [ITEM], total, start}
  GET  /v1/jellyfin/resume?limit=                    {items: [ITEM]}   (continue watching)
  GET  /v1/jellyfin/item/{id}                        ITEM + {genres, rating, community_rating, audio: [{index, lang, title}],
                                                     subtitles: [{index, lang, title, external}]}
  GET  /v1/jellyfin/image/{id}?type=Primary|Backdrop&w=   the picture (small: fine through the tunnel)
  POST /v1/jellyfin/play/{id} {start_s?, max_bitrate?, audio?, subtitle?, video_codecs?, audio_codecs?, transcode?}
        (video_codecs / audio_codecs: what the phone can decode, Jellyfin names - direct play whenever they fit;
        transcode: true = the phone could not decode the direct stream, transcode this time)
        -> {method: direct|transcode, url: "/ui/m/<ticket>", container, media_source_id, play_session, start_s, duration_s,
            subtitles: [{index, lang, title, url: "/ui/m/<ticket>" (WebVTT)}]}
        url is a plain-HTTP media ticket on this agent (Range works for direct play), like the library's own film tickets:
        videos stream only over the home Wi-Fi / Tailscale, never the free tunnel. A transcoded stream seeks by asking
        again with start_s.
  POST /v1/jellyfin/progress {id, event: start|progress|stop, position_s, paused?, media_source_id?, play_session?}  -> {ok}
  POST /v1/jellyfin/item/{id}/played {played: bool}  -> {ok}
  GET  /v1/jellyfin/intros/status                    intro finder progress (manager)
  POST /v1/jellyfin/intros/scan {item_id}            redo that episode's season now (manager)
  Episodes carry intro {start, end} from Jellyfin's Intro chapter or the intro finder; intro_none: true when the
  finder checked the season and this episode has no opening (the phone then shows no Skip button).
ITEM = {id, name, type, year, overview, runtime_s, series, season, episode, is_folder, child_count, resume_s, played,
        played_pct, favorite, image: "/v1/jellyfin/image/<id>" | null, backdrop}
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response

import background
import intro_finder
import jellyfin as jf_mod
from integrations import short_error
from routes_home import _perm
from server_app import CFG, CONFIG_PATH, app, auth, manager_auth, media_tickets
from smart import integrations

ID = re.compile(r"^[0-9a-fA-F-]{8,40}$")
_IMG_DIR = Path("/fast/homelab-hot/jellyfin-images") if Path("/fast/homelab-hot").is_dir() else \
    Path.home() / ".cache" / "homelab-jellyfin-images"
_clients: dict[tuple[str, float], jf_mod.Jellyfin] = {}
# API-07: browsing/resume keys cache the RAW upstream result (before account media filtering). A slow Jellyfin
# then serves a recent row set instead of blocking every screen; cold misses fail fast with 504.
_raw: dict[str, tuple[float, Any]] = {}
_BROWSE_TTL = 45.0
_BROWSE_TIMEOUT = 9.0


def client(timeout: float | None = None) -> jf_mod.Jellyfin:
    c = integrations.get("jellyfin")
    if not c:
        raise HTTPException(409, "Jellyfin is not connected yet (Server > Integrations)")
    sig, wait = repr(sorted(c.items())), timeout or 60
    obj = _clients.get((sig, wait))
    if obj is None:
        for old in [k for k in _clients if k[0] != sig]:      # the settings changed; the other time limit keeps its client
            _clients.pop(old, None)
        obj = _clients[(sig, wait)] = jf_mod.Jellyfin(c["url"], c.get("api_key", ""), timeout=wait)
    return obj


def _id(v: str) -> str:
    if not ID.match(v or ""):
        raise HTTPException(400, "not a Jellyfin id")
    return v


async def _call(fn: Any, *a: Any, timeout: float | None = None, **kw: Any) -> Any:  # noqa: ANN401
    work = asyncio.to_thread(fn, *a, **kw)
    try:
        return await (asyncio.wait_for(work, timeout) if timeout is not None else work)
    except asyncio.TimeoutError:
        raise HTTPException(504, "Jellyfin took too long to answer") from None
    except HTTPException:
        raise
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e)) from None
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "Jellyfin: " + short_error(e)) from None


def _items_key(parent: str, types: str, q: str, start: int, limit: int, sort: str, desc: bool) -> str:
    return f"items|{parent}|{types}|{q}|{start}|{limit}|{sort}|{int(bool(desc))}"


async def _cached_call(key: str, fn: Any, *a: Any, ttl: float | None = None,
                       timeout: float | None = None) -> Any:  # noqa: ANN401
    ttl = _BROWSE_TTL if ttl is None else ttl
    timeout = _BROWSE_TIMEOUT if timeout is None else timeout
    hit = _raw.get(key)
    if hit and time.monotonic() - hit[0] < ttl:
        return hit[1]
    try:
        value = await _call(fn, *a, timeout=timeout)
    except HTTPException as e:
        if e.status_code == 504 and hit:  # stale rows beat a blank screen when Jellyfin is busy
            return hit[1]
        raise
    _raw[key] = (time.monotonic(), value)
    if len(_raw) > 128:
        for old in sorted(_raw, key=lambda k: _raw[k][0])[:len(_raw) - 128]:
            _raw.pop(old, None)
    return value


@app.get("/v1/jellyfin/libraries", dependencies=[Depends(auth)])
async def jf_libraries(request: Request) -> Any:  # noqa: ANN401
    _perm(request, "stream")
    return {"libraries": await _cached_call("libraries", client(_BROWSE_TIMEOUT).views, ttl=300)}


@app.get("/v1/jellyfin/items", dependencies=[Depends(auth)])
async def jf_items(request: Request, parent: str = "", type: str = "", q: str = "", start: int = 0, limit: int = 50,  # noqa: A002
                   sort: str = "SortName", desc: int = 0) -> Any:  # noqa: ANN401
    _perm(request, "stream")
    if parent:
        _id(parent)
    if type and not re.match(r"^[A-Za-z,]+$", type):
        raise HTTPException(400, "type: e.g. Movie,Series,Episode")
    if sort not in ("SortName", "DateCreated", "PremiereDate", "ProductionYear", "CommunityRating", "DatePlayed", "Random"):
        raise HTTPException(400, "unknown sort")
    out = await _cached_call(_items_key(parent, type, q, start, limit, sort, bool(desc)),
                             client(_BROWSE_TIMEOUT).items, parent, type, q, start, limit, sort, bool(desc))
    return _media_filter(request, out)


def _media_filter(request: Request, out: Any) -> Any:  # noqa: ANN401
    """An account sees only the kinds its media rules allow (films and/or series); devices see everything."""
    if not request.headers.get("x-profile-session") or not isinstance(out, dict):
        return out
    from routes_cloud import profile_session
    from server_app import profiles
    who = profile_session(request)
    hide = set()
    if not profiles.can_media(who, "movies"):
        hide |= {"Movie"}
    if not profiles.can_media(who, "series"):
        hide |= {"Series", "Season", "Episode"}
    if hide:
        out = {**out, "items": [i for i in out.get("items", []) if i.get("type") not in hide]}
    return out


@app.get("/v1/jellyfin/resume", dependencies=[Depends(auth)])
async def jf_resume(request: Request, limit: int = 20) -> Any:  # noqa: ANN401
    _perm(request, "stream")
    rows = await _cached_call(f"resume|{limit}", client(_BROWSE_TIMEOUT).resume, limit, ttl=20)
    return _media_filter(request, {"items": rows})


@app.get("/v1/jellyfin/item/{iid}", dependencies=[Depends(auth)])
async def jf_item(request: Request, iid: str) -> Any:  # noqa: ANN401
    _perm(request, "stream")
    out = await _call(client(_BROWSE_TIMEOUT).item, _id(iid), timeout=_BROWSE_TIMEOUT)
    return _with_intro(out)


def _with_intro(out: Any) -> Any:  # noqa: ANN401
    """Jellyfin's own Intro chapter wins; otherwise the intro finder's result (intro_finder.py, owner 2026-11-30).
    An episode the finder has not seen yet queues its season, so the next play has the real opening.
    2026-12-02: the finder's `credits` {start, end} (ending song: "Next episode in 10 s") and `recap` (skip "previously on")
    are attached whenever known, also when Jellyfin supplies the intro itself."""
    if not isinstance(out, dict) or str(out.get("type") or "") != "Episode":
        return out
    found = INTROS.lookup(str(out.get("id") or ""))
    if found is None:
        if not out.get("intro"):
            INTROS.request(str(out.get("id") or ""))
        return out
    for k in ("credits", "recap"):
        if k in found:
            out[k] = found[k]
    if out.get("intro"):
        return out
    if found.get("none"):
        out["intro_none"] = True
    elif "start" in found:
        out["intro"] = {"start": found["start"], "end": found["end"]}
    return out


def _intro_host_path(jf_path: str) -> Path | None:
    import routes_longstore
    return routes_longstore.host_path(jf_path)


INTROS = intro_finder.IntroFinder(
    CONFIG_PATH.parent / "intros.json", Path.home() / ".cache" / "homelab-intro-fp", lambda: client(),
    _intro_host_path, log=lambda m: print(m, flush=True),
    enabled=bool((CFG.get("jellyfin") or {}).get("intro_finder", True)))
background.start(INTROS.run_forever, name="intro-finder")


@app.get("/v1/jellyfin/intros/status", dependencies=[Depends(manager_auth)])
async def jf_intros_status() -> Any:  # noqa: ANN401
    return INTROS.status()


@app.post("/v1/jellyfin/intros/scan", dependencies=[Depends(manager_auth)])
async def jf_intros_scan(body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{item_id}: find the intro of that episode's season now (forgets what was found before for that episode)."""
    iid = _id(str((body or {}).get("item_id") or ""))
    with INTROS._lock:
        INTROS.state["items"].pop(iid, None)
    INTROS.request(iid)
    return {"ok": True, "queued": iid}


@app.get("/v1/jellyfin/next/{iid}", dependencies=[Depends(auth)])
async def jf_next(request: Request, iid: str) -> Any:  # noqa: ANN401
    """{next: item row | null}: the following episode, so every player can offer Next (2026-11-29)."""
    _perm(request, "stream")
    return {"next": await _call(client(_BROWSE_TIMEOUT).next_episode, _id(iid), timeout=_BROWSE_TIMEOUT)}


@app.get("/v1/jellyfin/image/{iid}", dependencies=[Depends(auth)])
async def jf_image(request: Request, iid: str, type: str = "Primary", w: int = 400) -> Any:  # noqa: ANN401, A002
    _perm(request, "stream")
    # Review MEDIA-06: posters are kept on the SSD for a day (keyed by id/type/width) with an ETag, so a grid
    # of 50 posters is answered locally instead of 50 Jellyfin round trips; If-None-Match gets a 304.
    kind = type if type in ("Primary", "Backdrop", "Thumb", "Logo") else "Primary"
    width = max(64, min(int(w), 1920))
    name = hashlib.sha1(f"{_id(iid)}|{kind}|{width}".encode()).hexdigest()
    f = _IMG_DIR / name
    data = b""
    try:
        if f.is_file() and time.time() - f.stat().st_mtime < 86400:
            data = await asyncio.to_thread(f.read_bytes)
    except OSError:
        data = b""
    ctype = "image/jpeg"
    if not data:
        data, ctype = await _call(client().image, _id(iid), kind, width)
        ctype = ctype if ctype.startswith("image/") else "image/jpeg"
        if data:
            def keep() -> None:
                try:
                    _IMG_DIR.mkdir(parents=True, exist_ok=True)
                    tmp = f.with_suffix(".tmp")
                    tmp.write_bytes(data)
                    tmp.replace(f)
                    if int(time.time()) % 97 == 0:   # now and then: drop posters nobody asked for in 3 days
                        for old in _IMG_DIR.iterdir():
                            if time.time() - old.stat().st_mtime > 3 * 86400:
                                old.unlink(missing_ok=True)
                except OSError:
                    pass
            await asyncio.to_thread(keep)
    etag = '"' + hashlib.sha1(data).hexdigest()[:20] + '"'
    headers = {"cache-control": "private, max-age=86400", "etag": etag}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(data, media_type=ctype, headers=headers)


@app.get("/v1/jellyfin/download/{iid}", dependencies=[Depends(auth)])
async def jf_download(request: Request, iid: str, offset: int = 0, length: int = 4 * 1024 * 1024) -> Any:  # noqa: ANN401
    """A piece of a Jellyfin film/episode through the encrypted channel, so the app can keep it on the phone.
    Always the original file, never a transcode."""
    _perm(request, "stream")
    # 2026-12-08: always the original file (static stream). Asking for a playback stream made Jellyfin pick "transcode"
    # for some anime (codec/subtitle rules meant for live play), and every such episode failed to download.
    pb = await _cached_call(f"original|{iid}", client().original, _id(iid), ttl=60, timeout=60)      # asked for every piece
    n = max(0, min(int(length), 8 * 1024 * 1024))
    data, total = await _call(client().download_chunk, str(pb["path"]), max(0, int(offset)), n)
    return Response(data[:n], media_type="application/octet-stream",
                    headers={"x-file-ext": re.sub(r"[^a-z0-9]", "", str(pb.get("container") or "mkv").lower()) or "mkv",
                             "x-total-size": str(total or int(pb.get("size") or 0))})


@app.post("/v1/jellyfin/play/{iid}", dependencies=[Depends(auth)])
async def jf_play(request: Request, iid: str, body: dict[str, Any] | None = None) -> Any:  # noqa: ANN401
    _perm(request, "stream")
    b = body or {}
    j = client()
    codecs = {k: [str(c) for c in b[k]] for k in ("video_codecs", "audio_codecs") if isinstance(b.get(k), list)}
    pb = await _call(j.playback, _id(iid), int(b.get("start_s") or 0), int(b.get("max_bitrate") or 0),
                     b.get("audio") if b.get("audio") is not None else None, b.get("subtitle") if b.get("subtitle") is not None else None,
                     transcode=bool(b.get("transcode")), **codecs)
    container = re.sub(r"[^a-z0-9]", "", str(pb["container"]).lower()) or "mkv"
    ctype = {"mp4": "video/mp4", "m4v": "video/mp4", "webm": "video/webm", "mov": "video/quicktime"}.get(container, "video/x-matroska")
    head = jf_mod.auth_headers(integrations.get("jellyfin").get("api_key", ""))
    base = j.http.base
    out = {k: v for k, v in pb.items() if k not in ("path", "subtitles")}
    out["url"] = "/ui/m/" + media_tickets.issue(Path(f"jellyfin-{iid}.{container}"), ctype, f"{iid}.{container}", url=base + pb["path"], headers=head)
    out["subtitles"] = [{**{k: v for k, v in s.items() if k != "path"},
                         "url": "/ui/m/" + media_tickets.issue(Path(f"jellyfin-{iid}-{s['index']}.vtt"), "text/vtt; charset=utf-8",
                                                               f"{iid}.vtt", url=base + s["path"], headers=head)} for s in pb["subtitles"]]
    return out


@app.post("/v1/jellyfin/progress", dependencies=[Depends(auth)])
async def jf_progress(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    _perm(request, "stream")
    event = str(body.get("event", "progress"))
    if event not in ("start", "progress", "stop"):
        raise HTTPException(400, "event: start, progress or stop")
    await _call(client().report, event, _id(str(body.get("id", ""))), float(body.get("position_s") or 0), bool(body.get("paused")),
                str(body.get("media_source_id") or ""), str(body.get("play_session") or ""))
    return {"ok": True}


@app.post("/v1/jellyfin/item/{iid}/played", dependencies=[Depends(auth)])
async def jf_played(request: Request, iid: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    _perm(request, "stream")
    await _call(client().set_played, _id(iid), bool(body.get("played", True)))
    for key in [k for k in _raw if k.startswith(("items|", "resume|"))]:      # else the list shows the old tick for 45 s
        _raw.pop(key, None)
    return {"ok": True}
