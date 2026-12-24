"""Routes and pages of the 2026-12-20 batch (phone 3.91): quotes, dictionary, AniList and authors, words in manga, lyrics, sunrise, photo
clean-up, TV photo frame, PDF signing, phone backup, calendar, KiCad and parts, uptime, app catalogue, tamper alarm, file versions and the
spare server. The work is in one module each; here are only the doors, who may use them, and the timers (`tick`)."""

from __future__ import annotations

import asyncio
import datetime as dt
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response

import anilist
import app_catalogue
import calendar_store
import canary
import dictionary
import file_manager
import file_versions
import jsonfile
import kicad_view
import lyrics
import manga_text
import panels
import parts_drawer
import pdf_sign
import phone_backup
import photo_cleanup
import quotes
import spare_server
import sunrise
import uptime
import upkeep
from panels import _a
from server_app import ALERT_SOURCES, CONFIG_PATH, app, auth, library, manager_auth, security

M = [Depends(manager_auth)]
A = [Depends(auth)]
B = dict[str, Any]


async def _do(fn: Any, *a: Any, **k: Any) -> Any:  # noqa: ANN401
    try:
        return await asyncio.to_thread(fn, *a, **k)
    except (KeyError, file_manager.NotFound):
        raise HTTPException(404, "not found") from None
    except (ValueError, OSError, subprocess.SubprocessError, file_manager.FileError) as e:
        raise HTTPException(400, str(e)[:400]) from None


def _s(b: B, k: str) -> str:
    return str(b.get(k) if b.get(k) is not None else "")


def _pic(b: bytes) -> Response:
    return Response(b, media_type="image/png" if b[:4] == b"\x89PNG" else "image/jpeg", headers={"cache-control": "private, max-age=3600"})


# ------------------------------------------------------------------ quotes, dictionary, lyrics
@app.get("/v1/quotes", dependencies=M)
async def quotes_list(q: str = "", iid: str = "") -> Any:  # noqa: ANN401
    return {"rows": await _do(quotes.listing, q, iid)}


@app.post("/v1/quotes", dependencies=M)
async def quotes_add(b: B) -> Any:  # noqa: ANN401
    return await _do(quotes.add, _s(b, "text"), _s(b, "book"), _s(b, "iid"), int(b.get("block") if b.get("block") is not None else -1), _s(b, "note"), _s(b, "id"))


@app.get("/v1/quotes/export", dependencies=M)
async def quotes_export() -> Any:  # noqa: ANN401
    return {"text": await _do(quotes.export), "name": "quotes.md"}


@app.post("/v1/quotes/{qid}/note", dependencies=M)
async def quotes_note(qid: str, b: B) -> Any:  # noqa: ANN401
    return await _do(quotes.note, qid, _s(b, "text"))


@app.delete("/v1/quotes/{qid}", dependencies=M)
async def quotes_drop(qid: str) -> Any:  # noqa: ANN401
    return await _do(quotes.drop, qid)


@app.get("/v1/dictionary", dependencies=A)
async def dictionary_word(w: str) -> Any:  # noqa: ANN401
    return await _do(dictionary.lookup, w[:60])


@app.get("/v1/dictionary/file", dependencies=A)
async def dictionary_file() -> Any:  # noqa: ANN401
    return FileResponse(await _do(dictionary.ensure), media_type="application/octet-stream")


@app.get("/v1/lyrics/{iid}", dependencies=A)
async def lyrics_of(iid: str, title: str = "", artist: str = "", s: float = 0) -> Any:  # noqa: ANN401
    return await _do(lambda: lyrics.find(library.find("music", iid), title[:200], artist[:200], s))


# ------------------------------------------------------------------ AniList and authors
def _done_ids() -> set[str]:
    st = jsonfile.load(CONFIG_PATH.parent / "books-state" / "_owner" / "state.json", {}) or {}
    read = {k for k, v in ((st.get("prefs") or {}).get("read") or {}).items() if v}
    return read | {k for k, v in (st.get("pos") or {}).items() if isinstance(v, dict) and float(v.get("f") or 0) >= .97}


def reads() -> list[B]:
    """What was read and watched, as AniList wants it: the highest whole chapter / episode."""
    import manga
    done, out = _done_ids(), []
    with manga._lock:
        follows = {k: {"names": [v.get("title"), v.get("title_en"), *(v.get("names") or [])], "folder": v.get("title") or ""} for k, v in manga._st["following"].items()}
    root = manga.directory()
    for mid, f in follows.items():
        folder = root / manga._safe(f["folder"])
        top = 0.0
        for c in folder.glob("*.cbz") if folder.is_dir() else []:
            m = manga._CHAPTER_NO.search(c.stem)
            if m and float(m.group(1)) > top and manga._library_iid(c.relative_to(root).as_posix()) in done:
                top = float(m.group(1))
        if top >= 1:
            out.append({"key": "m:" + mid, "kind": "MANGA", "names": [n for n in f["names"] if n], "n": int(top)})
    try:
        import routes_jellyfin
        jf = routes_jellyfin.client()
        u = jf._user_id()
        shows = {i["Id"]: i for i in (jf.http.call(f"/Items?userId={u}&recursive=true&includeItemTypes=Series&fields=Genres,OriginalTitle&limit=2000") or {}).get("Items", []) if "anime" in [g.lower() for g in i.get("Genres") or []]}
        top: dict[str, int] = {}
        for e in (jf.http.call(f"/Items?userId={u}&recursive=true&includeItemTypes=Episode&filters=IsPlayed&limit=20000") or {}).get("Items", []) if shows else []:
            if e.get("ParentIndexNumber") == 1 and e.get("SeriesId") in shows:      # a later season is another title on AniList
                top[e["SeriesId"]] = max(top.get(e["SeriesId"], 0), int(e.get("IndexNumber") or 0))
        out += [{"key": "a:" + k, "kind": "ANIME", "names": [x for x in (shows[k].get("Name"), shows[k].get("OriginalTitle")) if x], "n": n} for k, n in top.items()]
    except Exception:  # noqa: BLE001 - Jellyfin may be asleep: manga goes on
        pass
    return out


def job_anilist() -> B:
    d = anilist.state()
    if not d["token"] or not d["on"]:
        return {"line": "not connected"}
    try:
        return anilist.push(reads())
    except (ValueError, OSError) as e:
        anilist._change(lambda s, e=e: s.update(error=str(e)[:200]))
        raise


@app.get("/v1/anilist", dependencies=M)
async def anilist_page() -> Any:  # noqa: ANN401
    return await _do(anilist.page)


@app.post("/v1/anilist/{what}", dependencies=M)
async def anilist_do(what: str, b: B) -> Any:  # noqa: ANN401
    if what == "client":
        return await _do(anilist.set_client, _s(b, "client"))
    if what == "token":
        return await _do(anilist.set_token, _s(b, "token"))
    if what == "forget":
        return await _do(anilist.forget)
    if what in ("on", "off"):
        await _do(anilist._change, lambda d: d.update(on=what == "on"))
        return {"message": "On." if what == "on" else "Off."}
    if what == "now":
        upkeep._spawn("anilist", job_anilist)
        return {"message": "Sending what you read and watched. Pull down to refresh in a minute."}
    raise HTTPException(404)


@app.get("/v1/authors/find", dependencies=M)
async def authors_find(q: str) -> Any:  # noqa: ANN401
    return {"rows": await _do(anilist.find_author, q)}


@app.post("/v1/authors", dependencies=M)
async def authors_add(b: B) -> Any:  # noqa: ANN401
    rows = await _do(anilist.find_author, _s(b, "name"))
    if not rows:
        raise HTTPException(400, "Nobody with that name was found.")
    return await _do(anilist.follow, rows[0]["id"])


@app.post("/v1/authors/{aid}/{what}", dependencies=M)
async def authors_do(aid: int, what: str) -> Any:  # noqa: ANN401
    if what not in ("follow", "unfollow"):
        raise HTTPException(404)
    return await _do(anilist.follow, aid) if what == "follow" else await _do(anilist.unfollow, str(aid))


# ------------------------------------------------------------------ words in manga
def _manga() -> tuple[Path, list[str]]:
    """The manga folder, and the series in the order they are read: put in front by hand, then the last opened."""
    import manga
    root = manga.directory().resolve()
    st = jsonfile.load(CONFIG_PATH.parent / "books-state" / "_owner" / "state.json", {}) or {}
    last = {k: int(v.get("at") or 0) for k, v in (st.get("pos") or {}).items() if isinstance(v, dict)}
    when: dict[str, int] = {}
    for r in library.scan("manga"):
        if r["id"] in last:
            n = str(r.get("folder") or "").split("/")[0]
            when[n] = max(when.get(n, 0), last[r["id"]])
    return root, [*manga_text.state()["first"], *sorted(when, key=lambda n: -when[n])]


def job_mangatext() -> B:
    return manga_text.run(*_manga()) if manga_text.state()["night"] else {"line": "off"}


@app.get("/v1/manga-text", dependencies=M)
async def mangatext_page() -> Any:  # noqa: ANN401
    return await _do(lambda: manga_text.numbers(_manga()[0]))


@app.get("/v1/manga-text/find", dependencies=M)
async def mangatext_find(q: str) -> Any:  # noqa: ANN401
    def go() -> B:
        import manga
        root = manga.directory().resolve()
        rows = manga_text.search(q[:200])
        for r in rows:
            r["iid"] = manga._library_iid(r["path"], root)
        return {"rows": [{**r, "title": f"{r['series']} · {r['chapter'].split(' - ')[0]} · page {r['page']}"} for r in rows]}
    return await _do(go)


@app.get("/v1/manga-text/page", dependencies=M)
async def mangatext_picture(path: str, n: int, size: int = 900) -> Any:  # noqa: ANN401
    return _pic(await _do(lambda: manga_text.picture(_manga()[0], path, n - 1, max(100, min(size, 1800)))))


@app.post("/v1/manga-text/{what}", dependencies=M)
async def mangatext_do(what: str, b: B) -> Any:  # noqa: ANN401
    if what in ("on", "off"):
        await _do(lambda: jsonfile.save(manga_text.STATE, {**manga_text.state(), "night": what == "on"}))
        return {"message": "It reads new chapters at night." if what == "on" else "Off. What was read can still be searched."}
    if what == "now":
        threading.Thread(target=lambda: manga_text.run(*_manga(), by_hand=20), name="manga-text", daemon=True).start()
        return {"message": "Reading 20 chapters now, about a minute each."}
    if what == "stop":
        return manga_text.stop()
    raise HTTPException(404)


@app.post("/v1/manga-text/first/{name}", dependencies=M)
async def mangatext_first(name: str) -> Any:  # noqa: ANN401
    def go() -> B:
        s = manga_text.state()
        jsonfile.save(manga_text.STATE, {**s, "first": [name, *[x for x in s["first"] if x != name]][:30]})
        return {"message": f"{name} is read first."}
    return await _do(go)


# ------------------------------------------------------------------ sunrise
def _lamps() -> dict[str, str]:
    from smart import home
    return {k: d["name"] for k, d in home.public().items()}


@app.get("/v1/sunrise", dependencies=M)
async def sunrise_page() -> Any:  # noqa: ANN401
    return await _do(lambda: sunrise.page(_lamps()))


@app.post("/v1/sunrise", dependencies=M)
async def sunrise_save(b: B) -> Any:  # noqa: ANN401
    return await _do(lambda: sunrise.save(bool(b.get("on")), _s(b, "time"), _s(b, "days"), b.get("minutes"), _s(b, "lamps"), bool(b.get("phone")), _lamps()))


@app.post("/v1/sunrise/alarm", dependencies=M)
async def sunrise_alarm(b: B) -> Any:  # noqa: ANN401
    """The phone's next alarm clock time in ms (0 = none)."""
    return await _do(sunrise.phone_alarm, int(b.get("at") or 0))


@app.post("/v1/sunrise/{what}", dependencies=M)
async def sunrise_do(what: str) -> Any:  # noqa: ANN401
    from smart import home
    if what == "stop":
        return sunrise.stop()
    if what == "try":
        if not _lamps():
            raise HTTPException(400, "Add a lamp first (Server › Smart home › Lights).")
        if sunrise._run["at"]:
            raise HTTPException(400, "A sunrise is already running.")
        t = time.time()
        threading.Thread(target=sunrise.shine, args=(home, t + 60, {**sunrise.state(), "minutes": 1}, lambda s: time.sleep(3)), daemon=True).start()
        return {"message": "A sunrise in one minute, so you can see it."}
    raise HTTPException(404)


# ------------------------------------------------------------------ photos
def _immich() -> Any:  # noqa: ANN401
    import routes_immich
    return routes_immich.client()


def _busy_now() -> bool:
    import game_mode_state
    return game_mode_state.playing()


def job_photos() -> B:
    if _busy_now():
        return {"line": "waiting: a game is running"}
    return photo_cleanup.scan(_immich(), held=_busy_now)


@app.get("/v1/photo-cleanup", dependencies=M)
async def cleanup_page() -> Any:  # noqa: ANN401
    return await _do(photo_cleanup.listing)


@app.post("/v1/photo-cleanup/{what}", dependencies=M)
async def cleanup_do(what: str, b: B) -> Any:  # noqa: ANN401
    ids = [str(x) for x in b.get("ids") or []]
    if what == "scan":
        upkeep._spawn("photos", job_photos)
        return {"message": "Looking through your photos. The first time takes a while."}
    if what == "keep":
        return await _do(photo_cleanup.leave, ids)
    if what == "remove":
        try:
            return await _do(lambda: photo_cleanup.remove(_immich(), ids))
        except HTTPException:
            raise
        except Exception:  # noqa: BLE001
            raise HTTPException(502, "Immich did not answer. Nothing was removed.") from None
    raise HTTPException(404)


FRAME = CONFIG_PATH.parent / "tv-frame.json"


def _frame() -> B:
    return {"on": True, "minutes": 5, "seconds": 20, "album": "", "favorites": False, **(jsonfile.load(FRAME, {}) or {})}


def _albums() -> list[B]:
    try:
        return [{"id": a["id"], "name": a["albumName"]} for a in _immich().http.call("/albums") or []]
    except Exception:  # noqa: BLE001 - Immich is asleep
        return []


@app.get("/v1/tv-frame", dependencies=M)
async def frame_page() -> Any:  # noqa: ANN401
    def go() -> B:
        f, al = _frame(), _albums()
        name = next((a["name"] for a in al if a["id"] == f["album"]), "every photo" if not f["album"] else "an album that is gone")
        return {"on": "on" if f["on"] else "off", "shows": "favourites" if f["favorites"] else name, "line": f"after {f['minutes']} minutes, a new photo every {f['seconds']} seconds", "albums": ", ".join(a["name"] for a in al) or "none (or Immich is asleep)"}
    return await _do(go)


@app.post("/v1/tv-frame", dependencies=M)
async def frame_save(b: B) -> Any:  # noqa: ANN401
    def go() -> B:
        want, al = _s(b, "album").strip().lower(), _albums()
        hit = next((a["id"] for a in al if a["name"].lower() == want), "")
        if want and not hit:
            raise ValueError("There is no album with that name: " + (", ".join(a["name"] for a in al) or "Immich does not answer now"))
        jsonfile.save(FRAME, {"on": bool(b.get("on")), "minutes": max(1, min(int(b.get("minutes") or 5), 240)), "seconds": max(5, min(int(b.get("seconds") or 20), 600)), "album": hit, "favorites": bool(b.get("favorites"))})
        return {"message": "Saved. The TV box picks it up within a few minutes."}
    return await _do(go)


def _box(request: Request) -> None:
    import routes_tv
    routes_tv._box_only(request)


@app.get("/v1/tv/box/photos", dependencies=[Depends(auth), Depends(_box)])
async def frame_photos() -> Any:  # noqa: ANN401
    """For the TV box: the settings and a fresh handful of photos."""
    def go() -> B:
        f = _frame()
        ids: list[str] = []
        if f["on"]:
            try:
                body = {"size": 60, "type": "IMAGE", **({"albumIds": [f["album"]]} if f["album"] else {}), **({"isFavorite": True} if f["favorites"] else {})}
                ids = [a["id"] for a in _immich().http.call("/search/random", body, "POST") or []]
            except Exception:  # noqa: BLE001 - no photos now: the menu just stays
                pass
        return {"on": f["on"], "minutes": f["minutes"], "seconds": f["seconds"], "ids": ids}
    return await _do(go)


@app.get("/v1/tv/box/photo", dependencies=[Depends(auth), Depends(_box)])
async def frame_photo(id: str) -> Any:  # noqa: ANN401, A002
    def go() -> bytes:
        try:
            return _immich().asset_thumb(id, "preview")[0]
        except ValueError:
            raise
        except Exception:  # noqa: BLE001
            raise ValueError("no photo") from None
    return _pic(await _do(go))


# ------------------------------------------------------------------ PDF signing
def _pdf(root: str, path: str) -> tuple[Any, Path]:
    import routes_files
    p = routes_files.files.file(root, path)
    if p.suffix.lower() != ".pdf":
        raise ValueError("This is not a PDF.")
    return routes_files.files, p


@app.get("/v1/pdf/info", dependencies=M)
async def pdf_info(root: str, path: str) -> Any:  # noqa: ANN401
    return await _do(lambda: pdf_sign.info(_pdf(root, path)[1].read_bytes()))


@app.get("/v1/pdf/page", dependencies=M)
async def pdf_page(root: str, path: str, n: int = 0, w: int = 1400) -> Any:  # noqa: ANN401
    return _pic(await _do(lambda: pdf_sign.picture(_pdf(root, path)[1].read_bytes(), n, w)))


@app.post("/v1/pdf/sign", dependencies=M)
async def pdf_save(b: B) -> Any:  # noqa: ANN401
    """{root, path, marks} -> a copy "<name> (signed).pdf" beside it."""
    def go() -> B:
        _, p = _pdf(_s(b, "root"), _s(b, "path"))
        out = pdf_sign.stamp(p.read_bytes(), b.get("marks") or [])
        base = re.sub(r" \(signed(?: \d+)?\)$", "", p.stem)
        new = next(x for x in (p.with_name(f"{base} (signed{'' if i == 1 else f' {i}'}).pdf") for i in range(1, 1000)) if not x.exists())
        new.write_bytes(out)
        return {"message": f"Saved as {new.name}", "name": new.name, "path": str(Path(_s(b, "path")).with_name(new.name))}
    return await _do(go)


# ------------------------------------------------------------------ phone backup and contacts
def _dev(request: Request) -> str:
    return request.headers.get("x-device-id", "")[:80] or "phone"


@app.get("/v1/phone-backup", dependencies=M)
async def pb_page(request: Request) -> Any:  # noqa: ANN401
    return {**await _do(phone_backup.page), "marks": await _do(phone_backup.marks, _dev(request))}


@app.post("/v1/phone-backup", dependencies=M)
async def pb_put(request: Request, b: B) -> Any:  # noqa: ANN401
    return await _do(phone_backup.put, _dev(request), b.get("sms") or [], b.get("calls") or [])


@app.get("/v1/phone-backup/{what}", dependencies=M)
async def pb_list(what: str, q: str = "", num: str = "") -> Any:  # noqa: ANN401
    fn = {"talks": phone_backup.talks, "calls": phone_backup.calls, "search": lambda: phone_backup.search(q), "people": lambda: phone_backup.people(q)}.get(what)
    if what == "talk":
        return await _do(phone_backup.talk, num)
    if fn is None:
        raise HTTPException(404)
    return {"rows": await _do(fn)}


@app.post("/v1/contacts", dependencies=M)
async def contacts_put(request: Request, b: B) -> Any:  # noqa: ANN401
    return await _do(phone_backup.people_put, _dev(request), b.get("cards") or [], bool(b.get("whole")))


@app.get("/v1/contacts/cards", dependencies=M)
async def contacts_cards(request: Request, uid: str = "", missing: int = 0) -> Any:  # noqa: ANN401
    """vCard text: one person, everybody, or (missing=1) those this phone does not have."""
    return {"text": await _do(lambda: phone_backup.cards([uid] if uid else None, _dev(request) if missing else ""))}


# ------------------------------------------------------------------ calendar
@app.post("/v1/agenda/sync", dependencies=M)
async def agenda_sync(b: B) -> Any:  # noqa: ANN401
    return await _do(calendar_store.sync, b.get("events") or [], int(b.get("since") or 0))


@app.get("/v1/agenda", dependencies=M)
async def agenda_page() -> Any:  # noqa: ANN401
    return await _do(calendar_store.page)


@app.get("/v1/agenda/between", dependencies=M)
async def agenda_between(a: str, b: str) -> Any:  # noqa: ANN401
    return await _do(lambda: {"rows": calendar_store.between(dt.date.fromisoformat(a), min(dt.date.fromisoformat(b), dt.date.fromisoformat(a) + dt.timedelta(days=400)))})


@app.post("/v1/agenda", dependencies=M)
async def agenda_add(b: B) -> Any:  # noqa: ANN401
    """The simple form of the web page: date, from, to, name."""
    def go() -> B:
        day, a, z = _s(b, "date").strip(), _s(b, "from").strip(), _s(b, "to").strip()
        e = {"title": _s(b, "title"), "place": _s(b, "place"), "repeat": {"every ": ""}.get(_s(b, "repeat"), _s(b, "repeat").strip().lower()), "all_day": not a, "start": f"{day}T{a}" if a else day, "end": f"{day}T{z or a}" if a else day, "remind": b.get("remind") if b.get("remind") not in (None, "") else None}
        calendar_store.put(e)
        return {"message": "Added."}
    return await _do(go)


@app.delete("/v1/agenda/{eid}", dependencies=M)
async def agenda_drop(eid: str) -> Any:  # noqa: ANN401
    return await _do(calendar_store.remove, eid)


@app.post("/v1/agenda/found/{fid}/{what}", dependencies=M)
async def agenda_found(fid: str, what: str) -> Any:  # noqa: ANN401
    return await _do(calendar_store.take if what == "take" else calendar_store.drop_found, fid)


@app.post("/v1/agenda/week", dependencies=M)
async def agenda_week(b: B) -> Any:  # noqa: ANN401
    """The watch's week timetable: {doc, reminders, at}; answers with the newer of the two."""
    return await _do(calendar_store.week_sync, b.get("doc"), b.get("reminders"), int(b.get("at") or 0))


@app.get("/v1/agenda/ics", dependencies=M)
async def agenda_ics() -> Any:  # noqa: ANN401
    return {"text": await _do(calendar_store.ics), "name": "homelab-calendar.ics"}


@app.post("/v1/agenda/ics", dependencies=M)
async def agenda_read(b: B) -> Any:  # noqa: ANN401
    return await _do(calendar_store.read_ics, _s(b, "text")[:5_000_000])


# ------------------------------------------------------------------ KiCad and parts
@app.get("/v1/kicad", dependencies=M)
async def kicad_list(q: str = "") -> Any:  # noqa: ANN401
    def go() -> B:
        rows = [r for r in kicad_view.projects().values() if all(w in (r["name"] + r["line"]).lower() for w in q.lower().split())]
        return {"rows": rows, "line": f"{len(kicad_view.projects())} boards" if kicad_view.tool() else "KiCad is not installed on this computer"}
    return await _do(go)


@app.get("/v1/kicad/{pid}", dependencies=M)
async def kicad_one(pid: str, boards: int = 1) -> Any:  # noqa: ANN401
    def go() -> B:
        d = kicad_view.make(pid)
        need = parts_drawer.missing(d["parts"], max(1, min(boards, 1000)))
        short = [r for r in need if not r["ok"]]
        return {**d, "id": pid, "pics": [{**p, "id": pid} for p in d["pics"]], "need": need, "count": f"{len(d['parts'])} kinds, {sum(p['qty'] for p in d['parts'])} pieces", "short": f"{len(short)} of {len(need)} kinds missing" if need else "no parts list",
                "problem": "; ".join(d["errors"]) or "none"}
    return await _do(go)


@app.get("/v1/kicad/{pid}/pic/{name}", dependencies=M)
async def kicad_pic(pid: str, name: str, w: int = 0) -> Any:  # noqa: ANN401
    return _pic(await _do(kicad_view.picture, pid, name, max(0, min(w, 3200))))


@app.post("/v1/kicad/{pid}/built", dependencies=M)
async def kicad_built(pid: str, b: B) -> Any:  # noqa: ANN401
    return await _do(lambda: parts_drawer.use(kicad_view.make(pid)["parts"], max(1, parts_drawer._int(b.get("n") or 1))))


@app.get("/v1/parts", dependencies=M)
async def parts_list(q: str = "") -> Any:  # noqa: ANN401
    rows = await _do(parts_drawer.listing, q)
    return {"rows": rows, "items": [{**r, "location": r["place"], "package": r["foot"]} for r in rows[:100]],      # items: phones before 3.91
            "line": f"{len(rows)} kinds, {sum(r['qty'] for r in rows)} pieces"}


@app.post("/v1/parts", dependencies=M)
async def parts_add(b: B) -> Any:  # noqa: ANN401
    return await _do(parts_drawer.add, _s(b, "name"), b.get("qty") if b.get("qty") not in (None, "") else 1, _s(b, "place") or _s(b, "location"), _s(b, "foot") or _s(b, "package"), _s(b, "lcsc"), _s(b, "note"))


@app.post("/v1/parts/list", dependencies=M)
async def parts_read(b: B) -> Any:  # noqa: ANN401
    """Reads an order list that is already on the server (File manager path under the home folder) or pasted text."""
    def go() -> B:
        t = _s(b, "text")
        if not t:
            p = (Path.home() / _s(b, "path").lstrip("~/")).resolve()
            if Path.home().resolve() not in p.parents or p.suffix.lower() not in (".csv", ".tsv", ".txt") or not p.is_file():
                raise ValueError("Give a .csv file in your home folder, for example Downloads/lcsc.csv")
            t = p.read_text("utf-8", "replace")[:5_000_000]
        return parts_drawer.read_list(t)
    return await _do(go)


@app.post("/v1/parts/{pid}/{what}", dependencies=M)
async def parts_change(pid: str, what: str, b: B) -> Any:  # noqa: ANN401
    return await _do(parts_drawer.change, pid, what, _s(b, "value"))


# ------------------------------------------------------------------ uptime, catalogue, tamper alarm, versions, spare
@app.get("/v1/uptime", dependencies=M)
async def uptime_page(days: int = 30) -> Any:  # noqa: ANN401
    return await _do(uptime.listing, max(1, min(days, 365)))


@app.get("/v1/uptime/{name}", dependencies=M)
async def uptime_one(name: str) -> Any:  # noqa: ANN401
    return await _do(uptime.detail, name)


@app.get("/v1/catalogue", dependencies=M)
async def catalogue_page() -> Any:  # noqa: ANN401
    return await _do(app_catalogue.listing)


@app.post("/v1/catalogue/{aid}/{what}", dependencies=M)
async def catalogue_do(aid: str, what: str) -> Any:  # noqa: ANN401
    r = await _do(app_catalogue.install, aid) if what == "install" else await _do(app_catalogue.switch, aid, what)
    security.log("app", f"catalogue: {what} {aid}", "")
    return r


@app.get("/v1/canary", dependencies=M)
async def canary_page() -> Any:  # noqa: ANN401
    return await _do(canary.page)


@app.post("/v1/canary/{what}", dependencies=M)
async def canary_do(what: str) -> Any:  # noqa: ANN401
    if what in ("on", "off"):
        return await _do(canary.switch, what == "on")
    if what == "fine":
        return await _do(canary.fine)
    raise HTTPException(404)


@app.get("/v1/versions", dependencies=M)
async def versions_page(q: str = "") -> Any:  # noqa: ANN401
    return {**await _do(file_versions.page), "rows": await _do(file_versions.search, q)}


@app.get("/v1/versions/{vid}", dependencies=M)
async def versions_one(vid: int) -> Any:  # noqa: ANN401
    return await _do(file_versions.versions, vid)


@app.get("/v1/versions/{vid}/file", dependencies=M)
async def versions_file(vid: int) -> Any:  # noqa: ANN401
    return Response((await _do(file_versions.content, vid))[1], media_type="application/octet-stream")


@app.post("/v1/versions/{vid}/{what}", dependencies=M)
async def versions_do(vid: int, what: str) -> Any:  # noqa: ANN401
    if what not in ("back", "beside"):
        raise HTTPException(404)
    r = await _do(file_versions.restore, vid, what == "beside")
    security.log("files", f"older version put back ({what})", "")
    return r


@app.get("/v1/spare", dependencies=M)
async def spare_page() -> Any:  # noqa: ANN401
    return await _do(spare_server.page)


@app.post("/v1/spare/{what}", dependencies=M)
async def spare_do(what: str) -> Any:  # noqa: ANN401
    if what == "close":
        return await _do(spare_server.close)
    raise HTTPException(404)


# ------------------------------------------------------------------ timers
def _job_tv_dict() -> B:
    dictionary.ensure()
    return {"line": "ready"}


JOBS: tuple[tuple[str, float, int, Any], ...] = (      # name, every (s), not before this many passes of the loop (5 s each), what
    ("uptime", 55, 6, uptime.tick), ("canary", 55, 24, canary.check), ("sunrise", 25, 6, lambda: {"line": sunrise.tick(__import__("smart").home)}),
    ("versions", 3600, 180, file_versions.scan), ("versions-thin", 86400, 400, file_versions.thin), ("dictionary", 30 * 86400, 60, _job_tv_dict),
    ("anilist", 3600, 240, job_anilist), ("authors", 86400, 300, anilist.check_authors), ("photos", 86400, 500, job_photos), ("mangatext", 900, 200, job_mangatext), ("spare", 1800, 24, spare_server.job))


async def tick(n: int) -> None:
    for name, every, after, fn in JOBS:
        if n >= after and upkeep._due(name, every):
            upkeep._spawn(name, fn)


# ------------------------------------------------------------------ pages
def _kicad_panel(pid: str) -> B | None:
    r = kicad_view.projects().get(pid)
    if not r:
        return None
    p = f"/v1/kicad/{pid}"
    return {"id": "kicad-" + pid, "title": r["name"], "mgr": True, "hidden": True, "blocks": [
        {"t": "text", "text": "The first time KiCad needs about 20 seconds to draw a board."},
        {"t": "gallery", "src": p, "path": "pics", "image": p + "/pic/{file}", "title": "{title}", "caption": "", "zoom": True},
        {"t": "kv", "src": p, "rows": [["Parts", "{count}"], ["For one board", "{short}"], ["Problems", "{problem}"]]},
        {"t": "form", "title": "What do I need?", "fields": [{"k": "boards", "label": "How many boards", "kind": "number", "value": "1"}], "submit": {"label": "Look in the drawer", "path": p, "method": "GET", "show": {"path": "need", "title": "{title}", "sub": "{line}"}}},
        {"t": "form", "title": "Built it?", "fields": [{"k": "n", "label": "Boards built", "kind": "number", "value": "1"}], "submit": _a("Take the parts out of the drawer", p + "/built", confirm="Take these parts out of the drawer?")}]}


def _uptime_panel(name: str) -> B:
    from urllib.parse import quote
    p = "/v1/uptime/" + quote(name, safe="")
    return {"id": "uptime-" + name, "title": name, "mgr": True, "hidden": True, "blocks": [
        {"t": "kv", "src": p, "rows": [["Now", "{now}"], ["Last day", "{d1}"], ["Last 7 days", "{d7}"], ["Last 30 days", "{d30}"], ["Last 90 days", "{d90}"], ["Last year", "{d365}"]]},
        {"t": "chart", "src": p, "y": "days", "label": "Percent up, each of the last 30 days"}, {"t": "list", "src": p, "path": "stops", "title": "{title}", "sub": "{line}", "empty": "It has not been down since this page started counting."}]}


def _talk_panel(num: str) -> B:
    from urllib.parse import quote
    return {"id": "talk-" + num, "title": "Messages", "mgr": True, "hidden": True, "blocks": [{"t": "list", "src": "/v1/phone-backup/talk?num=" + quote(num, safe=""), "path": "rows", "title": "{title}", "sub": "{line}"}]}


def _version_panel(vid: str) -> B | None:
    if not vid.isdigit():
        return None
    return {"id": "version-" + vid, "title": "Older versions", "mgr": True, "hidden": True, "blocks": [
        {"t": "kv", "src": "/v1/versions/" + vid, "rows": [["File", "{name}"], ["Folder", "{folder}"], ["Now", "{now}"]]},
        {"t": "list", "src": "/v1/versions/" + vid, "path": "rows", "title": "{title}", "sub": "{line}", "row_actions": [
            _a("Put this one back", "/v1/versions/{id}/back", confirm="Put this version back? How the file is now is kept too, so you can undo it."), _a("Save beside it", "/v1/versions/{id}/beside")]}]}


_before = panels.get


def _get(pid: str, manager: bool, perms: set[str] | None) -> B | None:
    """Pages made when they are opened: one board, one service, one conversation, one file."""
    for start, make in (("kicad-", _kicad_panel), ("uptime-", _uptime_panel), ("talk-", _talk_panel), ("version-", _version_panel)):
        if pid.startswith(start):
            return make(pid[len(start):]) if manager else None
    return _before(pid, manager, perms)


panels.get = _get

PANELS = [
    {"id": "quotes", "title": "Quotes", "sub": "Passages you marked in books", "mgr": True, "place": "library", "blocks": [
        {"t": "form", "title": "Search", "fields": [{"k": "q", "label": "Word, book or note"}], "submit": {"label": "Search", "path": "/v1/quotes", "method": "GET", "show": {"path": "rows", "title": "{text}", "sub": "{line}"}}},
        {"t": "list", "src": "/v1/quotes", "path": "rows", "title": "{text}", "sub": "{line}", "empty": "Nothing marked yet. Hold a paragraph in a book to mark it.",
         "row_actions": [{"label": "Copy", "native": "copy", "text": "{text}\n{book}"}, _a("Note", "/v1/quotes/{id}/note", ask={"k": "text", "label": "Your note", "value": "{note}"}), _a("Remove", "/v1/quotes/{id}", method="DELETE", confirm="Remove this quote?")]},
        {"t": "button", "label": "Save all as a file", "action": {"label": "Save", "native": "save", "path": "/v1/quotes/export", "method": "GET"}}]},
    {"id": "anilist", "title": "AniList", "sub": "Your reading and watching on your AniList list", "mgr": True, "place": "library", "blocks": [
        {"t": "kv", "src": "/v1/anilist", "rows": [["Account", "{user}"], ["Sending", "{on}"], ["Last time", "{last}"], ["Not found there", "{unknown}"], ["Problem", "{error}"]]},
        {"t": "button", "label": "Send now", "action": _a("Send", "/v1/anilist/now")}, {"t": "button", "label": "Turn on", "action": _a("On", "/v1/anilist/on")}, {"t": "button", "label": "Turn off", "action": _a("Off", "/v1/anilist/off")},
        {"t": "text", "text": "It only moves your progress up. It never lowers a number, removes a title or changes a score. Titles that do not match exactly are left out."},
        {"t": "list", "src": "/v1/anilist", "path": "log", "title": "{name}", "sub": "{line}", "empty": ""},
        {"t": "text", "text": "Connect, once: 1. Open AniList settings › Developer and make a client. Name: Homelab. Redirect URL: https://anilist.co/api/v2/oauth/pin  2. Type its ID here. 3. Press Get the key, allow it, and paste the long key."},
        {"t": "button", "label": "Open AniList settings", "action": {"label": "Open", "native": "open", "url": "https://anilist.co/settings/developer"}},
        {"t": "form", "title": "Client ID", "fields": [{"k": "client", "label": "The number under ID"}], "submit": _a("Save", "/v1/anilist/client")},
        {"t": "list", "src": "/v1/anilist", "path": "steps", "title": "Get the key", "sub": "Opens AniList; press Authorize and copy the key", "empty": "", "row_actions": [{"label": "Get the key", "native": "open", "url": "{login}"}]},
        {"t": "form", "title": "The key", "fields": [{"k": "token", "label": "Paste the key", "kind": "password"}], "submit": _a("Connect", "/v1/anilist/token")},
        {"t": "button", "label": "Disconnect", "action": _a("Disconnect", "/v1/anilist/forget", confirm="Forget the key? Nothing on AniList changes.")}]},
    {"id": "authors", "title": "Authors you follow", "sub": "An alert when they start something new", "mgr": True, "place": "library", "blocks": [
        {"t": "list", "src": "/v1/anilist", "path": "news", "title": "New: {title}", "sub": "{line}", "empty": "", "row_actions": [{"label": "Open", "native": "open", "url": "{url}"}]},
        {"t": "list", "src": "/v1/anilist", "path": "authors", "title": "{name}", "sub": "{line}", "empty": "You follow nobody yet.", "row_actions": [_a("Stop following", "/v1/authors/{id}/unfollow", confirm="Stop following {name}?")]},
        {"t": "form", "title": "Who is it?", "fields": [{"k": "q", "label": "Author or artist"}], "submit": {"label": "Look", "path": "/v1/authors/find", "method": "GET", "show": {"path": "rows", "title": "{name}", "sub": "{line}"}}},
        {"t": "form", "title": "Follow", "fields": [{"k": "name", "label": "Author or artist (the first one found)"}], "submit": _a("Follow", "/v1/authors")},
        {"t": "text", "text": "Looked up once a day on AniList: manga, light novels and anime. No account is needed for this."}]},
    {"id": "mangatext", "title": "Search inside manga", "sub": "Find the page of a line you remember", "mgr": True, "place": "library", "blocks": [
        {"t": "form", "title": "What did they say?", "fields": [{"k": "q", "label": "A few words"}], "submit": {"label": "Find the page", "path": "/v1/manga-text/find", "method": "GET", "show": {"path": "rows", "title": "{title}", "sub": "{text}", "image": "/v1/manga-text/page?path={path}&n={page}", "manga": "{iid}", "page": "{page}"}}},
        {"t": "kv", "src": "/v1/manga-text", "rows": [["Chapters read", "{chapters}"], ["Pages", "{pages}"], ["Now", "{now}"], ["At night", "{night}"]]},
        {"t": "button", "label": "Read 20 chapters now", "action": _a("Read", "/v1/manga-text/now")}, {"t": "button", "label": "Stop", "action": _a("Stop", "/v1/manga-text/stop")},
        {"t": "button", "label": "Read at night: on", "action": _a("On", "/v1/manga-text/on")}, {"t": "button", "label": "Read at night: off", "action": _a("Off", "/v1/manga-text/off")},
        {"t": "text", "text": "The server reads the words on every page between 01:00 and 07:00, the series you read last first. It waits while you play, watch or read, and on battery."},
        {"t": "list", "src": "/v1/manga-text", "path": "series", "title": "{name}", "sub": "{line}", "row_actions": [_a("Read this one first", "/v1/manga-text/first/{name}")]}]},
    {"id": "sunrise", "title": "Sunrise alarm", "sub": "Lamps that slowly get brighter before you wake", "mgr": True, "place": "server", "blocks": [
        {"t": "kv", "src": "/v1/sunrise", "rows": [["", "{line}"], ["Fixed time", "{plan}"], ["Phone's next alarm", "{phone}"], ["Lamps used", "{lamps}"], ["Lamps you have", "{known}"], ["Running now", "{running}"]]},
        {"t": "form", "title": "Set it", "fields": [{"k": "on", "label": "On", "kind": "bool", "value": "true"}, {"k": "phone", "label": "Follow the alarm set on the phone", "kind": "bool", "value": "true"}, {"k": "time", "label": "Otherwise at", "value": "07:00"},
                                                          {"k": "days", "label": "On these days", "value": "mon tue wed thu fri"}, {"k": "minutes", "label": "Minutes of sunrise", "kind": "number", "value": "25"}, {"k": "lamps", "label": "Lamps, with commas (empty = all)"}], "submit": _a("Save", "/v1/sunrise")},
        {"t": "button", "label": "Show me (one minute)", "action": _a("Show", "/v1/sunrise/try")}, {"t": "button", "label": "Stop the sunrise", "action": _a("Stop", "/v1/sunrise/stop")},
        {"t": "text", "text": "Turning a lamp off during the sunrise stops it. The sound still comes from your phone's own alarm."}]},
    {"id": "tvframe", "title": "Photos on the TV", "sub": "Your photos when the TV box has nothing to do", "mgr": True, "place": "library", "blocks": [
        {"t": "kv", "src": "/v1/tv-frame", "rows": [["Now", "{on}"], ["Shows", "{shows}"], ["When", "{line}"], ["Your albums", "{albums}"]]},
        {"t": "form", "title": "Set it", "fields": [{"k": "on", "label": "On", "kind": "bool", "value": "true"}, {"k": "album", "label": "Only this album (empty = every photo)"}, {"k": "favorites", "label": "Only favourites", "kind": "bool"},
                                                    {"k": "minutes", "label": "Start after this many minutes", "kind": "number", "value": "5"}, {"k": "seconds", "label": "Seconds per photo", "kind": "number", "value": "20"}], "submit": _a("Save", "/v1/tv-frame")},
        {"t": "text", "text": "Any button on the remote goes back to the menu. Needs the newest TV box image."}]},
    {"id": "phonebackup", "title": "Texts and calls", "sub": "The copy of your phone's messages and call log", "mgr": True, "place": "server", "blocks": [
        {"t": "kv", "src": "/v1/phone-backup", "rows": [["Messages", "{sms}"], ["Calls", "{calls}"], ["Newest", "{newest}"]]},
        {"t": "button", "label": "Back up this phone now", "action": {"label": "Back up", "native": "phonebackup"}},
        {"t": "form", "title": "Search", "fields": [{"k": "q", "label": "Words in a message"}], "submit": {"label": "Search", "path": "/v1/phone-backup/search", "method": "GET", "show": {"path": "rows", "title": "{title}", "sub": "{line}"}}},
        {"t": "list", "src": "/v1/phone-backup/talks", "path": "rows", "title": "{name}", "sub": "{line}", "empty": "Nothing yet. Press the button above; the phone asks for permission once.", "open": "talk-{num}"}]},
    {"id": "calllog", "title": "Call log", "sub": "Every call, also after the phone forgets", "mgr": True, "place": "server", "blocks": [
        {"t": "list", "src": "/v1/phone-backup/calls", "path": "rows", "title": "{title}", "sub": "{line}", "empty": "Nothing yet. Back up under Texts and calls."}]},
    {"id": "contacts", "title": "Contacts", "sub": "Your own copy, and the same people on every phone", "mgr": True, "place": "server", "blocks": [
        {"t": "kv", "src": "/v1/phone-backup", "rows": [["People", "{people}"], ["No longer on a phone", "{gone}"]]},
        {"t": "button", "label": "Copy this phone's contacts now", "action": {"label": "Copy", "native": "contacts"}},
        {"t": "button", "label": "Add the people this phone misses", "action": {"label": "Add", "native": "vcard", "path": "/v1/contacts/cards?missing=1", "method": "GET"}},
        {"t": "button", "label": "Save everybody as a file", "action": {"label": "Save", "native": "save", "name": "contacts.vcf", "path": "/v1/contacts/cards", "method": "GET"}},
        {"t": "form", "title": "Search", "fields": [{"k": "q", "label": "Name or number"}], "submit": {"label": "Search", "path": "/v1/phone-backup/people", "method": "GET", "show": {"path": "rows", "title": "{name}", "sub": "{line}"}}},
        {"t": "list", "src": "/v1/phone-backup/people", "path": "rows", "title": "{name}", "sub": "{line}", "empty": "Nobody yet. Press the first button.", "row_actions": [{"label": "Put on this phone", "native": "vcard", "path": "/v1/contacts/cards?uid={uid}", "method": "GET"}]}]},
    {"id": "agenda", "title": "Calendar", "sub": "Today, the coming weeks, and what was found in your notes", "mgr": True, "place": "server", "blocks": [
        {"t": "list", "src": "/v1/agenda", "path": "lessons", "title": "{title}", "sub": "{line}", "empty": ""},
        {"t": "list", "src": "/v1/agenda", "path": "rows", "title": "{title}", "sub": "{line}", "empty": "Nothing in the next 60 days.", "row_actions": [_a("Remove", "/v1/agenda/{id}", method="DELETE", confirm="Remove {title}? A repeating event goes completely.")]},
        {"t": "list", "src": "/v1/agenda", "path": "found", "title": "{title}", "sub": "{line}", "empty": "", "row_actions": [_a("Add to the calendar", "/v1/agenda/found/{id}/take"), _a("Not this", "/v1/agenda/found/{id}/drop")]},
        {"t": "form", "title": "Add", "fields": [{"k": "title", "label": "What"}, {"k": "date", "label": "Day, like 2027-03-12"}, {"k": "from", "label": "From, like 14:30 (empty = all day)"}, {"k": "to", "label": "To"}, {"k": "place", "label": "Where"},
                                                 {"k": "repeat", "label": "Repeat: day, week, month, year (or empty)"}, {"k": "remind", "label": "Warn this many minutes before", "kind": "number"}], "submit": _a("Add", "/v1/agenda")},
        {"t": "form", "title": "Bring in another calendar", "fields": [{"k": "text", "label": "Paste the text of an .ics file"}], "submit": _a("Read it", "/v1/agenda/ics")},
        {"t": "button", "label": "Save as a calendar file (.ics)", "action": {"label": "Save", "native": "save", "path": "/v1/agenda/ics", "method": "GET"}}]},
    {"id": "kicad", "title": "KiCad boards", "sub": "Pictures, schematics and parts of your boards", "mgr": True, "place": "library", "blocks": [
        {"t": "kv", "src": "/v1/kicad", "rows": [["Found", "{line}"]]},
        {"t": "list", "src": "/v1/kicad", "path": "rows", "title": "{name}", "sub": "{line}", "empty": "No KiCad projects in the projects folder.", "open": "kicad-{id}"}]},
    {"id": "parts", "title": "Parts drawer", "sub": "Which components you have, and where", "mgr": True, "place": "library", "blocks": [
        {"t": "kv", "src": "/v1/parts", "rows": [["In the drawer", "{line}"]]},
        {"t": "form", "title": "Search", "fields": [{"k": "q", "label": "Value, size, box or LCSC number"}], "submit": {"label": "Search", "path": "/v1/parts", "method": "GET", "show": {"path": "rows", "title": "{name}", "sub": "{line}"}}},
        {"t": "form", "title": "Add a part", "fields": [{"k": "name", "label": "Value or name, like 100n or XIAO nRF52840"}, {"k": "qty", "label": "How many", "kind": "number"}, {"k": "foot", "label": "Size, like 0402"}, {"k": "place", "label": "Which box"}, {"k": "lcsc", "label": "LCSC number (optional)"}], "submit": _a("Add", "/v1/parts")},
        {"t": "form", "title": "Read an order list", "fields": [{"k": "path", "label": "A .csv on the server, like Downloads/lcsc.csv"}], "submit": _a("Read", "/v1/parts/list")},
        {"t": "list", "src": "/v1/parts", "path": "rows", "title": "{name}", "sub": "{line}", "empty": "The drawer is empty.", "row_actions": [
            _a("How many", "/v1/parts/{id}/qty", ask={"k": "value", "label": "New number, or +10 / -3", "value": "{qty}"}), _a("Box", "/v1/parts/{id}/place", ask={"k": "value", "label": "Which box", "value": "{place}"}), _a("Remove", "/v1/parts/{id}/remove", confirm="Remove {name} from the drawer?")]}]},
    {"id": "uptime", "title": "Uptime history", "sub": "How often each service was down", "mgr": True, "place": "server", "blocks": [
        {"t": "kv", "src": "/v1/uptime", "rows": [["Counting since", "{since}"], ["Worst in 30 days", "{worst}"]]},
        {"t": "list", "src": "/v1/uptime", "path": "rows", "title": "{name}", "sub": "{line}", "empty": "The first numbers come in a minute.", "open": "uptime-{name}"},
        {"t": "text", "text": "Paused means stopped on purpose (a game was running, or memory was short). That does not count as down."}]},
    {"id": "catalogue", "title": "App catalogue", "sub": "Install a new server app with one tap", "mgr": True, "place": "server", "blocks": [
        {"t": "kv", "src": "/v1/catalogue", "rows": [["Room", "{room}"], ["Problem", "{error}"]]},
        {"t": "list", "src": "/v1/catalogue", "path": "here", "title": "{name}", "sub": "{line}\n{first}\n{said}", "empty": "", "row_actions": [
            {"label": "Open", "native": "web", "port": "{port}", "title": "{name}"}, _a("Start", "/v1/catalogue/{id}/start"), _a("Stop", "/v1/catalogue/{id}/stop"), _a("Remove, keep its data", "/v1/catalogue/{id}/remove", confirm="Remove {name}? Its data stays."),
            _a("Remove with its data", "/v1/catalogue/{id}/erase", confirm="Remove {name} AND everything you put in it? This cannot be undone.")]},
        {"t": "list", "src": "/v1/catalogue", "path": "more", "title": "{name}", "sub": "{line}", "row_actions": [_a("Install", "/v1/catalogue/{id}/install", confirm="Install {name}? It downloads about {size} GB.")]},
        {"t": "text", "text": "Apps from here can only be reached through the Homelab app, not from the network."}]},
    {"id": "canary", "title": "Tamper alarm", "sub": "Bait files that tell when something changes your files", "mgr": True, "place": "server", "blocks": [
        {"t": "kv", "src": "/v1/canary", "rows": [["Alarm", "{on}"], ["Open alarms", "{open}"], ["Bait files", "{files}"], ["Last look", "{checked}"]]},
        {"t": "list", "src": "/v1/canary", "path": "alarms", "title": "{title}", "sub": "{line}", "empty": "Nothing touched them."},
        {"t": "button", "label": "I looked, it was nothing", "action": _a("Close", "/v1/canary/fine", confirm="Close the alarm and put new bait files?")},
        {"t": "button", "label": "Turn on", "action": _a("On", "/v1/canary/on")}, {"t": "button", "label": "Turn off", "action": _a("Off", "/v1/canary/off", confirm="Turn the alarm off and remove the bait files?")},
        {"t": "text", "text": "Two hidden files are in each of these folders. Nothing should ever open or change them. Please leave them alone."},
        {"t": "list", "src": "/v1/canary", "path": "folders", "title": "{title}", "sub": "", "empty": ""}]},
    {"id": "versions", "title": "Older versions", "sub": "How a file was yesterday or last month", "mgr": True, "place": "library", "blocks": [
        {"t": "kv", "src": "/v1/versions", "rows": [["State", "{state}"], ["Files", "{files}"], ["Versions", "{versions}"], ["Space used", "{used}"], ["Looks at", "{where}"]]},
        {"t": "form", "title": "Find a file", "fields": [{"k": "q", "label": "Part of its name"}], "submit": {"label": "Search", "path": "/v1/versions", "method": "GET", "show": {"path": "rows", "title": "{name}", "sub": "{line}", "open": "version-{id}"}}},
        {"t": "list", "src": "/v1/versions", "path": "rows", "title": "{name}", "sub": "{line}", "empty": "No file has an older version yet. It is looked at every hour.", "open": "version-{id}"},
        {"t": "text", "text": "Everything is kept for 2 days, then one version a day for a month and one a week for half a year. Photos, films and music are not included."}]},
    {"id": "spare", "title": "Spare server", "sub": "A second computer with a copy, ready to take over", "mgr": True, "place": "server", "blocks": [
        {"t": "kv", "src": "/v1/spare", "rows": [["", "{role}"], ["State", "{state}"], ["Last copy", "{last}"], ["", "{line}"]]},
        {"t": "text", "text": "Set it up: install Homelab on the other computer (tools/install-everything.sh). Here, in a terminal: agent.py spare-offer. It prints one line; run that line on the other computer. From then on it copies by itself every 30 minutes."},
        {"t": "text", "text": "If this computer breaks: on the spare, run agent.py spare-take. Your phones keep working without pairing again. It never takes over by itself."},
        {"t": "button", "label": "Stop the spare", "action": _a("Stop", "/v1/spare/close", confirm="The spare can no longer copy this server. Go on?")}]},
]
panels.EXTRA_SOURCES.append(lambda: PANELS)
for _f in (anilist.alerts, canary.alerts, spare_server.alerts):
    ALERT_SOURCES.append(_f)
