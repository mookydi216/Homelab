"""Find anything (phone 2.69): one search over files, photos, books, notes and memos, Paperless documents, mesh messages
and Claude conversations. The engine (parallel sources, time limits, scoring, groups) is find_anything.py.

  GET /v1/find?q=&kinds=&limit=8&fast=0|1
      kinds = file,photo,book,note,doc,mesh,claude (empty = all); limit = results per group (max 30);
      fast=1 = the phone's first call: every source gets at most 0.9 s. A source not done in time is `slow` and keeps
      working; asking again with the same words within two minutes picks its answer up.
      -> {q, took_ms, pending, groups: [{kind, label, more, results: [RESULT]}], status: {source: {state, ms, n, error?}}}
      state = ok | slow | error | off (not set up, or this caller may not see it)
  RESULT = {kind, id, title, snippet, thumb, time, score, open}
      thumb = an agent route to load as an image ("" = none), time = epoch seconds (0 = unknown)
      open.screen, and what the phone does with it:
        file    {root, path, size, kind, dir}  Files: opens the file (image viewer, player, download + open)
        book    {iid}                          the book reader
        note    {nid}                          the note editor
        memos   {}                             voice memos list
        doc     {id, title, download}          Paperless: downloads the PDF and opens it (as in Files' "Inside documents")
        people  {person}                       People (Immich faces)
        gallery {}                             Photos (a picture that is not in a Files root)
        mesh    {conv, title, text, ts}        a sheet with the message; "Open the T1000 Companion" from there
        claude  {key, i, title, text}          a sheet with the message; "Open Claude" from there
  GET /v1/find/doc/{id}/thumb                  the Paperless thumbnail of a document (manager devices)

Who sees what: a manager phone/watch everything; another paired device books, notes, memos and the photo index; an
account (profile session) only its own notes/memos/photos and books if its switches allow; mesh as /v1/mesh/* does.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response

import find_anything as fa
from server_app import CLOUD_ROOT, app, auth, library, manager_auth, mesh_hub, security

cache = fa.Inflight()
IMMICH_MOUNT = os.environ.get("HOMELAB_IMMICH_MOUNT", "/mnt/homelab-cloud")  # where Immich sees the cloud folder (docker-compose)
FAST_BUDGET = 0.9
LOCAL_S, REMOTE_S, SLOW_S = 0.8, 2.0, 3.0


# --------------------------------------------------------------------------- who is asking
def _is_manager(request: Request) -> bool:
    if getattr(getattr(request, "state", None), "homelab_local", False):   # homelab-find on this server (_fetch_gate)
        return True
    if request.headers.get("x-profile-session"):
        return False
    kind, did = request.headers.get("x-device-kind", ""), request.headers.get("x-device-id", "")
    if kind in ("web", "pen", "finder", "desktop"):
        return False
    return not security.devices() or security.is_manager(did)


def _allowed(fn: Any, *a: Any) -> bool:  # noqa: ANN401
    try:
        fn(*a)
        return True
    except HTTPException:
        return False


def file_target(path: str | Path) -> tuple[str, str] | None:
    """An absolute path -> (files root id, path inside it), the deepest root that holds it."""
    import routes_files

    p = str(path)
    best: tuple[str, str] | None = None
    best_len = -1
    for r in routes_files.files.roots():
        base = str(r.path).rstrip("/")
        if (p == base or p.startswith(base + "/")) and len(base) > best_len:
            best, best_len = (r.id, p[len(base):].lstrip("/")), len(base)
    return best


def immich_host_path(original: str) -> str:
    """Immich's path for a picture of the Homelab cloud folder -> the same file on this machine ("" = not ours)."""
    m = IMMICH_MOUNT.rstrip("/")
    if original.startswith(m + "/"):
        return str(Path(CLOUD_ROOT) / original[len(m) + 1:])
    return ""


def _ts(v: Any) -> float:  # noqa: ANN401
    """Epoch seconds from seconds, milliseconds or an ISO date."""
    if isinstance(v, (int, float)):
        return float(v) / 1000 if v > 1e11 else float(v)
    if isinstance(v, str) and v[:4].isdigit():
        try:
            from datetime import datetime
            return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return 0.0
    return 0.0


def _date(t: float) -> str:
    return time.strftime("%d %b %Y", time.localtime(t)) if t else ""


# --------------------------------------------------------------------------- sources
def src_files(q: str, limit: int) -> list[dict[str, Any]]:
    import routes_files

    out = []
    for r in routes_files.index.search(q, limit=limit * 2)["results"]:
        thumb = f"/v1/files/thumb?root={_enc(r['root'])}&path={_enc(r['path'])}&size=160" if r["kind"] in ("image", "video") else ""
        folder = r["path"].rsplit("/", 1)[0] if "/" in r["path"] else ""
        out.append({"id": f"{r['root']}|{r['path']}", "title": r["name"], "snippet": f"{r['root']}/{folder}".rstrip("/"),
                    "thumb": thumb, "time": r["mtime"], "sub": r["kind"],
                    "open": {"screen": "file", "root": r["root"], "path": r["path"], "size": r["size"], "kind": r["kind"], "dir": r["dir"]}})
    return out


def _enc(s: str) -> str:
    from urllib.parse import quote
    return quote(str(s), safe="")


def photo_rows(rows: list[dict[str, Any]], manager: bool) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        name = Path(r["path"]).name
        target = file_target(r["path"]) if manager else None
        opn = {"screen": "file", "root": target[0], "path": target[1], "size": 0, "kind": "image", "dir": False} if target else {"screen": "gallery"}
        tags = ", ".join(r.get("tags") or [])
        out.append({"id": r["id"], "title": name, "snippet": " · ".join(x for x in (_date(r.get("taken") or 0), tags) if x),
                    "match": tags + " " + r["path"], "thumb": f"/v1/photos/{r['id']}/thumb", "time": r.get("taken") or 0,
                    "dedupe": "photo:" + r["path"], "open": opn})
    return out


def src_photos(owner: str | None, manager: bool) -> Any:  # noqa: ANN401
    def run(q: str, limit: int) -> list[dict[str, Any]]:
        import data_hub as dh
        return photo_rows(dh.photos.search(owner, q=q, limit=limit), manager)
    return run


def _immich() -> Any:  # noqa: ANN401
    import routes_immich
    return routes_immich.client()


def immich_assets(items: list[dict[str, Any]], how: str, base: float = 0) -> list[dict[str, Any]]:
    out = []
    for i, a in enumerate(items):
        host = immich_host_path(str(a.get("originalPath") or ""))
        target = file_target(host) if host else None
        opn = ({"screen": "file", "root": target[0], "path": target[1], "size": 0, "kind": "video" if a.get("type") == "VIDEO" else "image",
                "dir": False} if target else {"screen": "gallery"})
        city = (a.get("exifInfo") or {}).get("city") or ""
        t = _ts(a.get("localDateTime") or a.get("fileCreatedAt"))
        row = {"id": a["id"], "title": a.get("originalFileName") or "photo", "snippet": " · ".join(x for x in (how, _date(t), city) if x),
               "match": city, "thumb": f"/v1/immich/assets/{a['id']}/thumb", "time": t, "dedupe": "photo:" + (host or a["id"]), "open": opn}
        if base:
            row["score"] = round(max(1.0, base - i * 1.5), 2)  # Immich's own order (CLIP similarity) is the ranking
        out.append(row)
    return out


def src_immich_smart(q: str, limit: int) -> list[dict[str, Any]]:
    r = _immich().http.call("/search/smart", {"query": q, "size": max(1, min(limit, 30)), "withExif": True}, "POST") or {}
    return immich_assets(((r.get("assets") or {}).get("items")) or [], "Looks like it", base=42)


def src_immich_ocr(q: str, limit: int) -> list[dict[str, Any]]:
    r = _immich().http.call("/search/metadata", {"ocr": q, "size": max(1, min(limit, 30)), "withExif": True}, "POST") or {}
    return immich_assets(((r.get("assets") or {}).get("items")) or [], "Text in the picture", base=60)


def src_immich_people(q: str, limit: int) -> list[dict[str, Any]]:
    people = _immich().http.call("/search/person?name=" + _enc(q) + "&withHidden=false") or []
    return [{"id": "person:" + p["id"], "title": p.get("name") or "Someone", "snippet": "Person in your photos",
             "thumb": f"/v1/immich/people/{p['id']}/thumb", "open": {"screen": "people", "person": p["id"]}}
            for p in people[:limit] if p.get("name")]


def src_books(q: str, limit: int) -> list[dict[str, Any]]:
    ws = fa.words_of(q)
    out = []
    for b in library.scan("books"):
        hay = (b.get("title", "") + " " + b.get("folder", "")).lower()
        if all(w in hay for w in ws):
            out.append({"id": b["id"], "title": b.get("title") or b.get("name", ""), "snippet": " · ".join(x for x in (b.get("folder", ""), b.get("ext", "").upper()) if x),
                        "match": b.get("folder", ""), "thumb": f"/v1/library/books/{b['id']}/cover", "time": 0,
                        "open": {"screen": "book", "iid": b["id"]}})
    return out


def src_listen(q: str, limit: int) -> list[dict[str, Any]]:
    """Inside audiobooks (owner pick 6, 2026-11-16): the speech-to-text transcripts Follow along makes
    (transcripts/book-<book id>.jsonl). A hit opens the book and can start the audio at that moment (`at_ms`)."""
    import whisper_jobs
    from routes_whisper import TRANSCRIPTS
    ws = fa.words_of(q)
    if not ws:
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()          # one sentence is in up to three windows: it must not use up the limit
    for t in sorted(TRANSCRIPTS.glob("book-*.jsonl"), key=lambda p: -p.stat().st_mtime):
        iid = t.stem[len("book-"):]
        raw = t.read_text(encoding="utf-8", errors="replace").lower()
        if not all(w in raw for w in ws):     # most books: skip reading 20 hours of JSON lines
            continue
        segs = whisper_jobs.read_transcript(t)["segments"]
        for i in range(len(segs)):
            window = " ".join(str(x.get("text", "")) for x in segs[i:i + 3])
            if all(w in window.lower() for w in ws):
                ms = int(float(segs[i].get("start", 0)) * 1000)
                minute = f"listen:{iid}:{ms // 60000}"
                if minute in seen:
                    continue
                seen.add(minute)
                f = library.find("books", iid)
                title = f.stem if f else iid
                hh, mm = divmod(ms // 60000, 60)
                out.append({"id": f"{iid}@{ms}", "title": f"{title} - heard at {hh}:{mm:02d}", "snippet": fa.snippet_around(window, q),
                            "match": window, "time": t.stat().st_mtime, "dedupe": minute,
                            "open": {"screen": "book", "iid": iid, "at_ms": ms}})
                if len(out) >= limit:
                    return out
    return out


def src_notes(folder: Path, who: str | None) -> Any:  # noqa: ANN401
    def run(q: str, limit: int) -> list[dict[str, Any]]:
        from routes_web_ui import NOTE_IMG_REF, note_split
        ws = fa.words_of(q)
        out = []
        for p in sorted(folder.glob("*.md"), key=lambda p: -p.stat().st_mtime):
            try:
                _meta, text = note_split(p.read_text(encoding="utf-8"))
            except OSError:
                continue
            low = text.lower()
            if not all(w in low for w in ws):
                continue
            title = (text.split("\n", 1)[0].lstrip("# ").strip() or p.stem)[:80]
            first = NOTE_IMG_REF.search(text)
            out.append({"id": p.stem, "title": title, "snippet": fa.snippet_around(NOTE_IMG_REF.sub("", text.split("\n", 1)[-1]), q),
                        "match": text[:4000], "thumb": f"/v1/notes/image/{first.group(1)}" if first else "", "time": p.stat().st_mtime,
                        "dedupe": "note:" + p.stem, "open": {"screen": "note", "nid": p.stem}})
            if len(out) >= limit * 3:
                break
        if who is not None:
            import data_hub as dh
            for m in dh.memos.search(q, who, limit):
                nid = Path(str(m.get("note") or "")).stem
                out.append({"id": "memo:" + m["id"], "title": "Voice memo", "snippet": fa.snippet_around(m.get("text", ""), q),
                            "match": m.get("text", ""), "time": m.get("t", 0), "dedupe": "note:" + nid if nid else "memo:" + m["id"],
                            "open": {"screen": "note", "nid": nid} if nid else {"screen": "memos"}})
        return out
    return run


def src_docs(q: str, limit: int) -> list[dict[str, Any]]:
    import routes_paperless
    r = routes_paperless.client().search(q, 1, max(1, min(limit, 25)))
    out = []
    for i, h in enumerate(r.get("results") or []):
        t = _ts(h.get("created") or h.get("added"))
        out.append({"id": str(h["id"]), "title": h.get("title") or h.get("file_name") or f"Document {h['id']}",
                    "snippet": h.get("snippet") or " · ".join(h.get("tags") or []), "time": t,
                    "thumb": f"/v1/find/doc/{h['id']}/thumb",
                    # Paperless ranks full text itself: keep its order, a little below an exact title match
                    "score": round(fa.score(q, h.get("title") or "", h.get("snippet") or "", t) + max(0.0, 20 - i * 2), 2),
                    "open": {"screen": "doc", "id": h["id"], "title": h.get("title") or "", "download": h.get("download") or f"/v1/paperless/doc/{h['id']}/download"}})
    return out


def src_mesh(q: str, limit: int) -> list[dict[str, Any]]:
    ws = fa.words_of(q)
    con = sqlite3.connect(f"file:{mesh_hub.path}?mode=ro", uri=True, timeout=2)
    try:
        sql = "SELECT conv, ts, data FROM messages WHERE conv != 'events'" + "".join(" AND lower(data) LIKE ?" for _ in ws) + " ORDER BY ts DESC LIMIT ?"
        # stored as JSON with \u00e1 for "á": six "any" characters there, and the exact check is made below
        like = ["%" + "".join(ch if ch.isascii() else "_" * 6 for ch in w) + "%" for w in ws]
        rows = con.execute(sql, [*like, limit * 4]).fetchall()
    finally:
        con.close()
    out = []
    for conv, ts, data in rows:
        try:
            m = json.loads(data)
        except ValueError:
            continue
        text = str(m.get("t") or "")
        if not all(w in text.lower() for w in ws):  # the word was only in the JSON keys / other fields
            continue
        title = mesh_hub.conv_title(conv)
        who = "me" if m.get("m") is True else str(m.get("fn") or m.get("f") or "")
        out.append({"id": f"{conv}|{ts}|{m.get('f', '')}", "title": title, "snippet": (who + ": " if who else "") + fa.snippet_around(text, q),
                    "match": text, "time": _ts(ts), "open": {"screen": "mesh", "conv": conv, "title": title, "text": text, "ts": ts, "from": who}})
        if len(out) >= limit:
            break
    return out


def src_claude(q: str, limit: int) -> list[dict[str, Any]]:
    import ask_claude
    from urllib.parse import urlencode
    b = ask_claude.bridge_claude
    if b is None:
        raise LookupError("no Claude Watch bridge set up (claude_bridge in config.toml)")
    status, _ctype, body = b._call("GET", "/v1/search?" + urlencode({"q": q, "limit": max(1, min(limit, 20))}), b"", 60)
    if status != 200:
        raise RuntimeError(f"Claude bridge answered {status}")
    out = []
    for h in json.loads(body or b"{}").get("r") or []:
        who = {"u": "You", "a": "Claude", "q": "Question", "qa": "Answer"}.get(str(h.get("r")), "")
        out.append({"id": f"{h.get('k')}|{h.get('i')}", "title": h.get("t") or "Claude conversation",
                    "snippet": (who + ": " if who else "") + str(h.get("x") or ""), "time": _ts(h.get("u")),
                    "dedupe": "claude:" + str(h.get("k")),  # the bridge gives up to 3 hits per conversation: show it once
                    "open": {"screen": "claude", "key": h.get("k"), "i": h.get("i"), "title": h.get("t") or "", "text": h.get("x") or ""}})
    return out


def sources_for(request: Request) -> list[fa.Source]:
    """The sources this caller may see, each named with whose data it reads (the in-flight cache key)."""
    import routes_data
    from routes_library import _check
    from routes_mesh import _may_see_mesh
    from routes_web_ui import notes_dir

    manager = _is_manager(request)
    out: list[fa.Source] = []
    if manager:
        out.append(fa.Source("file", src_files, LOCAL_S, 1.0, "file"))
    try:
        owner = routes_data._owner(request)
        out.append(fa.Source("photo", src_photos(owner, manager), LOCAL_S, 1.0, f"photo:{owner or '*'}:{int(manager)}"))
    except HTTPException:
        pass
    if manager:
        out += [fa.Source("photo", src_immich_smart, SLOW_S, 1.0, "immich-smart"),
                fa.Source("photo", src_immich_ocr, REMOTE_S, 1.0, "immich-ocr"),
                fa.Source("photo", src_immich_people, REMOTE_S, 1.2, "immich-people")]
    if _allowed(_check, request, "books"):
        out.append(fa.Source("book", src_books, LOCAL_S, 1.1, "book"))
        out.append(fa.Source("book", src_listen, LOCAL_S, 1.0, "listen"))
    try:
        folder = notes_dir(request)
        try:
            who: str | None = routes_data._who(request, "memos")
        except HTTPException:
            who = None
        out.append(fa.Source("note", src_notes(folder, who), LOCAL_S, 1.0, f"note:{folder}:{who}"))
    except HTTPException:
        pass
    if manager:
        out.append(fa.Source("doc", src_docs, REMOTE_S, 1.0, "doc"))
    if _may_see_mesh(request):
        out.append(fa.Source("mesh", src_mesh, LOCAL_S, 0.9, "mesh"))
    if manager:
        out.append(fa.Source("claude", src_claude, SLOW_S, 0.9, "claude"))
    return out


@app.get("/v1/find", dependencies=[Depends(auth)])
async def find(request: Request, q: str = "", kinds: str = "", limit: int = 8, fast: int = 0) -> Any:  # noqa: ANN401
    q = q.strip()[:200]
    srcs = fa.pick(sources_for(request), kinds)
    lim = max(1, min(int(limit), 30))
    out = await fa.run(q, srcs, lim, FAST_BUDGET if fast else None, cache)
    # 2026-11-23 (owner: "error tolerant search for files, documents..."): nothing found -> fix the misspelled
    # words against the file names and library titles, search again and say so ("Showing results for ...").
    try:
        if len(q) >= 4 and not out.get("pending") and not any(g.get("results") for g in out.get("groups") or []):
            import routes_fuzzy
            fixed = await asyncio.to_thread(routes_fuzzy.fix_words, q)
            if fixed and fixed.lower() != q.lower():
                again = await fa.run(fixed, srcs, lim, FAST_BUDGET if fast else None, cache)
                if any(g.get("results") for g in again.get("groups") or []):
                    again["fixed"], again["asked"] = fixed, q
                    return again
    except Exception:  # noqa: BLE001 - the fix is a bonus; the plain answer still goes back
        pass
    return out


@app.get("/v1/find/doc/{doc_id}/thumb", dependencies=[Depends(manager_auth)])
async def find_doc_thumb(doc_id: int) -> Any:  # noqa: ANN401
    import routes_paperless
    pl = routes_paperless.client()
    try:
        data, ctype = await asyncio.to_thread(pl.http.raw, f"/api/documents/{int(doc_id)}/thumb/", None, None, {"Accept": "image/*"})
    except Exception:  # noqa: BLE001
        raise HTTPException(404, "no thumbnail") from None
    return Response(data, media_type=ctype if ctype.startswith("image/") else "image/webp", headers={"cache-control": "private, max-age=86400"})


# --------------------------------------------------------------------------- concierge (assistant plan 9.4, 2026-11-30)
def _local_path(row: dict[str, Any]) -> Path | None:
    """A Find result -> a file on this server (Paperless documents are fetched into its cache first)."""
    o = row.get("open") or {}
    screen = str(o.get("screen") or "")
    if screen == "file":
        import routes_files
        root = next((r for r in routes_files.files.roots() if r.id == o.get("root")), None)
        p = (Path(root.path) / str(o.get("path") or "")) if root else None
        return p if p and p.is_file() else None
    if screen == "book":
        p = library.find("books", str(o.get("iid") or ""))
        return Path(p) if p and Path(p).is_file() else None
    if screen == "doc":
        import routes_paperless
        path, _ctype, _name = routes_paperless.client().fetch_to(int(o.get("id")), False, routes_paperless.CACHE)
        return Path(path)
    return None


def _fetch_gate(request: Request) -> None:
    """Manager phones, or the `homelab-find` command on this server (loopback + the agent token, like send-to-phone)."""
    from routes_home import _local_or_manager
    _local_or_manager(request)
    if not request.headers.get("x-device-id"):
        request.state.homelab_local = True


@app.post("/v1/find/fetch", dependencies=[Depends(_fetch_gate)])
async def find_fetch(request: Request) -> Any:  # noqa: ANN401
    """{q: plain words, send?: true}. One clear match is sent to the phone (AI outbox, "Files from the AI");
    otherwise -> {choices: [RESULT + path]} to pick from (send one with {path})."""
    import ai_outbox
    try:
        b = await request.json()
    except ValueError:
        b = {}
    b = b if isinstance(b, dict) else {}
    if b.get("path"):   # the owner picked one of the choices
        try:
            row = await asyncio.to_thread(ai_outbox.send, str(b["path"]), str(b.get("caption") or ""), "concierge")
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return {"sent": row, "choices": []}
    text = str(b.get("q") or "").strip()[:300]
    if not text:
        raise HTTPException(400, "send {q: what you are looking for}")
    return await fetch_text(request, text, bool(b.get("send", True)))


async def fetch_text(request: Request, text: str, send: bool = True) -> dict[str, Any]:
    """The concierge for plain words (also used by the assistant's ask / voice)."""
    import ai_outbox
    import concierge
    q, kinds = concierge.parse(text)
    srcs = fa.pick(sources_for(request), kinds or "file,doc,book,photo")
    out = await fa.run(q, srcs, 10, None, cache)
    rows = concierge.ranked(out.get("groups") or [])
    choices = []
    for r in rows[:6]:
        try:
            p = await asyncio.to_thread(_local_path, r)
        except Exception:  # noqa: BLE001 - one unreachable source never hides the others
            p = None
        if p is not None:
            choices.append({**r, "path": str(p)})
    best = concierge.winner(choices)
    sent = None
    if best is not None and send:
        try:
            sent = await asyncio.to_thread(ai_outbox.send, best["path"], f"Found for: {text}", "concierge")
        except ValueError as e:
            return {"q": q, "kinds": kinds, "sent": None, "error": str(e), "choices": choices}
    return {"q": q, "kinds": kinds, "sent": sent, "choices": [] if sent else choices}
