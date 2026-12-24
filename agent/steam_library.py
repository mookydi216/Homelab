"""The PC games a handheld can show: the Steam library of this PC and the games the Homelab downloaded (2026-12-24, owner:
a Steam page in the console's menu that also has the agent's own downloads).

Steam has no file that lists what you own. What it keeps is every game you ever started (localconfig.vdf: play time, last
played) and what each app is (appcache/appinfo: name, kind). Those two and the installed games make this list. A game you
bought and never opened is missing. Nothing is asked from Steam's servers except a picture this PC doesn't have.
"""
from __future__ import annotations

import io
import re
import struct
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

import pc_ports

CDN = "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps"
PICTURES = {"cover": (("library_600x900.jpg", "library_capsule.jpg"), (300, 450)),
            "wide": (("library_hero.jpg", "library_header.jpg", "header.jpg"), (960, 440))}
_lock = threading.Lock()
_names: dict[str, tuple[float, dict[int, tuple[str, str]]]] = {}   # file -> (its time, {appid: (name, kind)})


def _tree(b: bytes, i: int, words: list[str], depth: int = 0) -> tuple[dict[str, Any], int]:
    """Steam's binary key-values; the keys are numbers into the file's word list."""
    out: dict[str, Any] = {}
    if depth > 24:
        raise ValueError("too deep")
    while True:
        kind = b[i]
        if kind == 8:
            return out, i + 1
        key = words[struct.unpack_from("<I", b, i + 1)[0]]
        i += 5
        if kind == 0:
            out[key], i = _tree(b, i, words, depth + 1)
        elif kind == 1:
            end = b.index(0, i)
            out[key], i = b[i:end].decode("utf-8", "replace"), end + 1
        elif kind in (2, 3, 4, 6):
            out[key], i = struct.unpack_from("<I", b, i)[0], i + 4
        elif kind in (7, 10):
            out[key], i = struct.unpack_from("<Q", b, i)[0], i + 8
        else:
            raise ValueError(f"unknown kind {kind}")


def read_shard(b: bytes) -> dict[int, tuple[str, str]]:
    """One appcache/appinfo/appinfo_XX.vdf: a header, a table of 80 bytes per app, the word list, then the apps."""
    out: dict[int, tuple[str, str]] = {}
    if b[:4] != b"*DV\x07" or len(b) < 48:
        return out
    count, table, _, size = struct.unpack_from("<4I", b, 16)
    start = b.find(b"appinfo\0", 40 + table, 60 + table)
    if not count or start < 0:
        return out
    words = [w.decode("utf-8", "replace") for w in b[start:start + size].split(b"\0")]
    for n in range(count):
        try:
            at = start + size + struct.unpack_from("<I", b, 48 + n * 80)[0]
            info = _tree(b, b.index(b"\0\0\0\0\0\2\1\0\0\0", at, at + 64), words)[0].get("appinfo") or {}
            common = info.get("common") or {}
            if common.get("name"):
                out[int(info["appid"])] = (str(common["name"]), str(common.get("type") or "").lower())
        except (ValueError, IndexError, KeyError, struct.error):
            continue   # one app this can't read: the others are still good
    return out


def app_names(root: Path) -> dict[int, tuple[str, str]]:
    out: dict[int, tuple[str, str]] = {}
    for f in (root / "appcache" / "appinfo").glob("appinfo_*.vdf"):
        try:
            t = f.stat().st_mtime
            hit = _names.get(str(f))
            if hit is None or hit[0] != t:
                hit = _names[str(f)] = (t, read_shard(f.read_bytes()))
        except OSError:
            continue
        out.update(hit[1])
    return out


def played(root: Path) -> dict[int, tuple[int, int]]:
    """{appid: (minutes played, last played)} of the account used last on this PC."""
    files = sorted((root / "userdata").glob("*/config/localconfig.vdf"), key=lambda f: f.stat().st_mtime)
    if not files:
        return {}
    text = files[-1].read_text(encoding="utf-8", errors="replace")
    out: dict[int, tuple[int, int]] = {}
    for m in re.finditer(r'^(\t+)"(\d+)"\n\1\{\n(.*?)^\1\}', text[text.find('"apps"'):], re.M | re.S):
        d = {k.lower(): int(v) for k, v in re.findall(rf'^{m[1]}\t"(\w+)"\t+"(\d+)"$', m[3], re.M)}
        if "lastplayed" in d or "playtime" in d:
            out[int(m[2])] = (d.get("playtime", 0), d.get("lastplayed", 0))
    return out


_seen: tuple[float, list[dict[str, Any]]] = (0.0, [])


def steam_games(steam: Any) -> list[dict[str, Any]]:  # noqa: ANN401
    """The Steam half of the list, looked up at most twice a minute: a console asks every few seconds while it waits."""
    global _seen  # noqa: PLW0603
    if time.time() - _seen[0] > 30:
        _seen = (time.time(), _steam_games(steam))
    return [dict(r) for r in _seen[1]]


def _steam_games(steam: Any) -> list[dict[str, Any]]:  # noqa: ANN401
    if not steam.root:
        return []
    with _lock:
        names = app_names(steam.root)
    time_of = played(steam.root)
    installed = {int(g["id"]): g for g in steam.games()}
    out = []
    for a in set(time_of) | set(installed):
        name, kind = names.get(a, ("", ""))
        name = name or (installed[a]["n"] if a in installed else "")
        if not name or kind not in ("", "game") or steam.SKIP.search(name) or re.search(r"\b(demo|playtest|dedicated server)$", name, re.I):
            continue
        minutes, last = time_of.get(a, (0, 0))
        out.append({"id": f"steam:{a}", "title": name, "appid": a, "source": "steam", "installed": a in installed,
                    "size": installed[a]["sz"] if a in installed else 0, "played": minutes, "last": last})
    return out


def install_folder(steam: Any, appid: int) -> Path | None:  # noqa: ANN401
    """Where this PC keeps the files of an installed Steam game."""
    for lib in steam.libraries():
        try:
            m = re.search(r'"installdir"\s+"([^"/\\]+)"', (lib / f"appmanifest_{int(appid)}.acf").read_text(errors="replace"))
        except OSError:
            continue
        if m and m[1] not in (".", "..") and (lib / "common" / m[1]).is_dir():
            return lib / "common" / m[1]
    return None


def other_version(steam: Any, inst: str) -> tuple[str, Path | None]:  # noqa: ANN401
    """Some ports need one certain version and give Steam's own command for it. (that command, its files if they are here)"""
    m = re.search(r"download_depot\s+(\d+)\s+(\d+)(?:\s+(\d+))?", inst)
    if not m:
        return "", None
    for lib in steam.libraries():
        d = lib / "content" / f"app_{m[1]}" / f"depot_{m[2]}"
        if d.is_dir() and any(d.iterdir()):
            return m[0], d
    return " ".join(m[0].split()), None


def by_appid(ports: dict[str, Any]) -> dict[int, str]:
    """{Steam app: port}, from the store links in PortMaster's catalogue."""
    out: dict[int, str] = {}
    for z, p in ports.items():
        for s in (p.get("attr") or {}).get("store") or []:
            m = re.search(r"store\.steampowered\.com/app/(\d+)", str(s.get("gameurl") or ""))
            if m:
                out.setdefault(int(m[1]), z)
    return out


def library(steam: Any, mine: list[dict[str, Any]], pm_root: Path, cache: Path) -> list[dict[str, Any]]:  # noqa: ANN401
    """Both kinds in one list. `mine` are the rows of /v1/retro/pc-games. A game that is in both is one row: the
    Homelab's copy is used, since its files are already here."""
    ports = pc_ports.catalog(cache)
    linked, placed = by_appid(ports), pc_ports.placed(pm_root)
    rows = {r["id"]: r for r in steam_games(steam)}
    titles = {pc_ports.norm(r["title"]): r for r in rows.values()}
    for g in mine:
        if g.get("status") in ("ignored", "wanted") and not g.get("folder"):
            continue
        r = rows.get(f"steam:{g.get('appid')}") or titles.get(pc_ports.norm(g["title"]))
        if r is None:
            r = rows[f"pc:{g['id']}"] = {"id": f"pc:{g['id']}", "title": g["title"], "appid": int(g.get("appid") or 0), "source": "homelab",
                                         "installed": False, "played": 0, "last": 0, "size": 0}
        if g.get("folder"):
            r.update(source="homelab", folder=g["folder"], size=g.get("size") or r["size"])
        if g.get("port"):
            r["port"] = g["port"]
        r["status"] = g.get("status") or ""
    for r in rows.values():
        z = r.get("port") or linked.get(r["appid"]) or ""
        if not z:
            hit = pc_ports.match(r["title"], ports)   # by name only when it is the same name: "Limbo" is not "Limbo Demo"
            z = hit[0] if hit and pc_ports.norm(str((hit[1].get("attr") or {}).get("title") or "")) == pc_ports.norm(r["title"]) else ""
        port = ports.get(z) or {}
        inst = str((port.get("attr") or {}).get("inst") or "")
        r["command"], other = other_version(steam, inst) if r["appid"] else ("", None)
        r.update(port=z, items=[str(i).rstrip("/") for i in port.get("items") or []], inst=inst[:1500],
                 staged=bool(z) and pc_ports.has_game(pm_root, z, placed, inst),
                 files="ready" if r.get("folder") and r.get("status") in ("ready", "installed") or r["installed"] or other else r.get("status") or "",
                 job=pc_ports.job(r["id"]) or pc_ports.job(r.get("folder") or ""))
        if r["command"] and not other and r["job"].get("state") == "error":
            r["job"]["why"] = f"This port needs a certain version of the game. In Steam's console on the PC (open steam://open/console) type: {r['command']}   When Steam says it is complete, try again here."
    return sorted(rows.values(), key=lambda r: r["title"].lower())


def picture(steam: Any, appid: int, kind: str) -> bytes | None:  # noqa: ANN401
    """A game's picture as a small JPEG: from this PC's Steam, or from Steam's own picture server."""
    from PIL import Image, ImageOps
    names, size = PICTURES[kind]
    data = None
    if steam.root:
        d = steam.root / "appcache" / "librarycache" / str(int(appid))
        for n in names:
            f = next((p for p in (d / n, *d.glob(f"*/{n}")) if p.is_file()), None)
            if f:
                data = f.read_bytes()
                break
    for n in () if data else names:
        try:
            req = urllib.request.Request(f"{CDN}/{int(appid)}/{n}", headers={"User-Agent": "homelab-agent"})
            with urllib.request.urlopen(req, timeout=12) as r:  # noqa: S310 - fixed Steam host
                data = r.read(8 << 20)
            break
        except OSError:
            continue
    if not data:
        return None
    with Image.open(io.BytesIO(data)) as im:
        out = io.BytesIO()
        ImageOps.fit(im.convert("RGB"), size, Image.LANCZOS).save(out, "JPEG", quality=84)
    return out.getvalue()


def take(steam: Any, gid: str, rows: list[dict[str, Any]], games_dir: Path, pm_root: Path, cache: Path,  # noqa: ANN401
         ai: dict[str, Any] | None) -> dict[str, Any]:
    """Prepares one game for the handhelds. Returns its job; {"state": "error"|"ready", ...} when there is nothing to do."""
    r = next((x for x in rows if x["id"] == gid), None)
    if r is None:
        return {"state": "error", "why": "that game is not in the list any more"}
    if not r["port"]:
        return {"state": "error", "why": "PortMaster has no version of this game"}
    if r["staged"]:
        return {"state": "ready"}
    other = other_version(steam, r["inst"])[1]
    if r.get("folder") and other is None:
        return pc_ports.start(r["folder"], games_dir, pm_root, cache, ai)
    src = other or (install_folder(steam, r["appid"]) if r["installed"] else None)
    if src is None:
        return {"state": "error", "why": "install it with Steam on the PC first"}
    return pc_ports.start(gid, games_dir, pm_root, cache, ai, src=src, zip_name=r["port"])
