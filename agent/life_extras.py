"""More pure cores for the everyday tasks (tests: test_life_extras.py).

H8  parse_epic_free      Epic's free-games promotions JSON -> this week's / upcoming free games
I7  savepoint            one "real-life save game": the state to restore a day's context from
H2  parts_search         find a drawer/part in the inventory by words
F3  nikon_plan           what to do about the camera's Wi-Fi: connect / sync / disconnect / nothing
F3  new_files            files on the camera not yet synced (name + size + date index)
"""

from __future__ import annotations

import calendar
import re
import time
from typing import Any


# ---------------------------------------------------------------- H8
def parse_epic_free(data: dict[str, Any], now: float | None = None) -> list[dict[str, Any]]:
    """Games that cost 0 now (`free_now`) or will (`upcoming`) according to promotionalOffers / upcomingPromotionalOffers."""
    now = time.time() if now is None else now
    out: list[dict[str, Any]] = []
    elements = (((data.get("data") or {}).get("Catalog") or {}).get("searchStore") or {}).get("elements") or []

    def ts(s: str) -> float:
        try:
            return float(calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")))
        except ValueError:
            return 0.0

    for g in elements:
        promos = g.get("promotions") or {}
        for kind, key in (("free_now", "promotionalOffers"), ("upcoming", "upcomingPromotionalOffers")):
            for block in promos.get(key) or []:
                for o in block.get("promotionalOffers") or []:
                    if (o.get("discountSetting") or {}).get("discountPercentage") != 0:
                        continue
                    start, end = ts(str(o.get("startDate") or "")), ts(str(o.get("endDate") or ""))
                    if kind == "free_now" and not (start <= now <= end or not start):
                        continue
                    slug = g.get("productSlug") or ((g.get("offerMappings") or [{}])[0] or {}).get("pageSlug")
                    out.append({"title": str(g.get("title") or ""), "kind": kind, "start": int(start), "end": int(end),
                                "url": f"https://store.epicgames.com/p/{slug}" if slug else "https://store.epicgames.com/free-games"})
    seen: set[tuple[str, str]] = set()
    uniq = [r for r in out if not ((r["title"], r["kind"]) in seen or seen.add((r["title"], r["kind"])))]
    return sorted(uniq, key=lambda r: (r["kind"] != "free_now", r["start"]))


# ---------------------------------------------------------------- I7
def savepoint(label: str, sensors: dict[str, Any], todos: list[dict[str, Any]], resume: list[str], screens: list[str], now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    return {"id": f"{int(now)}", "label": (label or time.strftime("%a %H:%M", time.localtime(now)))[:60], "at": int(now),
            "place": str(sensors.get("place") or ""), "open_todos": [t.get("task") for t in todos if not t.get("done")][:10],
            "was_watching": resume[:3], "screens": screens[:3]}


# ---------------------------------------------------------------- H2
def parts_search(parts: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    words = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if w]
    scored = []
    for p in parts:
        hay = " ".join(str(p.get(k, "")) for k in ("name", "value", "package", "location", "note", "tags")).lower()
        score = sum(1 for w in words if w in hay)
        if score and score == len(words):
            scored.append((score + (1 if words and words[0] in str(p.get("name", "")).lower() else 0), p))
    return [p for _, p in sorted(scored, key=lambda sp: -sp[0])]


# ---------------------------------------------------------------- F3
def nikon_plan(ssids: list[str], camera_ssid: str, connected_ssid: str, syncing: bool, pending: int) -> str:
    """-> connect | sync | disconnect | idle. The Wi-Fi card only ever joins the camera; Ethernet stays the default route."""
    if not camera_ssid:
        return "idle"
    on_camera = connected_ssid == camera_ssid
    if on_camera:
        return "sync" if pending > 0 and not syncing else "disconnect" if not syncing else "sync"
    return "connect" if camera_ssid in ssids else "idle"


def new_files(camera: list[dict[str, Any]], done: set[str]) -> list[dict[str, Any]]:
    """camera: [{name, size, date}] -> those whose name|size|date key is not in `done`, oldest first."""
    key = lambda f: f"{f['name']}|{f['size']}|{f['date']}"  # noqa: E731
    return sorted((f for f in camera if key(f) not in done), key=lambda f: (f["date"], f["name"]))


def parse_nmcli_wifi(text: str) -> list[str]:
    """`nmcli -t -f SSID dev wifi list` -> unique SSIDs."""
    return sorted({ln.strip() for ln in text.splitlines() if ln.strip()})


# ---------------------------------------------------------------- Steam (H7/H8): free right now, and a game's price
def parse_steam_free(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Items of Steam's featuredcategories answer that cost nothing right now (a 100 % discount: free to keep or free weekend promotion)."""
    out = []
    for it in ((data.get("specials") or {}).get("items") or []):
        if int(it.get("discount_percent") or 0) >= 100 or (it.get("final_price") == 0 and it.get("original_price")):
            out.append({"store": "steam", "kind": "free_now", "title": str(it.get("name") or ""), "app": int(it.get("id") or 0), "was": round(int(it.get("original_price") or 0) / 100, 2),
                        "url": f"https://store.steampowered.com/app/{int(it.get('id') or 0)}", "until": int(it.get("discount_expiration") or 0)})
    return [r for r in out if r["title"] and r["app"]]


def parse_steam_search(data: dict[str, Any], name: str) -> int:
    """The app id of the best store-search hit for `name` (exact title first, else the first hit), 0 when none."""
    items = data.get("items") or []
    low = name.strip().lower()
    for it in items:
        if str(it.get("name") or "").strip().lower() == low:
            return int(it.get("id") or 0)
    return int(items[0].get("id") or 0) if items else 0


def parse_steam_price(data: dict[str, Any], app: int) -> float | None:
    """Price in the store's currency from an appdetails answer (None for free / unreleased / unknown)."""
    block = data.get(str(app)) or {}
    po = (block.get("data") or {}).get("price_overview") if block.get("success") else None
    return round(int(po["final"]) / 100, 2) if po and "final" in po else None
