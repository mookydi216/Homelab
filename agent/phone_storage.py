"""The owner's phones as external storage for the server (owner request 2026-12-13).

Owner: "Make the server use the phone like an external storage unit and see the downloaded anime and/or manga, and look
for new chapters or episodes." Each phone reports what it keeps (POST /v1/phone/inventory, sent by the app's keep-on-phone
pass); the server remembers it per device and shows it as a storage unit (GET /v1/phone/storage): free/total space and
every series with how many episodes / chapters / books are on that phone. New chapters and episodes keep coming through
the normal followers (Sonarr, manga.check_new) and the relay hands them to the phone (anime_relay, manga.relay_done).
"""

from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path
from typing import Any

import jsonfile

DIR = Path(os.environ.get("HOMELAB_PHONE_STORAGE", Path(__file__).resolve().parent / "phone-storage"))
_lock = threading.Lock()
KINDS = {"jf": "episodes", "movies": "films", "manga": "chapters", "books": "books", "audiobook": "audiobooks"}


def _file(device: str) -> Path:
    return DIR / ((re.sub(r"[^A-Za-z0-9_-]", "", device)[:48] or "phone") + ".json")


def save(device: str, name: str, free: int, total: int, items: list[dict[str, Any]]) -> dict[str, Any]:
    rows = []
    for it in items[:20000]:
        if not isinstance(it, dict):
            continue
        rows.append({"kind": str(it.get("kind") or "")[:16], "id": str(it.get("id") or "")[:200],
                     "title": str(it.get("title") or "")[:300], "series": str(it.get("series") or "")[:200],
                     "size": int(it.get("size") or 0)})
    d = {"device": device, "name": name[:80], "free": int(free or 0), "total": int(total or 0),
         "at": int(time.time()), "items": rows}
    with _lock:
        DIR.mkdir(parents=True, exist_ok=True)
        jsonfile.save(_file(device), d)
    return summary(d)


def series_of(row: dict[str, Any]) -> str:
    """An episode is kept as "Series · Episode"; a chapter or book carries its series/folder."""
    if row.get("series"):
        return str(row["series"])
    return str(row.get("title") or "").split(" · ")[0].strip() or "Other"


def summary(d: dict[str, Any]) -> dict[str, Any]:
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    counts: dict[str, int] = {}
    used = 0
    for r in d.get("items") or []:
        what = KINDS.get(r.get("kind"), "files")
        counts[what] = counts.get(what, 0) + 1
        used += int(r.get("size") or 0)
        key = (what, series_of(r))
        g = groups.setdefault(key, {"kind": what, "title": key[1], "n": 0, "bytes": 0})
        g["n"] += 1
        g["bytes"] += int(r.get("size") or 0)
    return {"device": d.get("device"), "name": d.get("name"), "free": d.get("free", 0), "total": d.get("total", 0),
            "used_by_homelab": used, "at": d.get("at", 0), "counts": counts,
            "series": sorted(groups.values(), key=lambda g: (g["kind"], g["title"].lower()))}


def all_devices() -> list[dict[str, Any]]:
    out = []
    if DIR.is_dir():
        for f in sorted(DIR.glob("*.json")):
            d = jsonfile.load(f, None)
            if isinstance(d, dict):
                out.append(summary(d))
    return out


def held_titles() -> set[str]:
    """Series names (lower case) that some phone holds - for "on your phone" marks on the server's lists."""
    return {g["title"].lower() for dev in all_devices() for g in dev["series"]}


_HELD: dict[str, Any] = {"key": None, "ids": set(), "by_series": {}}


def _norm(t: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(t or "").lower()).strip()


def chapter_num(name: Any) -> str:
    """"Ch 43.6 - Special.cbz" / "Ch 12 · Title" -> "43.6" / "12" ("" when there is none)."""
    m = re.search(r"\bch(?:apter)?\.?\s*(\d+(?:\.\d+)?)", str(name or ""), re.I)
    return m.group(1) if m else ""


def held_manga() -> tuple[set[str], dict[str, set[str]]]:
    """2026-12-14: every manga chapter some phone holds - the chapter ids (the server's library iids, so a chapter whose
    series name the phone lost still counts) and chapter numbers per normalized series name. Cached by file mtimes."""
    files = sorted(DIR.glob("*.json")) if DIR.is_dir() else []
    key = tuple((f.name, f.stat().st_mtime) for f in files)
    if key != _HELD["key"]:
        ids: set[str] = set()
        by: dict[str, set[str]] = {}
        for f in files:
            d = jsonfile.load(f, None)
            for r in (d or {}).get("items") or [] if isinstance(d, dict) else []:
                if r.get("kind") != "manga":
                    continue
                if r.get("id"):
                    ids.add(str(r["id"]))
                n = chapter_num(r.get("title"))
                if r.get("series") and n:
                    by.setdefault(_norm(r["series"]), set()).add(n)
        _HELD.update(key=key, ids=ids, by_series=by)
    return _HELD["ids"], _HELD["by_series"]


# ------------------------------------------------------------------ "use the phone as storage" for everything (2026-12-13)
# Owner: "make use-phone-as-storage a setting in manga, anime and server, not just a per-manga thing". With a kind switched
# on, every series of that kind is on relay (anime = Sonarr series tagged "anime"; manga = every followed series); the
# per-series switches still work on their own. Same safety checks either way (anime_relay.check, manga.relay_done).
RELAY = Path(os.environ.get("HOMELAB_PHONE_RELAY", Path(__file__).resolve().parent / "phone-relay.json"))


def relay_settings() -> dict[str, bool]:
    d = jsonfile.load(RELAY, {})
    d = d if isinstance(d, dict) else {}
    return {"anime": bool(d.get("anime")), "manga": bool(d.get("manga"))}


def relay_all(kind: str) -> bool:
    return relay_settings().get(kind, False)


def set_relay_settings(**kinds: bool) -> dict[str, bool]:
    with _lock:
        d = relay_settings()
        for k, v in kinds.items():
            if k in d and v is not None:
                d[k] = bool(v)
        jsonfile.save(RELAY, d)
        return d
