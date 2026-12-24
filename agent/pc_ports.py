"""PC games -> handhelds through PortMaster (2026-12-17, owner: "make sure I can download games like OMORI to the R36H or R6").

A Windows game can't run on an ARM Linux handheld. PortMaster has native ports for some PC games that only need the
game's own files ("gamedata"). This module:
  * matches every game folder in ~/Games/PC against PortMaster's public catalogue (ports.json, cached a week),
  * stages one (by itself every hour, or on request): downloads the official port zip, unpacks the game's archive (7z, any
    .rar/.zip/.7z) and has port_agent.py put the files where the port wants them; without it, into <port>/gamedata. All under Games/Retro/portmaster/ports - which the handheld app already copies ("Get PortMaster ports",
    home Wi-Fi / Tailscale only).
Nothing is executed; archives are unpacked into a fresh temp folder and only regular files inside the target are kept.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

import jsonfile
import port_agent

CATALOG_URL = "https://github.com/PortsMaster/PortMaster-New/releases/latest/download/ports.json"
CATALOG_TTL = 7 * 86400
PLACED = "placed.json"   # which ports hold a game's files, and who put them there
ARCHIVES = (".rar", ".zip", ".7z")
UA = {"User-Agent": "homelab-agent"}

_jobs: dict[str, dict[str, Any]] = {}
_lock = threading.Lock()


def norm(s: str) -> str:
    s = re.sub(r"\s+v?\d+(?:\.\d+){1,}.*$", "", s)   # drop "v1.24.12.4.1 ..."
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def utils(cache: Path) -> dict[str, Any]:
    """The runtimes PortMaster ports need (mono, godot, ...), from the same cached catalogue."""
    return _catalogue(cache).get("utils") or {}


def _get(url: str, dest: Path, md5: str = "") -> None:
    part = dest.with_name(dest.name + ".part")
    h = hashlib.md5()  # noqa: S324 - PortMaster publishes md5; integrity check only
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=120) as r, open(part, "wb") as out:  # noqa: S310
            for chunk in iter(lambda: r.read(1 << 20), b""):
                out.write(chunk)
                h.update(chunk)
        if md5 and h.hexdigest() != md5:
            raise RuntimeError(f"{dest.name} doesn't match PortMaster's checksum")
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)


_parsed: dict[str, tuple[int, dict[str, Any]]] = {}      # the catalogue is megabytes of JSON: read again only when it changed


def _read(cache: Path) -> dict[str, Any]:
    try:
        at = cache.stat().st_mtime_ns
    except OSError:
        return {}
    hit = _parsed.get(str(cache))
    if hit is None or hit[0] != at:
        data = jsonfile.load(cache, {})
        hit = _parsed[str(cache)] = (at, data if isinstance(data, dict) else {})
    return hit[1]


def _catalogue(cache: Path, fetch: Any = None) -> dict[str, Any]:  # noqa: ANN401
    old = _read(cache)
    if old and time.time() - cache.stat().st_mtime < CATALOG_TTL:
        return old
    try:
        raw = fetch() if fetch else urllib.request.urlopen(urllib.request.Request(CATALOG_URL, headers=UA), timeout=60).read()  # noqa: S310
        jsonfile.save(cache, json.loads(raw), indent=None, private=False)
        return _read(cache)
    except Exception:  # noqa: BLE001 - GitHub is down
        return old


def catalog(cache: Path, fetch: Any = None) -> dict[str, Any]:  # noqa: ANN401
    """PortMaster's ports.json ({zip name: {attr: {...}}}), refreshed weekly; an old copy is used if GitHub is down."""
    return _catalogue(cache, fetch).get("ports") or {}


def match(game: str, ports: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    g = norm(game)
    if len(g) < 3:
        return None
    best = None
    for zip_name, p in ports.items():
        t = norm(str((p.get("attr") or {}).get("title") or zip_name))
        if t == g:
            return zip_name, p
        if best is None and len(t) >= 5 and (t.startswith(g) or g.startswith(t)):
            best = (zip_name, p)
    return best


def _archives(folder: Path) -> list[Path]:
    arcs = sorted(f for f in folder.rglob("*") if f.is_file() and f.suffix.lower() in ARCHIVES)
    # multi-part RARs: unpack only the first part (part1 / part01 / the one without .partN)
    first = [a for a in arcs if not re.search(r"\.part(?!0*1\.)\d+\.rar$", a.name, re.I)]
    return first


def _port_folder(zip_name: str) -> str:
    return zip_name.removesuffix(".zip")


def status(games_dir: Path, pm_root: Path, cache: Path) -> list[dict[str, Any]]:
    ports, done = catalog(cache), placed(pm_root)
    out: list[dict[str, Any]] = []
    if not games_dir.is_dir():
        return out
    for g in sorted(p for p in games_dir.iterdir() if p.is_dir()):
        m = match(g.name, ports)
        row: dict[str, Any] = {"game": g.name, "size": sum(f.stat().st_size for f in g.rglob("*") if f.is_file())}
        if m:
            zip_name, p = m
            a = p.get("attr") or {}
            row.update(port=zip_name, title=a.get("title") or zip_name, inst=a.get("inst") or "", reqs=a.get("reqs") or [],
                       staged=has_game(pm_root, zip_name, done, a.get("inst") or ""))
        with _lock:
            if g.name in _jobs:
                row["job"] = dict(_jobs[g.name])
        out.append(row)
    return out


def _safe_unzip(zf: Path, dest: Path) -> None:
    with zipfile.ZipFile(zf) as z:
        for info in z.infolist():
            target = (dest / info.filename).resolve()
            if dest.resolve() not in target.parents and target != dest.resolve():
                raise ValueError(f"unsafe path in port zip: {info.filename}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
            mode = (info.external_attr >> 16) & 0o777
            if mode & 0o111 or target.suffix == ".sh":
                target.chmod(0o755)


def _official(url: Any) -> bool:  # noqa: ANN401
    return str(url or "").startswith("https://github.com/PortsMaster/")


def _fetch(port: dict[str, Any], zf: Path, ports_dir: Path, cache: Path, say: Any, download: Any) -> None:  # noqa: ANN401
    """The port's zip into `zf`, and the runtimes it needs (e.g. mono) where PortMaster keeps them."""
    libs = ports_dir / "PortMaster" / "libs"
    for rt in (port.get("attr") or {}).get("runtime") or []:
        u = utils(cache).get(str(rt)) or {}
        if not _official(u.get("url")) or (libs / str(rt)).exists():
            continue
        say(state="working", step=f"downloading the {u.get('name') or rt} runtime")
        libs.mkdir(parents=True, exist_ok=True)
        _get(str(u["url"]), libs / str(rt), str(u.get("md5") or ""))
    say(state="working", step="downloading the PortMaster port")
    src = port.get("source") or {}
    if download:
        download(zf.name, zf)
    else:
        _get(str(src["url"]), zf, str(src.get("md5") or ""))


def _unpack(src: Path, into: Path) -> Path:
    """The folder with the game's files: `src` itself, or what its archives hold."""
    arcs = _archives(src)
    if not arcs:
        return src
    into.mkdir()
    for a in arcs:
        # .rar via unar (Ubuntu's 7-Zip has no RAR codec); .zip/.7z via 7z
        argv = (["unar", "-q", "-f", "-D", "-o", str(into), str(a)] if a.suffix.lower() == ".rar"
                else ["7z", "x", "-y", "-bd", f"-o{into}", str(a)])
        p = subprocess.run(argv, capture_output=True, text=True, timeout=7200, check=False)  # noqa: S603
        if p.returncode != 0:
            raise RuntimeError(f"could not unpack {a.name}: {(p.stderr or p.stdout).strip().splitlines()[-1:]}")
    # an archive with one top folder ("OneShot.World.Machine.Edition.v1.../game/...") -> its contents are the install folder
    top = list(into.iterdir())
    return top[0] if len(top) == 1 and top[0].is_dir() else into


def _into_gamedata(root: Path, gd: Path) -> None:
    """The usual place: everything into <port>/gamedata."""
    def skip(d: str, names: list[str]) -> list[str]:   # download-site shortcuts are not game files
        return [n for n in names if n.lower().endswith((".url", ".lnk")) or (Path(d) / n).is_symlink()]
    shutil.copytree(root, gd, dirs_exist_ok=True, ignore=skip)


def _plain(inst: str, folder: str) -> bool:
    """True when the instructions name gamedata and no other folder of the port."""
    places = set(re.findall(re.escape(folder) + r"/([\w.-]+)", inst, re.I)) | set(re.findall(r"\b(\w+) (?:sub)?folder", inst, re.I))
    return "gamedata" in inst.lower() and not {p.lower().rstrip(".") for p in places} - {"gamedata", "game", "the", "port", "install", "your", "data"}


def placed(pm_root: Path) -> dict[str, Any]:
    d = jsonfile.load(pm_root / PLACED, {})
    return d if isinstance(d, dict) else {}


def _publish(made: Path, ports_dir: Path, folder: str) -> None:
    """Moves the finished port to where the handhelds copy from. An older one stays until the new one is there."""
    for item in sorted(made.iterdir(), key=lambda p: p.name != folder):   # the folder first, its start script after it
        d = ports_dir / item.name
        old = ports_dir.parent / f".old-{item.name}"
        shutil.rmtree(old, ignore_errors=True)
        if d.is_dir() and item.is_dir():
            d.rename(old)
        shutil.move(str(item), d)
        shutil.rmtree(old, ignore_errors=True)


def tidy(pm_root: Path) -> None:
    """At the start of the server: what a job left behind when the server stopped in the middle of it."""
    for d in [*pm_root.glob("pcport-*"), *pm_root.glob("pmport-*")]:
        shutil.rmtree(d, ignore_errors=True)


def stage(game: str, games_dir: Path, pm_root: Path, cache: Path, download: Any = None,  # noqa: ANN401
          ai: dict[str, Any] | None = None, src: Path | None = None, zip_name: str = "") -> None:
    """Runs in a thread: the port and the game's files, put together in a temp folder, then moved to pm_root/ports.
    With `ai` ([port_agent] in config.toml) an agent follows the port's own instructions. Progress in _jobs[game].
    `src` and `zip_name`: the files are not in games_dir, and this is the port (a game that Steam installed)."""
    def say(**kw: Any) -> None:
        with _lock:
            _jobs.setdefault(game, {}).update(kw, t=time.time())
    ports = catalog(cache)
    if src is None:
        src = (games_dir / game).resolve()
        if games_dir.resolve() not in src.parents or not src.is_dir():
            say(state="error", why="no such game folder")
            return
        zip_name = (match(game, ports) or ("",))[0]
    port = ports.get(zip_name)
    if not port:
        say(state="error", why="PortMaster has no port of this game")
        return
    if not _official((port.get("source") or {}).get("url")):
        say(state="error", why="the catalogue has no download for this port")
        return
    folder = _port_folder(zip_name)
    ports_dir = pm_root / "ports"
    ports_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="pcport-", dir=pm_root))
    try:
        _fetch(port, tmp / zip_name, ports_dir, cache, say, download)
        say(step="unpacking the port")
        made = tmp / "made"
        made.mkdir()
        _safe_unzip(tmp / zip_name, made)
        dirs = [d.name for d in made.iterdir() if d.is_dir()]
        if folder not in dirs and len(dirs) == 1:   # tomb.raider.1.zip holds "tombraider1"
            folder = dirs[0]
        say(step="unpacking the game")
        root = _unpack(src, tmp / "game")
        inst, by = str((port.get("attr") or {}).get("inst") or ""), ""
        if ai and ai.get("enabled"):
            try:
                by = port_agent.place(root, made, folder, inst, ai, say)
            except port_agent.Refused as e:
                raise RuntimeError(f"{e} (the port says: {' '.join(inst.split())[:160]})") from None
            except (port_agent.Busy, OSError, RuntimeError, ValueError, StopIteration, subprocess.SubprocessError) as e:
                if not _plain(inst, folder):
                    say(state="waiting", step="", why=f"{str(e)[:160]}; tries again within an hour")
                    return
        if not by:
            if not _plain(inst, folder):
                raise RuntimeError(f"this port wants its files in a certain place: {' '.join(inst.split())[:200]}")
            say(step="copying into gamedata")
            _into_gamedata(root, made / folder / "gamedata")
        _publish(made, ports_dir, folder)
        with _lock:
            jsonfile.save(pm_root / PLACED, {**placed(pm_root), zip_name: {"game": game, "folder": folder, "by": by or "gamedata", "at": int(time.time())}})
        say(state="ready", step="", why="")
    except Exception as e:  # noqa: BLE001
        say(state="error", step="", why=str(e)[:300])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def ready_games(games_dir: Path, pm_root: Path, cache: Path) -> dict[str, str]:
    """{game folder: port} for the games whose files are in place for the handhelds. Cheap: no sizes, no downloads."""
    try:
        ports = json.loads(cache.read_text()).get("ports") or {}
        names = [d.name for d in games_dir.iterdir() if d.is_dir()]
    except (OSError, ValueError):
        return {}
    done, out = placed(pm_root), {}
    for n in names:
        m = match(n, ports)
        if m and has_game(pm_root, m[0], done, (m[1].get("attr") or {}).get("inst") or ""):
            out[n] = m[0]
    return out


def has_game(pm_root: Path, zip_name: str, done: dict[str, Any], inst: str) -> bool:
    if zip_name in done:
        return (pm_root / "ports" / str(done[zip_name].get("folder") or _port_folder(zip_name))).is_dir()
    # made before 2026-12-24: everything went into gamedata then, also when the port wants it somewhere else
    gd = pm_root / "ports" / _port_folder(zip_name) / "gamedata"
    return _plain(inst, _port_folder(zip_name)) and gd.is_dir() and any(gd.iterdir())


def is_staged(pm_root: Path, zip_name: str) -> bool:
    """True once a port's own folder under ports/ exists and has files in it."""
    d = pm_root / "ports" / _port_folder(zip_name)
    return d.is_dir() and any(d.rglob("*"))


def catalog_list(cache: Path, pm_root: Path, q: str = "", ready_only: bool = False,
                 limit: int = 300) -> list[dict[str, Any]]:
    """Browse PortMaster's own catalogue (not just games you already own), so a handheld can pull a
    port straight from it. `ready_only` keeps only ready-to-run ports (no copy of the game needed).
    `inst` is carried through verbatim so a port that DOES need your own game data can say so."""
    ports = catalog(cache)
    ql = norm(q) if q else ""
    ports_dir = pm_root / "ports"
    here = {d.name for d in ports_dir.iterdir()} if ports_dir.is_dir() else set()
    rows: list[dict[str, Any]] = []
    for zip_name, p in ports.items():
        a = p.get("attr") or {}
        title = str(a.get("title") or zip_name)
        if ql and ql not in norm(title) and ql not in norm(zip_name):
            continue
        rtr = bool(a.get("rtr"))
        if ready_only and not rtr:
            continue
        row = {
            "port": zip_name, "title": title, "ready": rtr,
            "genres": a.get("genres") or [], "runtime": a.get("runtime") or [],
            "reqs": a.get("reqs") or [], "inst": a.get("inst") or "",
            "desc": (a.get("desc_md") or a.get("desc") or "")[:600],
            "porter": a.get("porter") or [], "staged": _port_folder(zip_name) in here and is_staged(pm_root, zip_name),
        }
        with _lock:
            if zip_name in _jobs:
                row["job"] = dict(_jobs[zip_name])
        rows.append(row)
    rows.sort(key=lambda r: (not r["ready"], r["title"].lower()))
    return rows[: max(1, limit)]


def stage_ready(zip_name: str, pm_root: Path, cache: Path, download: Any = None) -> None:  # noqa: ANN401
    """Runs in a thread: download a READY-TO-RUN port (and its runtimes) straight from PortMaster's
    catalogue into pm_root/ports/<port>/ - no local game folder, nothing to supply. A port that needs
    your own copy of the game (rtr=False) is refused here; those go through the ~/Games/PC flow (stage)
    so you add the game data you legally own yourself - this never downloads commercial game assets.
    Progress in _jobs[zip_name]."""
    def say(**kw: Any) -> None:
        with _lock:
            _jobs.setdefault(zip_name, {}).update(kw, t=time.time())
    ports = catalog(cache)
    port = ports.get(zip_name)
    if not port:
        say(state="error", why="no such port in PortMaster's catalogue")
        return
    a = port.get("attr") or {}
    if not a.get("rtr"):
        say(state="error", why="this port needs your own copy of the game - put it in ~/Games/PC and "
            "use Prepare instead (it won't download commercial game data)")
        return
    if not _official((port.get("source") or {}).get("url")):
        say(state="error", why="the catalogue has no download for this port")
        return
    ports_dir = pm_root / "ports"
    ports_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="pmport-", dir=pm_root))
    try:
        zf = tmp / zip_name
        _fetch(port, zf, ports_dir, cache, say, download)
        say(step="unpacking the port")
        _safe_unzip(zf, ports_dir)
        say(state="ready", step="", why="")
    except Exception as e:  # noqa: BLE001
        say(state="error", why=str(e)[:200])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def start_ready(zip_name: str, pm_root: Path, cache: Path) -> dict[str, Any]:
    with _lock:
        j = _jobs.get(zip_name)
        if j and j.get("state") == "working":
            return dict(j)
        _jobs[zip_name] = {"state": "working", "step": "starting", "t": time.time()}
    threading.Thread(target=stage_ready, args=(zip_name, pm_root, cache), daemon=True,
                     name=f"pmport-{zip_name}").start()
    return {"state": "working"}


def job(game: str) -> dict[str, Any]:
    with _lock:
        return dict(_jobs.get(game) or {})


def start(game: str, games_dir: Path, pm_root: Path, cache: Path, ai: dict[str, Any] | None = None,
          src: Path | None = None, zip_name: str = "") -> dict[str, Any]:
    with _lock:
        j = _jobs.get(game)
        if j and j.get("state") == "working":
            return dict(j)
        _jobs[game] = {"state": "working", "step": "starting", "t": time.time()}
    threading.Thread(target=stage, args=(game, games_dir, pm_root, cache, None, ai, src, zip_name), daemon=True,
                     name=f"pcport-{game}").start()
    return {"state": "working"}
