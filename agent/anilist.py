"""AniList (2026-12-20, owner's picks 3 and 4).

Progress: what is read here and watched in Jellyfin goes to the owner's AniList list. It only ever moves a number up, never down, never
removes anything and never changes a score. The owner makes an AniList "client" once and pastes the key here; it stays in anilist.json
(readable by the agent only) and is never shown again.
Authors: works without an account. Once a day it looks at what each followed author started and tells about a new one."""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable

import jsonfile
from server_config import CONFIG_PATH

STATE = CONFIG_PATH.parent / "anilist.json"
API = "https://graphql.anilist.co"
_lock = threading.RLock()


class Gone(ValueError):
    """AniList no longer has that title or person."""


def state() -> dict[str, Any]:
    d = jsonfile.load(STATE, {}) or {}
    for k, v in (("client", ""), ("token", ""), ("user", ""), ("on", True), ("ids", {}), ("sent", {}), ("authors", {}), ("news", []), ("last", 0), ("error", ""), ("log", [])):
        d.setdefault(k, v)
    return d


def _change(fn: Callable[[dict[str, Any]], Any]) -> Any:  # noqa: ANN401
    with _lock:
        d = state()
        out = fn(d)
        jsonfile.save(STATE, d)
        return out


def ask(query: str, variables: dict[str, Any], token: str = "") -> dict[str, Any]:
    body = json.dumps({"query": query, "variables": variables}).encode()
    head = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "homelab-agent"}
    if token:
        head["Authorization"] = "Bearer " + token
    for turn in range(2):
        try:
            with urllib.request.urlopen(urllib.request.Request(API, data=body, headers=head), timeout=25) as r:  # noqa: S310 - fixed https address
                return json.loads(r.read(4 << 20))["data"]
        except urllib.error.HTTPError as e:
            if e.code == 429 and not turn:
                time.sleep(min(60, int(e.headers.get("Retry-After") or 30)))
                continue
            if e.code in (400, 401) and token:
                raise ValueError("AniList refused the key. Make a new one and paste it again.") from None
            if e.code == 404:
                raise Gone("AniList does not have that any more") from None
            raise ValueError(f"AniList answered {e.code}") from None
    raise ValueError("AniList is busy")


# ------------------------------------------------------------------ the account
def set_client(client: str) -> dict[str, Any]:
    if not re.fullmatch(r"\d{1,10}", client.strip()):
        raise ValueError("The client ID is a number.")
    _change(lambda d: d.update(client=client.strip()))
    return {"message": "Saved. Now press Get the key."}


def set_token(token: str) -> dict[str, Any]:
    token = token.strip()
    if len(token) < 40:
        raise ValueError("That is not the whole key.")
    who = ask("query{Viewer{id name}}", {}, token)["Viewer"]
    _change(lambda d: d.update(token=token, user=who["name"], error=""))
    return {"message": f"Connected as {who['name']}."}


def forget() -> dict[str, Any]:
    _change(lambda d: d.update(token="", user="", sent={}))
    return {"message": "Disconnected. Nothing on AniList was changed."}


# ------------------------------------------------------------------ progress
def _key(s: str) -> str:
    return re.sub(r"[\W_]+", "", str(s or "").lower())


def match(names: list[str], kind: str, get: Any = None) -> int:  # noqa: ANN401
    """The AniList id of a title, only when one of its names is exactly the same; 0 = not sure, so nothing is sent."""
    get = get or ask
    want = {_key(n) for n in names if _key(n)}
    for n in [n for n in names if n][:3]:
        rows = get("query($s:String,$t:MediaType){Page(perPage:8){media(search:$s,type:$t){id format synonyms title{romaji english native}}}}", {"s": n, "t": kind})["Page"]["media"]
        hits = [m for m in rows if m.get("format") != "NOVEL" and want & {_key(x) for x in [*(m["title"] or {}).values(), *(m.get("synonyms") or [])]}]
        if hits:
            return int(hits[0]["id"])
    return 0


def push(reads: list[dict[str, Any]], get: Any = None, most: int = 40) -> dict[str, Any]:  # noqa: ANN401
    """reads: [{key, kind MANGA|ANIME, names, n}]. Sends only what went up since last time."""
    get = get or ask
    d = state()
    if not d["token"] or not d["on"]:
        return {"line": "off"}
    sent = unknown = 0
    for r in reads:
        n = int(r["n"])
        if n <= 0 or d["sent"].get(r["key"], 0) >= n:
            continue
        if sent + unknown >= most:
            break
        hit = d["ids"].get(r["key"])
        if hit is None or (hit["id"] == 0 and time.time() - hit["at"] > 14 * 86400):
            hit = {"id": match(r["names"], r["kind"], get), "at": int(time.time())}
            _change(lambda s, k=r["key"], h=hit: s["ids"].update({k: h}))
            time.sleep(0 if get is not ask else 0.8)
        if not hit["id"]:
            unknown += 1
            continue
        try:
            now = get("query($i:Int){Media(id:$i){chapters episodes mediaListEntry{progress status}}}", {"i": hit["id"]}, d["token"])["Media"]
        except Gone:        # one merged or deleted title must not stop all the others; it is searched again in two weeks
            _change(lambda s, k=r["key"]: s["ids"].update({k: {"id": 0, "at": int(time.time())}}))
            unknown += 1
            continue
        have = now.get("mediaListEntry") or {}
        total = now.get("chapters" if r["kind"] == "MANGA" else "episodes") or 0
        n_ok = min(n, total) if total else n
        if int(have.get("progress") or 0) < n_ok:
            status = "COMPLETED" if total and n_ok >= total else have.get("status") if have.get("status") in ("REPEATING", "CURRENT") else "CURRENT"
            get("mutation($i:Int,$p:Int,$s:MediaListStatus){SaveMediaListEntry(mediaId:$i,progress:$p,status:$s){id}}", {"i": hit["id"], "p": n_ok, "s": status}, d["token"])
            sent += 1
            _change(lambda s, r=r, n=n_ok: s.update(log=[{"name": r["names"][0], "line": f"{'chapter' if r['kind'] == 'MANGA' else 'episode'} {n}", "at": int(time.time())}, *s["log"]][:30]))
        _change(lambda s, k=r["key"], n=n: s["sent"].update({k: n}))
        time.sleep(0 if get is not ask else 0.8)
    _change(lambda s: s.update(last=int(time.time()), error=""))
    return {"line": f"{sent} sent, {unknown} not found on AniList"}


# ------------------------------------------------------------------ authors
_STAFF = "id name{full} staffMedia(perPage:25,sort:START_DATE_DESC){nodes{id type format siteUrl title{romaji english} startDate{year month}}}"


def find_author(name: str, get: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
    if len(name.strip()) < 2:
        raise ValueError("Type a name.")
    rows = (get or ask)("query($s:String){Page(perPage:10){staff(search:$s){%s}}}" % _STAFF, {"s": name.strip()})["Page"]["staff"]
    return [{"id": s["id"], "name": s["name"]["full"], "line": ", ".join(dict.fromkeys(_title(m) for m in s["staffMedia"]["nodes"][:4])) or "no works listed"} for s in rows]


def _title(m: dict[str, Any]) -> str:
    return m["title"].get("english") or m["title"].get("romaji") or ""


def follow(aid: int, get: Any = None) -> dict[str, Any]:  # noqa: ANN401
    s = (get or ask)("query($i:Int){Staff(id:$i){%s}}" % _STAFF, {"i": int(aid)})["Staff"]
    _change(lambda d: d["authors"].update({str(aid): {"name": s["name"]["full"], "seen": [m["id"] for m in s["staffMedia"]["nodes"]], "at": int(time.time())}}))
    return {"message": f"Following {s['name']['full']}. You get an alert when a new work appears."}


def unfollow(aid: str) -> dict[str, Any]:
    _change(lambda d: d["authors"].pop(str(aid), None))
    return {"message": "No longer followed."}


def check_authors(get: Any = None) -> dict[str, Any]:  # noqa: ANN401
    new = 0
    for aid, a in list(state()["authors"].items()):
        try:
            s = (get or ask)("query($i:Int){Staff(id:$i){%s}}" % _STAFF, {"i": int(aid)})["Staff"]
        except Gone:
            continue
        fresh = [m for m in s["staffMedia"]["nodes"] if m["id"] not in a["seen"]]

        def put(d: dict[str, Any], aid: str = aid, fresh: list[dict[str, Any]] = fresh) -> None:
            if aid in d["authors"]:
                d["authors"][aid]["seen"] += [m["id"] for m in fresh]
                d["news"] = [*[{"id": m["id"], "author": d["authors"][aid]["name"], "title": _title(m), "kind": (m.get("format") or m.get("type") or "").replace("_", " ").lower(),
                                "url": m.get("siteUrl") or "", "at": int(time.time())} for m in fresh], *d["news"]][:60]
        if fresh:
            _change(put)
            new += len(fresh)
        time.sleep(0 if get else 0.8)
    return {"line": f"{new} new"}


def alerts() -> list[dict[str, str]]:
    d = state()
    out = [{"id": f"author:{n['id']}", "x": f"New from {n['author']}: {n['title']} ({n['kind']})"} for n in d["news"] if time.time() - n["at"] < 5 * 86400][:5]
    if d["error"]:
        out.append({"id": "anilist:key", "x": "AniList: " + d["error"]})
    return out


def page() -> dict[str, Any]:
    d = state()
    ago = time.strftime("%d %b %H:%M", time.localtime(d["last"])) if d["last"] else "not yet"
    return {"user": d["user"] or "not connected", "on": "on" if d["on"] else "off", "last": ago, "error": d["error"] or "none", "log": d["log"],
            "steps": [{"login": f"https://anilist.co/api/v2/oauth/authorize?client_id={d['client']}&response_type=token"}] if d["client"] else [],
            "unknown": sum(1 for h in d["ids"].values() if not h["id"]),
            "authors": [{"id": k, "name": a["name"], "line": f"{len(a['seen'])} works known"} for k, a in sorted(d["authors"].items(), key=lambda x: x[1]["name"].lower())],
            "news": [{**n, "line": f"{n['author']} · {n['kind']}"} for n in d["news"]]}
