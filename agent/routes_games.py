"""Modern PC games (Questarr-style section) + RomM-backed retro ROM management view.

This extends existing systems:
- RomM: optional external ROM manager UI/API (configured as integration kind `romm`).
- RetroArr-style search: uses Prowlarr indexer search categories (console/retro) and existing qBittorrent.
- Questarr-style modern games: local catalog/state; download-to-PC uses existing gaming PC helper file write
  by dropping a .torrent/magnet link into a configured PC downloads folder is NOT assumed; instead we provide
  queue links and a PC-side "send to qBittorrent/Downloads" action via existing /v1/torrents endpoints.
- Save sync: reuses existing retro save slots and game_save_bridge slots (pc/<game>).
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request

import arr as arr_mod
import background
import game_transfer
import jsonfile
import romm as romm_mod
import romm_sync as romm_sync_mod
import routes_gamingpc
import torrents as torrents_mod
from integrations import short_error
from server_app import CFG, CONFIG_PATH, app, auth, game_store, manager_auth, retro_library
from smart import integrations


def _romm_local(url: str) -> str:
    """RomM runs on this machine. 2026-12-07: the saved address had the home LAN IP (192.168.1.150), which is wrong as soon
    as the server joins another Wi-Fi (phone hotspot); talk to it on 127.0.0.1 with the same port instead."""
    u = urllib.parse.urlsplit(url)
    if u.hostname and (u.hostname.startswith(("192.168.", "10.", "172.")) or u.hostname == "localhost"):
        return urllib.parse.urlunsplit((u.scheme, f"127.0.0.1:{u.port or 80}", u.path, u.query, u.fragment))
    return url


def _romm() -> romm_mod.Romm:
    cfg = integrations.get("romm")
    if not cfg or not str(cfg.get("url") or "").strip():
        raise HTTPException(404, "RomM not configured")
    return romm_mod.Romm(_romm_local(str(cfg.get("url") or "")), str(cfg.get("user") or ""), str(cfg.get("password") or ""),
                         str(cfg.get("token") or ""), str(cfg.get("api_key") or ""))


@app.get("/v1/games/status", dependencies=[Depends(auth)])
async def games_status() -> Any:
    romm_cfg = integrations.get("romm") or {}
    prowlarr = integrations.get("prowlarr") or {}
    return {
        "romm": {"connected": bool(romm_cfg.get("url")), "url": str(romm_cfg.get("url") or "")},
        "prowlarr": {"connected": bool(prowlarr.get("url"))},
        "pc_games": {"count": len(game_store.list())},
    }


# ---------------- RomM (retro library manager) ----------------

@app.get("/v1/games/romm/status", dependencies=[Depends(auth)])
async def romm_status() -> Any:
    try:
        return await asyncio.to_thread(_romm().heartbeat)
    except HTTPException:
        return {"connected": False, "ok": False}
    except Exception as e:  # noqa: BLE001
        return {"connected": True, "ok": False, "error": short_error(e)}


@app.get("/v1/games/romm/platforms", dependencies=[Depends(auth)])
async def romm_platforms() -> Any:
    try:
        rows = await asyncio.to_thread(_romm().platforms)
        return {"platforms": rows}
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "RomM: " + short_error(e)) from None


@app.get("/v1/games/romm/roms", dependencies=[Depends(auth)])
async def romm_roms(platform_id: str = "", q: str = "", limit: int = 60, offset: int = 0) -> Any:
    try:
        return await asyncio.to_thread(_romm().roms, platform_id or None, q, max(1, min(limit, 200)), max(0, offset))
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "RomM: " + short_error(e)) from None


@app.get("/v1/games/romm/rom/{rom_id}", dependencies=[Depends(auth)])
async def romm_rom(rom_id: str) -> Any:
    try:
        return await asyncio.to_thread(_romm().rom, rom_id)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "RomM: " + short_error(e)) from None


# ---------------- RetroArr-style retro game search (Prowlarr) ----------------

@app.get("/v1/games/retro/search", dependencies=[Depends(manager_auth)])
async def retro_game_search(q: str, limit: int = 30) -> Any:
    cfg = integrations.get("prowlarr")
    if not cfg:
        raise HTTPException(404, "Prowlarr not configured")
    client = arr_mod.Arr("prowlarr", cfg["url"], cfg["api_key"])
    try:
        # 1000=Console, 4000=PC, 4050=PC/Games; include 1000 for retro. Also 7000 books etc not needed.
        rows = await asyncio.to_thread(client.prowlarr_search, q, limit, [1000, 4000, 4050])
        return {"items": rows, "q": q}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "Prowlarr: " + short_error(e)) from None


# ---------------- Questarr-style modern PC games catalog ----------------

def _qbit(cfg: dict[str, Any]) -> torrents_mod.Qbit:
    return torrents_mod.Qbit(cfg["url"], cfg.get("user", ""), cfg.get("password", ""))


def _norm_words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", str(text or "").lower()) if len(w) > 1 and w not in {"the", "of", "and", "edition", "repack", "v1"}}


def _games_dir() -> Path:
    return Path(str((CFG.get("downloads") or {}).get("games_dir") or "~/Games/PC")).expanduser()


def _mark_finished(items: list[dict[str, Any]], rows: list[dict[str, Any]]) -> None:
    """2026-12-17 (owner: "already downloaded games still show downloading"): nothing moved a game past "downloading"
    once its torrent finished and the sorter put it in ~/Games/PC. A game whose torrent is complete, or whose folder is
    in the games folder while no unfinished torrent matches it, becomes "ready" (Ready for the PC) and stays so."""
    try:
        folders = [d for d in _games_dir().iterdir() if d.is_dir()]
    except OSError:
        folders = []
    for it in items:
        if it.get("status") != "downloading":
            continue
        want = _norm_words(it.get("title"))
        if not want:
            continue
        def score(name: str) -> float:
            return len(want & _norm_words(name)) / max(1, len(want))
        tors = [t for t in rows if score(str(t.get("name"))) >= 0.6]
        busy = any(float(t.get("progress") or 0) < 1 for t in tors)
        done = bool(tors) and not busy
        folder = max(folders, key=lambda d: score(d.name), default=None)
        if folder is not None and score(folder.name) < 0.6:
            folder = None
        if done or (folder is not None and not busy):
            extra = {"path": str(folder)} if folder is not None else {}
            try:
                game_store.upsert(str(it.get("title") or ""), id=it.get("id"), status="ready", **extra)
                it.update(status="ready", **extra)
                it.pop("progress", None)
            except Exception:  # noqa: BLE001 - the badge just stays until the next look
                pass


def _with_progress(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """2026-12-07 (owner: "show download progress for this and everything else"): a game marked downloading gets the
    percent, speed and time left of its torrent (category pc-games, matched by the words of the title)."""
    if not any(i.get("status") == "downloading" for i in items):
        return items
    rows: list[dict[str, Any]] = []
    try:
        cfg = integrations.get("qbittorrent") or {}
        if cfg.get("url"):
            rows = _qbit(cfg).torrents("", "pc-games") or []
    except Exception:  # noqa: BLE001 - qBittorrent off: the tiles keep the plain "Downloading" badge
        rows = []
    _mark_finished(items, rows)
    for it in items:
        if it.get("status") != "downloading":
            continue
        want = _norm_words(it.get("title"))
        best, score = None, 0.0
        for t in rows:
            have = _norm_words(t.get("name"))
            sc = len(want & have) / max(1, len(want))
            if sc > score:
                best, score = t, sc
        if best is not None and score >= 0.6:
            it.update(progress=float(best.get("progress") or 0), dl_state=best.get("state"),
                      dlspeed=best.get("dlspeed"), eta=best.get("eta"), size=best.get("size"))
    return items


def _with_portmaster(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """portmaster=True when the game's files are in place for the consoles (owner: a "Ready for PortMaster" tag)."""
    import pc_ports
    from routes_retro import _pc_paths
    ready = pc_ports.ready_games(*_pc_paths())
    if ready:
        names = {pc_ports.norm(n) for n in ready}
        for it in items:
            folder = Path(str(it.get("path") or "")).name
            it["portmaster"] = folder in ready or pc_ports.norm(str(it.get("title") or "")) in names
    return items


@app.get("/v1/games/pc", dependencies=[Depends(auth)])
async def pc_games_list() -> Any:
    return {"items": await asyncio.to_thread(lambda: _with_portmaster(_with_progress(game_store.list())))}


@app.post("/v1/games/pc", dependencies=[Depends(manager_auth)])
async def pc_games_upsert(request: Request) -> Any:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "bad body")
    title = str(body.get("title") or "").strip()
    if not title and not body.get("id"):
        raise HTTPException(400, "title required")
    row = game_store.upsert(title or str(body.get("id")), **{k: v for k, v in body.items() if k != "title"})
    return {"ok": True, "item": row}


@app.post("/v1/games/pc/{gid}/status", dependencies=[Depends(manager_auth)])
async def pc_games_status_set(gid: str, request: Request) -> Any:
    body = await request.json()
    status = str((body or {}).get("status") or "").strip().lower()
    if status not in ("wanted", "downloading", "ready", "installed", "ignored"):
        raise HTTPException(400, "bad status")
    try:
        row = game_store.mark(gid, status, **{k: v for k, v in (body or {}).items() if k not in ("status",)})
    except KeyError:
        raise HTTPException(404, "not found") from None
    return {"ok": True, "item": row}

@app.post("/v1/games/pc/{gid}/download-to-pc", dependencies=[Depends(manager_auth)])
async def pc_game_download_to_pc(gid: str, request: Request) -> Any:
    """Mark as ready for PC download/pickup. Actual transfer uses existing file/torrent flows; this records intent and target."""
    body = await request.json()
    item = game_store.get(gid)
    if not item:
        raise HTTPException(404, "not found")
    target = str((body or {}).get("target") or "gaming-pc").strip() or "gaming-pc"
    path = str((body or {}).get("path") or "").strip()
    row = game_store.mark(gid, "ready", target=target, target_path=path, download_requested_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    return {"ok": True, "item": row, "note": "Marked ready for PC. Use existing Files/Torrents/Gaming PC flows to transfer the installer/files to the target PC."}


@app.get("/v1/games/saves/pc", dependencies=[Depends(auth)])
async def pc_game_saves() -> Any:
    """Expose PC game save slots visible to Homelab (from retro saves root under games/pc)."""
    root = retro_library.root / "saves" / "games"
    rows = []
    if root.exists():
        for p in sorted(root.glob("*/*")):
            if p.is_file():
                rows.append({"slot": str(p.relative_to(retro_library.root / "saves")).replace("\\", "/"), "size": p.stat().st_size, "mtime": int(p.stat().st_mtime)})
    return {"items": rows[:500], "root": str(root)}


@app.get("/v1/games/downloads", dependencies=[Depends(auth)])
async def game_downloads(kind: str = "retro") -> Any:
    """List qBittorrent items for game categories (retro-games / pc-games)."""
    cfg = integrations.get("qbittorrent")
    if not cfg:
        return {"items": [], "connected": False}
    cat = "pc-games" if kind == "pc" else "retro-games"
    try:
        rows = await asyncio.to_thread(_qbit(cfg).torrents, "", cat)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "qBittorrent: " + short_error(e)) from None
    items = []
    for t in rows or []:
        if not isinstance(t, dict):
            continue
        items.append({
            "hash": t.get("hash"), "name": t.get("name"), "state": t.get("state"), "progress": t.get("progress"),
            "size": t.get("size"), "dlspeed": t.get("dlspeed"), "eta": t.get("eta"), "category": t.get("category"),
            "content_path": t.get("content_path"), "save_path": t.get("save_path"),
        })
    return {"items": items, "connected": True, "category": cat}


# ---- 2026-12-06 (owner: "make the ROM game sync go through RomM", "play retro games through the web UI with RomM")
# RomM and the handhelds share ONE ROM folder (tools/services/romm mounts ~/Games/Retro), so ROMs are never copied;
# romm_sync.py bridges SAVES both ways every 10 minutes. `/v1/games/romm/play/{id}` gives RomM's in-browser player.
_SYNC_STATE = CONFIG_PATH.parent / "romm-sync.json"
_sync_lock = threading.Lock()


def _sync_once() -> dict[str, Any]:
    with _sync_lock:
        return romm_sync_mod.RommSync(_romm(), retro_library, _SYNC_STATE).run()


def _sync_loop() -> None:
    time.sleep(120)
    while True:
        try:
            if (integrations.get("romm") or {}).get("url"):
                _sync_once()
        except Exception:  # noqa: BLE001 - RomM off or not set up: try again next round
            pass
        time.sleep(600)


background.start(_sync_loop, "romm-sync")


@app.get("/v1/games/romm/sync", dependencies=[Depends(auth)])
async def romm_sync_status() -> Any:
    st = jsonfile.load(_SYNC_STATE, {}) or {}
    return {k: v for k, v in st.items() if k != "seen"} | {"slots": len(st.get("seen") or {})}


@app.post("/v1/games/romm/sync", dependencies=[Depends(manager_auth)])
async def romm_sync_now() -> Any:
    try:
        return await asyncio.to_thread(_sync_once)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "RomM sync failed: " + short_error(e)) from None


@app.get("/v1/games/romm/web", dependencies=[Depends(manager_auth)])
async def romm_web() -> Any:  # noqa: ANN401
    """2026-12-07 (owner: "how to login? make it work inside the app, no external access"): what the app needs to
    open RomM in its own web view and sign in by itself - RomM's port on this server and the owner's RomM login. Only
    for the owner's devices, over the app's encrypted channel; the phone uses its own LAN/hotspot address for the host."""
    cfg = integrations.get("romm") or {}
    if not str(cfg.get("url") or "").strip():
        raise HTTPException(404, "RomM not configured")
    u = urllib.parse.urlsplit(str(cfg["url"]))
    return {"port": u.port or 80, "scheme": u.scheme or "http", "user": str(cfg.get("user") or ""),
            "password": str(cfg.get("password") or "")}


@app.get("/v1/games/romm/play/{rom_id}", dependencies=[Depends(auth)])
async def romm_play(rom_id: int) -> Any:
    """The address of RomM's in-browser player for one game (open it in the phone's browser or the web UI)."""
    return {"url": _romm().play_url(rom_id), "login_hint": "Sign in to RomM once in that browser (user: owner)."}


@app.post("/v1/games/romm/import", dependencies=[Depends(manager_auth)])
async def romm_import(request: Request) -> Any:
    """Old flow (copy a ROM from RomM into the retro library). With the shared folder the ROM is already there,
    so this only says where; the copy below is kept for a RomM that runs on another machine."""
    body = await request.json()
    rom_root = (Path.home() / "Games" / "Retro").resolve()
    if retro_library.root.resolve() == rom_root:
        try:
            r = await asyncio.to_thread(_romm().rom, body.get("rom_id") or body.get("id"))
            rel = f"{r.get('platform_fs_slug', '')}/{r.get('fs_name', '')}"
            return {"ok": True, "shared": True, "rom": rel, "note": "Already in the handhelds' library (same folder)."}
        except HTTPException:
            raise
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, short_error(e)) from None
    rom_id = body.get("rom_id") or body.get("id")
    if not rom_id:
        raise HTTPException(400, "rom_id required")
    system = re.sub(r"[/\\]+|^\.+", "", str(body.get("system") or "romm").strip().lower().replace(" ", "-")) or "romm"
    name = str(body.get("file_name") or body.get("name") or f"rom-{rom_id}").replace("/", "_").replace("\\", "_")
    client = _romm()

    def _do() -> dict[str, Any]:
        dest = retro_library.root / "roms" / system / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        req = urllib.request.Request(client.download_url(rom_id, name), headers={**client.headers, "Accept": "*/*"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:  # noqa: S310
                if int(r.headers.get("Content-Length") or 0) > 2 << 30:
                    raise ValueError("ROM too large")
                shutil.copyfileobj(r, f, 1 << 20)
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)
        return {"ok": True, "path": str(dest), "system": system, "rom": str(dest.relative_to(retro_library.root / "roms")), "size": dest.stat().st_size}
    try:
        return await asyncio.to_thread(_do)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "RomM download/import failed: " + short_error(e)) from None


@app.delete("/v1/games/pc/{gid}", dependencies=[Depends(manager_auth)])
async def pc_games_delete(gid: str) -> Any:
    return {"ok": game_store.remove(gid)}


@app.get("/v1/games/pc/search", dependencies=[Depends(manager_auth)])
async def pc_games_search(q: str, limit: int = 30) -> Any:
    """Search modern PC game releases via Prowlarr (PC game categories)."""
    cfg = integrations.get("prowlarr")
    if not cfg:
        raise HTTPException(404, "Prowlarr not configured")
    client = arr_mod.Arr("prowlarr", cfg["url"], cfg["api_key"])
    try:
        rows = await asyncio.to_thread(client.prowlarr_search, q, limit, [4000, 4050])
        return {"items": rows, "q": q}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "Prowlarr: " + short_error(e)) from None


# ---- 2026-12-06 (owner: "make the Questarr and RetroArr pages look like the movie / manga / book download pages"):
# covers and a Popular row from Steam's public store API (no key), and a "find downloads" step per game like a film's.
_STEAM_CACHE: dict[str, tuple[float, Any]] = {}


def _steam(url: str, ttl: int = 6 * 3600) -> Any:  # noqa: ANN401
    hit = _STEAM_CACHE.get(url)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 HomelabGames", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 - fixed Steam store host
        data = json.loads(r.read(4 * 1024 * 1024))
    if len(_STEAM_CACHE) > 200:
        _STEAM_CACHE.clear()
    _STEAM_CACHE[url] = (time.time(), data)
    return data


def _steam_row(appid: Any, name: str, price: Any = None) -> dict[str, Any]:  # noqa: ANN401
    a = int(appid)
    base = f"https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{a}"
    p = ""
    if isinstance(price, dict) and price.get("final") is not None:
        p = f"{price['final'] / 100:.2f} {price.get('currency', '')}".strip()
    elif isinstance(price, (int, float)) and price:
        p = f"{price / 100:.2f}"
    return {"appid": a, "title": name, "poster": f"{base}/library_600x900.jpg", "header": f"{base}/header.jpg",
            "price": p, "store": f"https://store.steampowered.com/app/{a}/"}


@app.get("/v1/games/pc/discover", dependencies=[Depends(auth)])
async def pc_discover(q: str = "") -> Any:
    """Search Steam's store for covers and names (only the search words leave the server)."""
    term = q.strip()[:80]
    if len(term) < 2:
        return {"items": []}
    url = "https://store.steampowered.com/api/storesearch/?" + urllib.parse.urlencode({"term": term, "cc": "pt", "l": "english"})
    try:
        data = await asyncio.to_thread(_steam, url, 3600)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "Steam store: " + short_error(e)) from None
    return {"items": [_steam_row(i["id"], i.get("name", ""), i.get("price")) for i in data.get("items") or [] if i.get("type") == "app"]}


@app.get("/v1/games/pc/popular", dependencies=[Depends(auth)])
async def pc_popular() -> Any:
    try:
        data = await asyncio.to_thread(_steam, "https://store.steampowered.com/api/featuredcategories/?cc=pt&l=english")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "Steam store: " + short_error(e)) from None
    out: dict[str, list[dict[str, Any]]] = {}
    for key, label in (("top_sellers", "top"), ("new_releases", "new"), ("specials", "deals")):
        seen: set[int] = set()
        rows = []
        for i in (data.get(key) or {}).get("items") or []:
            if i.get("id") and i["id"] not in seen:
                seen.add(i["id"])
                rows.append(_steam_row(i["id"], i.get("name", ""), i.get("final_price")))
        out[label] = rows[:20]
    return out


@app.get("/v1/games/pc/{gid}/releases", dependencies=[Depends(manager_auth)])
async def pc_game_releases(gid: str, limit: int = 30) -> Any:
    """Releases for one wanted game (Prowlarr, PC categories), best seeded first - like a film's "Find downloads"."""
    item = game_store.get(gid)
    if not item:
        raise HTTPException(404, "not found")
    cfg = integrations.get("prowlarr")
    if not cfg:
        raise HTTPException(404, "Prowlarr not configured")
    client = arr_mod.Arr("prowlarr", cfg["url"], cfg["api_key"])
    title = str(item.get("title") or gid)
    try:
        rows = await asyncio.to_thread(client.prowlarr_search, title, limit, [4000, 4050])
        # 2026-12-17 (owner: "No releases found" for one game while others work): many indexers file smaller and
        # visual-novel PC games under "Other"/anime categories, so a PC-only search finds nothing. Fall back to every
        # category, keep releases whose name holds the game's title words, and drop films, TV, music and books.
        if not rows:
            want = _norm_words(title)
            def _ok(r: dict[str, Any]) -> bool:
                cats = {int(c.get("id") if isinstance(c, dict) else c) for c in (r.get("categories") or [])
                        if str(c.get("id") if isinstance(c, dict) else c).isdigit()}
                if cats and all(2000 <= c < 4000 or 5000 <= c < 6000 or 7000 <= c < 8000 for c in cats):
                    return False
                return bool(want) and len(want & _norm_words(r.get("title"))) / len(want) >= 0.75
            rows = [r for r in await asyncio.to_thread(client.prowlarr_search, title, limit) if _ok(r)]
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, "Prowlarr: " + short_error(e)) from None
    rows.sort(key=lambda r: -int(r.get("seeders") or 0))
    return {"items": rows, "game": item}


# ---- 2026-12-06 (owner: "transfer the downloaded games from the Homelab server to the gaming PC"): game_transfer.py
_gpc = dict(CFG.get("gamingpc") or {})
TRANSFERS = game_transfer.Transfers(lambda: str((getattr(routes_gamingpc.pc, "cfg", {}) or {}).get("host") or ""),
                          user=str(_gpc.get("ssh_user") or "d"), key=str(_gpc.get("ssh_key") or "~/.ssh/homelab_gamingpc"),
                          dest=str(_gpc.get("games_dir") or "E:/Games/Homelab"))


def _qb_finished(kind: str = "pc") -> list[dict[str, Any]]:
    cfg = integrations.get("qbittorrent")
    if not cfg:
        return []
    cat = "pc-games" if kind == "pc" else "retro-games"
    return [t for t in (_qbit(cfg).torrents("", cat) or []) if isinstance(t, dict) and float(t.get("progress") or 0) >= 1.0]


async def _wake_gaming_pc() -> None:
    """Switch the gaming PC on when it is off, and wait up to three minutes for it."""
    pc = routes_gamingpc.pc
    if await asyncio.to_thread(pc.online):
        return
    try:
        await asyncio.to_thread(pc.wake)
    except ValueError as e:
        raise HTTPException(409, str(e)) from None
    for _ in range(36):
        await asyncio.sleep(5)
        if await asyncio.to_thread(pc.online):
            return
    raise HTTPException(409, "the gaming PC did not wake up; switch it on and try again")


@app.post("/v1/games/send-to-pc", dependencies=[Depends(manager_auth)])
async def game_send_to_pc(request: Request) -> Any:
    """{hash} a finished game torrent, or {path} a folder under Downloads/Games, or {gid} a PC game (its download is
    found by name). Wakes the gaming PC if needed, then copies it to E:/Games/Homelab/<name>."""
    body = await request.json()
    gid = str(body.get("gid") or "")
    src, name = None, str(body.get("name") or "")
    if body.get("path"):
        src = game_transfer.host_path(str(body["path"]))
    else:
        tors = await asyncio.to_thread(_qb_finished, str(body.get("kind") or "pc"))
        t = None
        if body.get("hash"):
            t = next((x for x in tors if x.get("hash") == body["hash"]), None)
        elif gid:
            g = game_store.get(gid) or {}
            want = [w for w in re.findall(r"[a-z0-9]+", str(g.get("release") or g.get("title") or "").lower()) if len(w) > 2][:4]
            t = next((x for x in tors if want and all(w in str(x.get("name") or "").lower() for w in want)), None)
        if t is None:
            raise HTTPException(404, "no finished download found for that game yet")
        src, name = game_transfer.host_path(str(t.get("content_path") or "")), name or str(t.get("name") or "")
    await _wake_gaming_pc()

    def done(dest: str) -> None:
        if gid:
            try:
                game_store.mark(gid, "ready", pc_path=dest)
            except KeyError:
                pass
    try:
        return await asyncio.to_thread(TRANSFERS.start, src, name, done)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.get("/v1/games/send-to-pc", dependencies=[Depends(auth)])
async def game_send_list() -> Any:
    return {"items": TRANSFERS.list(), "dest": TRANSFERS.dest}


@app.get("/v1/games/finished", dependencies=[Depends(auth)])
async def game_finished(kind: str = "pc") -> Any:
    """Finished game downloads that can be sent to the PC."""
    rows = await asyncio.to_thread(_qb_finished, kind)
    return {"items": [{"hash": t.get("hash"), "name": t.get("name"), "size": t.get("size"), "path": t.get("content_path")} for t in rows]}


# ------------------------------------------------------------------ install with Steam (2026-12-18)
# Owner: an option in the phone app to install a game on this PC and/or the gaming PC, through Steam. Steam itself checks
# that the account owns the game and shows its own "where to install" window on that PC.

def _steam_view(st: dict[str, Any], **more: Any) -> dict[str, Any]:  # noqa: ANN401
    """Steam's manifest -> what the phone shows. StateFlags bit 4 = fully installed."""
    to, done = int(st.get("to") or 0), int(st.get("done") or 0)
    installed = bool(int(st.get("flags") or 0) & 4)
    return {"installed": installed, "downloading": bool(st.get("present")) and not installed,
            "pct": min(100, int(done * 100 / to)) if to else 0, **more}


def _gaming_steam(method: str, path: str, body: Any = None) -> dict[str, Any]:  # noqa: ANN401
    import urllib.error
    try:
        r = routes_gamingpc.pc.helper(method, path, body, 15)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise HTTPException(409, "Update the PC helper on the gaming PC first (run its installer again).") from None
        raise HTTPException(409, f"the gaming PC answered {e.code}") from None
    except PermissionError as e:
        raise HTTPException(409, str(e)) from None
    except (OSError, ValueError):
        raise HTTPException(409, "the gaming PC is on but its Homelab helper does not answer") from None
    return r if isinstance(r, dict) else {}


def _steam_status(appid: str) -> dict[str, Any]:
    from host_monitor import steam
    out = {"server": _steam_view(steam.app_state(appid), available=steam.wsl, note="" if steam.wsl else "Steam was not found"),
           "gaming": {"installed": False, "downloading": False, "pct": 0, "available": bool(routes_gamingpc.pc.cfg.get("token")), "note": ""}}
    if not out["gaming"]["available"]:
        out["gaming"]["note"] = "Not paired"
    elif not routes_gamingpc.pc.online():
        out["gaming"]["note"] = "Off - it is woken up first"
    else:
        try:
            out["gaming"] = _steam_view(_gaming_steam("GET", f"/steam/app?appid={appid}"), available=True, note="")
        except HTTPException as e:
            out["gaming"]["note"] = str(e.detail)
    return out


@app.get("/v1/steam/install/{appid}", dependencies=[Depends(auth)])
async def steam_install_status(appid: str) -> Any:
    if not re.fullmatch(r"\d{1,10}", appid):
        raise HTTPException(400, "bad Steam number")
    return await asyncio.to_thread(_steam_status, appid)


@app.post("/v1/steam/install/{appid}", dependencies=[Depends(manager_auth)])
async def steam_install(appid: str, request: Request) -> Any:
    """{where: "server" | "gaming"} - Steam on that PC opens its install window for this game."""
    if not re.fullmatch(r"\d{1,10}", appid):
        raise HTTPException(400, "bad Steam number")
    where = str((await request.json() or {}).get("where") or "")
    if where == "server":
        from host_monitor import steam
        await steam.install(appid)
    elif where == "gaming":
        if not routes_gamingpc.pc.cfg.get("token"):
            raise HTTPException(409, "the gaming PC is not paired yet")
        await _wake_gaming_pc()
        await asyncio.to_thread(_gaming_steam, "POST", "/steam/install", {"appid": appid})
    else:
        raise HTTPException(400, "where must be server or gaming")
    return {"ok": True}
