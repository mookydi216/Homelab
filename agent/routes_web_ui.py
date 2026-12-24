"""Routes only the browser UI uses: its file shares, notes and the Claude-watch bridge.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import shutil
import tempfile
import time
import urllib.parse
import zipfile
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request
from starlette.background import BackgroundTask  # moved out of fastapi's top-level namespace in newer releases
from fastapi.responses import FileResponse, Response

import jsonfile
import library as library_mod
from host_monitor import clip
from ask_claude import bridge_claude
from routes_cloud import _needs, profile_session
from server_app import CFG, NOTES_DIR, app, auth, manager_auth, profiles, web_files, web_ui

# The owner can sign in to the web UI as a named account. That account is the owner, not a separate
# notes box: its notes, the phone's notes and the watch's notes are one and the same folder.
OWNER_ACCOUNT = str(CFG.get("owner_account") or "").strip()


def owner_accounts() -> set[str]:
    """The owner's own sign-ins: the configured account plus any profile with the manager flag."""
    out = {p["name"] for p in profiles.list() if "manage" in (p.get("perms") or [])}
    if OWNER_ACCOUNT:
        out.add(OWNER_ACCOUNT)
    return out


def is_owner_account(name: str | None) -> bool:
    if not name:
        return False
    wanted = str(name).strip().lower()
    return any(a and str(a).lower() == wanted for a in owner_accounts())


def notes_dir_for_name(name: str | None) -> Path:
    """The notes folder for a name from a device/memo, not an HTTP request."""
    if not name or is_owner_account(name):
        return NOTES_DIR
    d = NOTES_DIR / "accounts" / (re.sub(r"[^A-Za-z0-9._-]", "_", str(name))[:64] or "_")
    d.mkdir(parents=True, exist_ok=True)
    return d


def merge_note_folder(source: Path, target: Path, stamp: str | None = None) -> dict[str, Any]:
    """One-time safe merge of an account's notes into the owner's box. Copies every file (including _img
    attachments); when both copies exist the newer mtime wins and the older one is saved beside it as
    `<id>.conflict-<stamp>.md`. The source folder is renamed, never deleted. Returns counts + archive path."""
    src, dst = Path(source), Path(target)
    stamp = stamp or time.strftime("%Y%m%d")
    out: dict[str, Any] = {"copied": 0, "conflicts": 0, "archive": ""}
    if not src.is_dir():
        return out
    dst.mkdir(parents=True, exist_ok=True)

    def conflict_path(p: Path) -> Path:
        candidate = p.with_name(f"{p.stem}.conflict-{stamp}{p.suffix}")
        n = 2
        while candidate.exists():
            candidate = p.with_name(f"{p.stem}.conflict-{stamp}-{n}{p.suffix}")
            n += 1
        return candidate

    for p in sorted(src.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(src)
        dest = dst / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            shutil.copy2(p, dest)
            out["copied"] += 1
            continue
        newer, older = (p, dest) if p.stat().st_mtime_ns > dest.stat().st_mtime_ns else (dest, p)
        shutil.copy2(older, conflict_path(dest))
        if newer is p:  # otherwise the newer copy is already at its destination
            shutil.copy2(newer, dest)
        out["conflicts"] += 1

    archive = src.with_name(src.name + f".merged-{stamp}")
    if archive.exists():
        n = 2
        while archive.with_name(f"{src.name}.merged-{stamp}-{n}").exists():
            n += 1
        archive = archive.with_name(f"{src.name}.merged-{stamp}-{n}")
    src.rename(archive)
    out["archive"] = str(archive)
    return out


def _delete_tmp(p: Path) -> None:
    """Remove a zipped folder's temp file once the response has gone out."""
    try:
        p.unlink()
    except OSError:
        pass


def notes_dir(request: Request) -> Path:
    """Where this caller's notes live: one shared box for the owner (including the named owner account),
    or - for another account with the `notes` switch - its own folder (notes/accounts/<name>)."""
    if not request.headers.get("x-profile-session"):
        return NOTES_DIR
    name = profile_session(request)
    if is_owner_account(name):
        return NOTES_DIR
    _needs(name, "notes")
    return notes_dir_for_name(name)


def note_path(nid: str, base: Path | None = None) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "", nid or "")[:80].lstrip(".")
    if not safe:
        raise HTTPException(400, "bad note id")
    return (base or NOTES_DIR) / f"{safe}.md"


@app.get("/v1/webfiles", dependencies=[Depends(auth)])
async def files_list(share: str = "", path: str = "") -> Any:
    if not share:
        return {"roots": web_files.roots()}
    return await asyncio.to_thread(web_files.listing, share, path)


@app.get("/v1/webfiles/download", dependencies=[Depends(auth)])
async def files_download(share: str, path: str) -> Any:
    data = await asyncio.to_thread(web_files.read, share, path)
    name = (path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]) or "download"
    return Response(content=data, media_type="application/octet-stream",
                    # a header holds plain letters only: any other name goes in percent-encoded
                    headers={"Content-Disposition": "attachment; filename*=UTF-8''" + urllib.parse.quote(name)})


ZIP_MAX = 512 * 1024 * 1024  # total bytes a folder zip may hold (it is built on disk, streamed out, then deleted)
THUMB_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
               ".webp": "image/webp", ".bmp": "image/bmp"}


def zip_folder(share: str, rel: str) -> tuple[str, Path]:
    """Zip a folder inside a share (confined like every other web-files call). Returns (name, path of the zip);
    the caller streams the file and deletes it (a folder can be hundreds of MB: never hold it in memory)."""
    _share, root = web_files._resolve(share, rel)
    if not root.is_dir():
        raise HTTPException(400, "not a folder")

    fd, tmp_path = tempfile.mkstemp(suffix=".zip", prefix="hl-zip-")
    os.close(fd)
    zpath = Path(tmp_path)
    try:
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=5, strict_timestamps=False) as zf:
            total = 0
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                base = Path(dirpath)
                dirnames[:] = [d for d in dirnames if not (base / d).is_symlink()]
                arc_dir = base.relative_to(root).as_posix()
                if arc_dir != "." and not filenames and not dirnames:
                    zf.writestr(arc_dir + "/", b"")  # keep empty folders
                for name in filenames:
                    f = base / name
                    try:
                        if f.is_symlink() or not f.is_file():
                            continue
                        total += f.stat().st_size
                        if total > ZIP_MAX:
                            raise HTTPException(413, "folder is too big to zip here (512 MB limit)")
                        zf.write(f, f.relative_to(root).as_posix())
                    except OSError:
                        continue  # locked / vanished file: skip it, keep the rest
    except BaseException:
        zpath.unlink(missing_ok=True)
        raise
    return (root.name or share or "folder"), zpath


@app.get("/v1/webfiles/zip", dependencies=[Depends(auth)])
async def files_zip(share: str, path: str = "") -> Any:
    name, zpath = await asyncio.to_thread(zip_folder, share, path)
    safe = re.sub(r'[^A-Za-z0-9 _.-]', "_", name) or "folder"
    return FileResponse(zpath, media_type="application/zip", filename=safe + ".zip",
                        background=BackgroundTask(_delete_tmp, zpath))


def make_thumb(share: str, rel: str, w: int) -> tuple[bytes, str]:
    """Small preview of an image. Downscaled with Pillow when it's installed, otherwise the
    original bytes for images up to 8 MB (the browser scales them)."""
    _share, target = web_files._resolve(share, rel)
    mt = THUMB_TYPES.get(target.suffix.lower())
    if not mt or not target.is_file():
        raise HTTPException(415, "not an image")
    try:
        return library_mod.image_thumb(target, w), "image/jpeg"
    except Exception:  # noqa: BLE001 - no Pillow, or an odd file: the raw bytes will do
        pass
    if target.stat().st_size > 8 * 1024 * 1024:
        raise HTTPException(413, "image too large to preview")
    return target.read_bytes(), mt


@app.get("/v1/webfiles/thumb", dependencies=[Depends(auth)])
async def files_thumb(share: str, path: str, w: int = 160) -> Any:
    data, mt = await asyncio.to_thread(make_thumb, share, path, max(32, min(w, 640)))
    return Response(content=data, media_type=mt)


@app.post("/v1/webfiles/upload", dependencies=[Depends(auth)])
async def files_upload(request: Request, share: str, path: str) -> Any:
    data = await request.body()
    return await asyncio.to_thread(web_files.write, share, path, data)


@app.post("/v1/webfiles/mkdir", dependencies=[Depends(auth)])
async def files_mkdir(body: dict[str, Any]) -> Any:
    await asyncio.to_thread(web_files.mkdir, str(body.get("share", "")), str(body.get("path", "")))
    return {}


@app.delete("/v1/webfiles", dependencies=[Depends(auth)])
async def files_delete(share: str, path: str) -> Any:
    await asyncio.to_thread(web_files.delete, share, path)
    return {}


NOTE_IMG_REF = re.compile(r"!\[[^\]]*\]\(nimg:([0-9a-f]{16}\.(?:png|jpg|gif|webp))\)")
NOTE_IMG = re.compile(r"^[0-9a-f]{16}\.(png|jpg|gif|webp)$")
NOTE_IMG_MAX = 12 * 1024 * 1024


def _image_type(head: bytes) -> str:
    """png / jpg / gif / webp from the first bytes ("" = not a picture we keep)."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return ""


@app.post("/v1/notes/image", dependencies=[Depends(auth)])
async def note_image_add(request: Request) -> Any:  # noqa: ANN401
    """A picture for a note: the body is the image itself. Returns the name to put in the note as
    `![](nimg:<name>)`. Only real png/jpg/gif/webp files are kept (judged by their bytes)."""
    data = await request.body()
    kind = _image_type(data[:16])
    if not kind or len(data) > NOTE_IMG_MAX:
        raise HTTPException(400, "send a png, jpg, gif or webp picture under 12 MB")
    d = notes_dir(request) / "_img"
    d.mkdir(parents=True, exist_ok=True)
    name = f"{secrets.token_hex(8)}.{kind}"
    await asyncio.to_thread((d / name).write_bytes, data)
    return {"name": name}


@app.get("/v1/notes/image/{name}", dependencies=[Depends(auth)])
async def note_image_get(request: Request, name: str) -> Any:  # noqa: ANN401
    p = notes_dir(request) / "_img" / name
    if not NOTE_IMG.match(name) or not p.is_file():
        raise HTTPException(404)
    ctype = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}[name.rsplit(".", 1)[1]]
    return Response(p.read_bytes(), media_type=ctype, headers={"x-content-type-options": "nosniff",
                                                               "cache-control": "private, max-age=86400"})


NOTE_META = re.compile(r"\A<!--hl:(\{[^\n]*?\})-->\n?")


def note_split(text: str) -> tuple[dict[str, Any], str]:
    """A note file may start with one hidden line `<!--hl:{"pin":1,"color":3}-->` (pinned, card colour): the phone's
    notes app keeps those there. Returns (that data, the note text without it); the browser UI never sees the line."""
    m = NOTE_META.match(text)
    if not m:
        return {}, text
    try:
        meta = json.loads(m.group(1))
    except ValueError:
        meta = {}
    return (meta if isinstance(meta, dict) else {}), text[m.end():]


def _read_note(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="replace")   # one file from another editor must not break them all


def note_join(meta: dict[str, Any], body: str) -> str:
    keep = {k: v for k, v in (("pin", 1 if meta.get("pin") else 0), ("color", int(meta.get("color") or 0))) if v}
    return f"<!--hl:{json.dumps(keep, separators=(',', ':'))}-->\n{body}" if keep else body


@app.get("/v1/notes", dependencies=[Depends(auth)])
async def notes_list(request: Request, q: str = "") -> Any:  # noqa: ANN401
    """All notes, newest first. `q` = search: every word must appear in the note (any case)."""
    return {"notes": await asyncio.to_thread(_list_notes, notes_dir(request), q.lower().split())}


def _list_notes(folder: Path, words: list[str]) -> list[dict[str, Any]]:
    out = []
    for p in folder.glob("*.md"):
        try:
            mtime = p.stat().st_mtime
            meta, text = note_split(_read_note(p))
        except OSError:
            continue
        if words and not all(w in text.lower() for w in words):
            continue
        title = (text.split("\n", 1)[0].lstrip("# ").strip() or p.stem)[:80]
        first = NOTE_IMG_REF.search(text)
        out.append({"id": p.stem, "title": title, "mtime": mtime,
                    "preview": clip(" ".join(NOTE_IMG_REF.sub("", text).split()), 120),
                    "image": first.group(1) if first else "",
                    "pin": bool(meta.get("pin")), "color": int(meta.get("color") or 0)})
    out.sort(key=lambda n: (not n["pin"], -n["mtime"]))  # pinned first, newest first inside each group
    for n in out:
        n["mtime"] = int(n["mtime"])
    return out


@app.get("/v1/notes/{nid}", dependencies=[Depends(auth)])
async def note_get(request: Request, nid: str) -> Any:  # noqa: ANN401
    p = note_path(nid, notes_dir(request))
    if not p.exists():
        raise HTTPException(404)
    meta, body = note_split(_read_note(p))
    return {"id": p.stem, "body": body, "pin": bool(meta.get("pin")), "color": int(meta.get("color") or 0)}


@app.post("/v1/notes", dependencies=[Depends(auth)])
async def note_save(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    base = notes_dir(request)
    nid = str(body.get("id") or "").strip() or f"note-{int(time.time() * 1000)}"
    text = str(body.get("body", ""))
    if len(text) > 2_000_000:
        raise HTTPException(413, "that note is too long")
    p = note_path(nid, base)
    meta = note_split(_read_note(p))[0] if p.exists() else {}
    if "pin" in body:
        meta["pin"] = bool(body["pin"])
    if "color" in body:
        meta["color"] = max(0, min(7, int(body["color"] or 0)))
    text = note_split(text)[1]
    try:
        jsonfile.write_bytes(p, note_join(meta, text).encode())
    except UnicodeEncodeError:   # half an emoji: refuse, and keep the note as it was
        raise HTTPException(400, "that note has a broken character in it") from None
    from routes_status import hub
    await hub.bump(True)  # other phones/apps see the change on their next /v1/sync
    return {"id": p.stem}


@app.delete("/v1/notes/{nid}", dependencies=[Depends(auth)])
async def note_delete(request: Request, nid: str) -> Any:  # noqa: ANN401
    base = notes_dir(request)
    p = note_path(nid, base)
    if p.exists():
        for m in NOTE_IMG_REF.finditer(note_split(_read_note(p))[1]):  # its pictures go with it
            (base / "_img" / m.group(1)).unlink(missing_ok=True)
        p.unlink()
        from routes_status import hub
        await hub.bump(True)
    return {}


@app.api_route("/v1/bridge/{path:path}", methods=["GET", "POST", "DELETE"], dependencies=[Depends(auth)])
async def bridge_proxy(path: str, request: Request) -> Any:  # noqa: ANN401
    """Forward the browser's Claude calls to the Claude-watch bridge over its encrypted channel."""
    if bridge_claude is None:
        raise HTTPException(503, "Claude bridge isn't configured on this server")
    body = await request.body()
    full = f"/v1/{path}" + (f"?{request.url.query}" if request.url.query else "")
    status, ctype, data = await bridge_claude.call(request.method, full, body)
    # Pass the bridge's content type through so attachments / pictures render as images.
    return Response(content=data, status_code=status, media_type=ctype or "application/json")


@app.post("/v1/websession", dependencies=[Depends(auth)])
async def web_session(request: Request) -> Any:  # noqa: ANN401
    """A paired phone asks for a web-UI session, so its in-app browser opens the books, screens, camera and
    other web tools already signed in: as the account it is signed in to, or (a manager device) as the manager."""
    if request.headers.get("x-profile-session"):
        who = profile_session(request)
    else:
        manager_auth(request)
        who = ""
    token = web_ui.app_session(who)
    if not token:
        raise HTTPException(409, "the web UI is off for this sign-in (set a web password or turn on account sign-in)")
    return {"session": token, "account": who}
