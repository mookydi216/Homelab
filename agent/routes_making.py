"""Printer, game clips, seek pictures, word list and button layouts (2026-12-19, owner's picks). The work is in printer.py,
game_clips.py, seek_previews.py, word_list.py and pad_layouts.py; the phone draws the pages below (panels.py)."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response

import game_clips
import pad_layouts
import panels
import printer
import seek_previews
import word_list
from panels import _a
from routes_retro import retro_library
from server_app import ALERT_SOURCES, app, auth, manager_auth

M = [Depends(manager_auth)]


async def _do(fn: Any, *a: Any) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(fn, *a)
    except KeyError:
        raise HTTPException(404, "not found") from None
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e)[:400]) from None


def _s(b: dict[str, Any], k: str) -> str:
    return str(b.get(k) if b.get(k) is not None else "")


# ---- printer
@app.get("/v1/printer", dependencies=M)
async def printer_page() -> Any:  # noqa: ANN401
    return await _do(printer.page)


@app.get("/v1/printer/camera", dependencies=M)
async def printer_camera() -> Any:  # noqa: ANN401
    b = await _do(printer.picture)
    return Response(b, media_type="image/png" if b[:4] == b"\x89PNG" else "image/jpeg")


@app.post("/v1/printer/setup", dependencies=M)
async def printer_setup(b: dict[str, Any]) -> Any:  # noqa: ANN401
    return await _do(printer.connect, _s(b, "kind"), _s(b, "url"), _s(b, "key"), _s(b, "camera"))


@app.post("/v1/printer/do/{what}", dependencies=M)
async def printer_do(what: str) -> Any:  # noqa: ANN401
    return await _do(printer.command, what)


@app.post("/v1/printer/watch", dependencies=M)
async def printer_watch(b: dict[str, Any]) -> Any:  # noqa: ANN401
    def go() -> dict[str, str]:
        printer.change(watch=bool(b.get("watch")), stop=bool(b.get("stop")))
        return {"message": "Saved."}
    return await _do(go)


@app.post("/v1/printer/spools", dependencies=M)
async def printer_spool(b: dict[str, Any]) -> Any:  # noqa: ANN401
    return await _do(printer.spool_add, _s(b, "name"), _s(b, "kind"), _s(b, "full"), _s(b, "left"))


@app.post("/v1/printer/spools/{sid}/{what}", dependencies=M)
async def printer_spool_do(sid: str, what: str, b: dict[str, Any]) -> Any:  # noqa: ANN401
    return await _do(printer.spool_do, sid, what, _s(b, "value"))


@app.get("/v1/models", dependencies=M)
async def models_list(q: str = "", new: int = 0) -> Any:  # noqa: ANN401
    def go() -> dict[str, Any]:
        all_ = printer.models(bool(new))
        return {"rows": printer.model_rows(q), "line": f"{len(all_)} models in {len(printer.folders())} folders"}
    return await _do(go)


@app.get("/v1/models/{mid}/picture", dependencies=M)
async def models_picture(mid: str) -> Any:  # noqa: ANN401
    pic, _ = await _do(printer.preview, mid)
    return Response(pic, media_type="image/jpeg" if pic[:2] == b"\xff\xd8" else "image/png", headers={"cache-control": "private, max-age=86400"})


@app.post("/v1/models/{mid}/send", dependencies=M)
async def models_send(mid: str) -> Any:  # noqa: ANN401
    return await _do(printer.send, mid)


# ---- clips
@app.get("/v1/clips", dependencies=M)
async def clips_list() -> Any:  # noqa: ANN401
    def go() -> dict[str, Any]:
        d = game_clips.folder()
        return {"rows": game_clips.rows(), "line": "Looking in the Windows Videos folder." if d else "No Videos folder on this computer."}
    return await _do(go)


# ---- seek pictures
@app.get("/v1/jellyfin/previews/{iid}", dependencies=[Depends(auth)])
async def previews(request: Request, iid: str) -> Any:  # noqa: ANN401
    import routes_jellyfin as rj
    rj._perm(request, "stream")

    def find() -> tuple[Any, float]:
        jf = rj.client()
        i = jf.http.call(f"/Items/{iid}?userId={jf._user_id()}&fields=Path")
        p = rj._intro_host_path(str(i.get("Path") or ""))
        return (p if p and p.is_file() else None), float(i.get("RunTimeTicks") or 0) / 1e7
    return await _do(seek_previews.get, iid, find)


@app.get("/v1/jellyfin/previews/{iid}/sheet", dependencies=[Depends(auth)])
async def previews_sheet(request: Request, iid: str) -> Any:  # noqa: ANN401
    import routes_jellyfin as rj
    rj._perm(request, "stream")
    return Response(await _do(seek_previews.sheet, iid), media_type="image/jpeg", headers={"cache-control": "private, max-age=86400"})


# ---- word list
@app.get("/v1/words", dependencies=M)
async def words() -> Any:  # noqa: ANN401
    return {"rows": await _do(word_list.rows)}


@app.post("/v1/words", dependencies=M)
async def words_put(b: dict[str, Any]) -> Any:  # noqa: ANN401
    return await _do(word_list.put, _s(b, "word"), _s(b, "to"), _s(b, "lang"))


@app.delete("/v1/words/{word}", dependencies=M)
async def words_drop(word: str) -> Any:  # noqa: ANN401
    return await _do(word_list.drop, word)


# ---- button layouts
@app.get("/v1/retro/layouts", dependencies=M)
async def layouts() -> Any:  # noqa: ANN401
    return {"rows": await _do(pad_layouts.rows)}


@app.post("/v1/retro/layouts", dependencies=M)
async def layouts_save(b: dict[str, Any]) -> Any:  # noqa: ANN401
    return await _do(pad_layouts.save, retro_library.pushed, _s(b, "system"), _s(b, "game"), _s(b, "buttons"))


@app.post("/v1/retro/layouts/remove", dependencies=M)
async def layouts_remove(key: str) -> Any:  # noqa: ANN401
    return await _do(pad_layouts.remove, retro_library.pushed, key)


SP = "/v1/printer/spools/{id}"
PANELS = [
    {"id": "printer", "title": "3D printer", "sub": "Anycubic Vyper: progress, camera watch, filament", "mgr": True, "place": "server", "blocks": [
        {"t": "kv", "src": "/v1/printer", "rows": [["Now", "{state}"], ["File", "{file}"], ["Done", "{pct}"], ["Time left", "{left}"], ["Heat", "{temps}"], ["Filament", "{spool}"], ["Camera watch", "{watch}"]]},
        {"t": "image", "src": "/v1/printer/camera"},
        {"t": "button", "label": "Pause", "action": _a("Pause", "/v1/printer/do/pause")}, {"t": "button", "label": "Go on", "action": _a("Go on", "/v1/printer/do/resume")},
        {"t": "button", "label": "Stop the print", "action": _a("Stop", "/v1/printer/do/cancel", confirm="Stop this print? It cannot be continued.")},
        {"t": "form", "title": "Camera watch", "fields": [{"k": "watch", "label": "Look at the print every minute", "kind": "bool", "value": "true"}, {"k": "stop", "label": "Stop a failed print (otherwise it is paused)", "kind": "bool"}], "submit": _a("Save", "/v1/printer/watch")},
        {"t": "list", "src": "/v1/printer", "path": "spools", "title": "{name} · {kind}", "sub": "{line}", "empty": "No filament listed yet.",
         "row_actions": [_a("Put on the printer", SP + "/use"), _a("Set what is left", SP + "/left", ask={"k": "value", "label": "Grams left", "value": "{left}"}), _a("Remove", SP + "/remove", confirm="Remove this spool from the list?")]},
        {"t": "form", "title": "Add filament", "fields": [{"k": "name", "label": "Name, for example Black PLA"}, {"k": "kind", "label": "Kind (PLA, PETG, TPU...)", "value": "PLA"}, {"k": "full", "label": "Grams on a full spool", "value": "1000"}, {"k": "left", "label": "Grams left (empty = full)"}], "submit": _a("Add", "/v1/printer/spools")},
        {"t": "list", "src": "/v1/printer", "path": "log", "title": "{file}", "sub": "{line}", "empty": ""},
        {"t": "form", "title": "Connect the printer", "fields": [{"k": "url", "label": "Address of OctoPrint or Klipper"}, {"k": "key", "label": "Key (OctoPrint: Settings, API)", "kind": "password"}, {"k": "camera", "label": "Camera picture address (empty = the usual one)"}], "submit": _a("Connect", "/v1/printer/setup")},
        {"t": "text", "text": "The Vyper has no network of its own. A small computer on its USB cable (a Raspberry Pi, or the Orange Pi) with OctoPrint or Klipper makes it reachable."}]},
    {"id": "models3d", "title": "3D models", "sub": "Your STL, 3MF and G-code files with pictures", "mgr": True, "place": "library", "blocks": [
        {"t": "kv", "src": "/v1/models", "rows": [["Library", "{line}"]]},
        {"t": "form", "title": "Search", "fields": [{"k": "q", "label": "Name or folder"}], "submit": {"label": "Search", "path": "/v1/models", "method": "GET", "show": {"path": "rows", "title": "{name}", "sub": "{line}", "image": "/v1/models/{id}/picture"}}},
        {"t": "gallery", "src": "/v1/models", "path": "rows", "image": "/v1/models/{id}/picture", "title": "{name}", "caption": "{line}", "actions": [_a("Send to the printer", "/v1/models/{id}/send")]},
        {"t": "text", "text": "Put files in the folder 3D models on the server, or keep them in Projects. Sizes and weights are worked out from the model; a sliced file shows the slicer's own numbers."}]},
    {"id": "clips", "title": "Game clips", "sub": "Recordings from the computer: play, cut, keep on the phone", "mgr": True, "place": "library", "blocks": [
        {"t": "kv", "src": "/v1/clips", "rows": [["Where", "{line}"]]},
        {"t": "list", "src": "/v1/clips", "path": "rows", "title": "{game}", "sub": "{line}", "empty": "No clips yet. Windows makes one with Windows + Alt + G while you play.", "play": "video", "row_actions": [{"label": "Cut and save", "native": "trim"}]}]},
    {"id": "words", "title": "Names in subtitles", "sub": "Words that are always translated the same way", "mgr": True, "place": "library", "blocks": [
        {"t": "list", "src": "/v1/words", "path": "rows", "title": "{word}", "sub": "{line}", "empty": "No words yet.", "row_actions": [_a("Remove", "/v1/words/{word}", method="DELETE")]},
        {"t": "form", "title": "Add a word", "fields": [{"k": "word", "label": "Name or word in the original"}, {"k": "to", "label": "Always write it as (empty = leave it as it is)"}, {"k": "lang", "label": "Only in this language, like pt (empty = all)"}], "submit": _a("Add", "/v1/words")},
        {"t": "text", "text": "Used for subtitles the server translates from now on. Subtitles that already exist are not changed."}]},
    {"id": "layouts", "title": "Button layouts", "sub": "Swap buttons for one game on the handhelds", "mgr": True, "place": "library", "blocks": [
        {"t": "list", "src": "/v1/retro/layouts", "path": "rows", "title": "{game}", "sub": "{line}", "empty": "Every game uses the normal buttons.", "row_actions": [_a("Normal buttons again", "/v1/retro/layouts/remove?key={key}")]},
        {"t": "form", "title": "New layout", "fields": [{"k": "system", "label": "System, for example gba or psx"}, {"k": "game", "label": "The game's file name"}, {"k": "buttons", "label": "Changes, for example A=B, B=A, X=R2"}], "submit": _a("Save", "/v1/retro/layouts")},
        {"t": "text", "text": "The handhelds get layouts on their next sync. Steam games keep their layouts in Steam (controller settings of the game)."}]},
]
panels.EXTRA_SOURCES.append(lambda: PANELS)
for _f in (printer.alerts, game_clips.alerts):
    ALERT_SOURCES.append(_f)
