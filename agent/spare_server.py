"""Spare server (2026-12-20, owner's pick 30): a second computer keeps a copy of this Homelab and can take its place.

On THIS server: `agent.py spare-offer` opens a standing offer (its own pin, works on the home network only, closed with one tap) and
prints one line to run on the other computer.
On the SPARE: `agent.py spare <address> <code>` remembers it; its server then copies what is new every 30
minutes (`agent.py spare-run` does it now): the settings and keys sealed in one file, and the data. Nothing of the copy is used while it waits.
`agent.py spare-take` makes the spare the Homelab: it unpacks the settings and starts the service. Phones keep their pairing, because the
keys are the same. `agent.py spare-back` gives the place back.

It never takes over by itself: if only the network between the two failed there would be two servers with the same keys, both
changing data. The spare says loudly that the main one is gone; a person decides."""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

import jsonfile
import peer_sync
from server_config import CONFIG_PATH

OFFER = CONFIG_PATH.parent / "spare-offer.json"         # on the main server
MINE = CONFIG_PATH.parent / "spare.json"                # on the spare
IDENTITY = "spare-identity.hlfe"
GONE_AFTER = 3                                          # missed visits in a row before the spare calls the main server gone


# ------------------------------------------------------------------ on the main server
def offer(protect: Callable[[Path], None] | None = None) -> str:
    import secrets
    pin = secrets.token_hex(16)
    jsonfile.save(OFFER, {"pin": peer_sync._pin_hash(pin), "made": int(time.time()), "seen": 0, "name": ""}, private=True)
    if protect:
        protect(OFFER)
    return pin


def accepts(pin: str, name: str = "") -> bool:
    import hmac
    d = jsonfile.load(OFFER, {}) or {}
    if not d.get("pin") or not pin or not hmac.compare_digest(str(d["pin"]), peer_sync._pin_hash(pin)):
        return False
    if time.time() - d.get("seen", 0) > 60:
        jsonfile.save(OFFER, {**d, "seen": int(time.time()), "name": re.sub(r"[^\w .-]", "", name)[:40] or d.get("name", "")}, private=True)
    return True


SEALED = {"device-keys.json", "security.json", "profiles.json", "web-password.json", "spare.json", "spare-offer.json", "peer-offer.json", "net-hold.json"}


_snap = threading.Lock()


def snapshot(src: Path, dst: Path, fresh_s: float = 1200, biggest: int = 400 << 20) -> Path:
    """The server's own memory (follows, reading places, quotes, calendar, chats...) as a folder that can be copied while everything
    runs: databases through SQLite's own backup, so none is caught half written. The server's keys and accounts are not in it (they go sealed)."""
    with _snap:
        return _snapshot(src, dst, fresh_s, biggest)


def _snapshot(src: Path, dst: Path, fresh_s: float, biggest: int) -> Path:
    mark = dst / ".made"
    if mark.is_file() and time.time() - mark.stat().st_mtime < fresh_s:
        return dst
    dst.mkdir(parents=True, exist_ok=True)
    os.chmod(dst, 0o700)
    want = set()
    for p in [*src.glob("*.json"), *src.glob("*.db"), *(x for d in ("books-state", "lyrics", "aichats") for x in (src / d).rglob("*") if x.is_file())]:
        try:
            st = p.stat()
        except OSError:                                  # deleted a moment ago
            continue
        if p.name in SEALED or p.name.startswith(".") or st.st_size > biggest:
            continue
        out = dst / p.relative_to(src)
        want.add(out)
        changed = st.st_mtime
        if p.suffix == ".db":                            # new rows wait in the -wal file; the database itself still looks old
            try:
                changed = max(changed, p.with_name(p.name + "-wal").stat().st_mtime)
            except OSError:
                pass
        if out.is_file() and int(out.stat().st_mtime) == int(changed) and (p.suffix == ".db" or out.stat().st_size == st.st_size):
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name("." + out.name + ".tmp")
        try:
            if p.suffix == ".db":
                tmp.unlink(missing_ok=True)
                a, b = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=20), sqlite3.connect(tmp)
                try:
                    a.backup(b)
                finally:
                    a.close()
                    b.close()
            else:
                shutil.copyfile(p, tmp)
            os.utime(tmp, (changed, changed))
            os.chmod(tmp, 0o600)
            tmp.replace(out)
        except (OSError, sqlite3.Error):
            tmp.unlink(missing_ok=True)                  # this one next time; the older copy stays
    for p in dst.rglob("*"):
        if p.is_file() and p not in want and p != mark:
            p.unlink()
    mark.touch()
    return dst


def _bring(src: Path, dst: Path) -> None:
    """Copy of `src` over `dst`; a different file that is in the way is kept as *.before-spare."""
    for p in src.rglob("*") if src.is_dir() else []:
        if not p.is_file() or p.name.startswith("."):
            continue
        out = dst / p.relative_to(src)
        st = p.stat()
        if out.is_file():
            o = out.stat()
            if o.st_size == st.st_size and int(o.st_mtime) == int(st.st_mtime):
                continue
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name("." + out.name[:200] + ".tmp")   # complete first: a full disk must not cost the file that is there
        try:
            shutil.copy2(p, tmp)
            if out.is_file():
                kept = out.with_name(out.name + ".before-spare")
                os.replace(out, kept)
                if out.suffix == ".db":                  # its newest rows can be in these; under this name SQLite finds them
                    for x in ("-wal", "-journal"):
                        beside = out.with_name(out.name + x)
                        if beside.exists():
                            os.replace(beside, kept.with_name(kept.name + x))
                        else:
                            kept.with_name(kept.name + x).unlink(missing_ok=True)
            if out.suffix == ".db":
                for x in ("-wal", "-shm", "-journal"):
                    out.with_name(out.name + x).unlink(missing_ok=True)
            os.replace(tmp, out)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise


def close() -> dict[str, Any]:
    had = OFFER.exists()
    OFFER.unlink(missing_ok=True)
    return {"message": "The spare can no longer copy this server. What it already has stays there." if had else "There was no spare."}


def page(address: str = "") -> dict[str, Any]:
    d = jsonfile.load(OFFER, {}) or {}
    me = jsonfile.load(MINE, {}) or {}
    t = lambda x: time.strftime("%d %b %H:%M", time.localtime(x)) if x else "never"  # noqa: E731
    if me.get("address"):
        return {"role": "This computer is the spare of " + me.get("main", me["address"]), "state": "IN CHARGE since " + t(me["taken"]) if me.get("taken") else "main server GONE since " + t(me["ok_at"]) if me.get("missed", 0) >= GONE_AFTER else "waiting",
                "last": t(me.get("ok_at")), "line": me.get("line", "")}
    if not d:
        return {"role": "No spare computer yet", "state": "nothing is copied", "last": "never", "line": ""}
    old = time.time() - d["seen"] > 3 * 3600
    return {"role": f"Spare: {d.get('name') or 'not seen yet'}", "state": "waiting for its first visit" if not d["seen"] else "NOT SEEN LATELY" if old else "copying", "last": t(d["seen"]), "line": ""}


def alerts() -> list[dict[str, str]]:
    d, me = jsonfile.load(OFFER, {}) or {}, jsonfile.load(MINE, {}) or {}
    out = []
    if d.get("seen") and time.time() - d["seen"] > 2 * 86400:
        out.append({"id": f"spare:{d['seen']}", "x": f"The spare server {d.get('name') or ''} has not copied anything for {int((time.time() - d['seen']) // 86400)} days."})
    if me.get("missed", 0) >= GONE_AFTER and not me.get("taken"):
        out.append({"id": "spare:gone", "x": "The main Homelab server does not answer. This spare can take its place: agent.py spare-take"})
    return out


# ------------------------------------------------------------------ on the spare
def remember(address: str, code: str, box: Path, library: list[str] | None = None) -> dict[str, Any]:
    peer = peer_sync.Peer(address, code)
    info = peer.info()
    box.mkdir(parents=True, exist_ok=True)
    os.chmod(box, 0o700)
    jsonfile.save(MINE, {"address": address, "code": code, "box": str(box), "library": library or [], "main": info.get("name", ""), "ok_at": 0, "missed": 0, "taken": 0}, private=True)
    return info


def visit(kinds: tuple[str, ...] = (), peer: Any = None, log: Callable[[str], None] = print) -> dict[str, Any]:  # noqa: ANN401
    """One round of copying. The sealed settings are replaced only by a complete new file, and the 7 last different ones stay."""
    me = jsonfile.load(MINE, {}) or {}
    if not me.get("address"):
        raise ValueError("this computer is not a spare yet: agent.py spare <address> <code>")
    if me.get("taken"):
        return {"line": "this computer is in charge, nothing to copy"}
    box, news = Path(me["box"]), {}
    try:
        peer = peer or peer_sync.Peer(me["address"], me["code"])
        info = peer.info()
        blob = peer.identity()
        if len(blob) < 100:
            raise peer_sync.PeerError("the settings came back empty")
        keep = box / "identity"
        keep.mkdir(parents=True, exist_ok=True)
        tmp = keep / (IDENTITY + ".tmp")
        tmp.write_bytes(blob)
        os.chmod(tmp, 0o600)
        old = keep / IDENTITY
        if old.exists():
            day = time.strftime("%Y%m%d", time.localtime(old.stat().st_mtime))
            shutil.copy2(old, keep / f"{day}-{IDENTITY}")      # a copy: there is never a moment without the settings
            for x in sorted(keep.glob(f"*-{IDENTITY}"))[:-7]:
                x.unlink()
        os.replace(tmp, old)
        got = failed = size = 0
        for cat, c in (info.get("categories") or {}).items():
            if not c.get("files") or (cat.startswith("library-") and cat.removeprefix("library-") not in kinds):
                continue
            if not re.fullmatch(r"[a-z_-]{1,40}", cat):
                continue
            r = peer_sync.pull_category(peer, cat, box / "data" / cat)
            got, failed, size = got + r["copied"], failed + r["failed"], size + r["bytes"]
        news.update(ok_at=int(time.time()), missed=0, main=info.get("name", me.get("main")), version=info.get("version", ""), line=f"{got} new files, {size / 1e6:.0f} MB" + (f", {failed} failed" if failed else ""))
    except (peer_sync.PeerError, OSError, ValueError) as e:
        news.update(missed=me.get("missed", 0) + 1, line=f"no copy: {e}"[:200])
    # Read again: `spare-take` (another process) may have put this computer in charge while the copy was running.
    me = {**(jsonfile.load(MINE, {}) or me), **news}
    jsonfile.save(MINE, me, private=True)
    log(me["line"])
    return me


def take(install: Callable[[dict[str, bytes]], Any], roots: dict[str, Path], still_there: Callable[[str], bool], force: bool = False) -> dict[str, Any]:
    """Become the Homelab. `install` writes the settings, `roots` = where this computer keeps each kind of data."""
    import fleet_export
    me = jsonfile.load(MINE, {}) or {}
    if not me.get("ok_at"):
        raise ValueError("there is no copy to use yet")
    if me.get("taken"):
        raise ValueError("this computer is already in charge")
    if not force and still_there(me["address"]):
        raise ValueError("the main server still answers. Turn it off first: two servers with the same keys would work against each other.")
    box = Path(me["box"])
    _, pin = peer_sync.split_code(me["code"])
    files = fleet_export.import_bundle(box / "identity" / IDENTITY, pin)     # fails here if the copy is damaged, before anything changes
    for cat, root in roots.items():
        _bring(box / "data" / cat, root)
    install(files)
    me["taken"] = int(time.time())
    jsonfile.save(MINE, me, private=True)
    return {"message": "This computer is now the Homelab."}


def answers(address: str) -> bool:
    """Is a Homelab server alive at that address?"""
    import urllib.error
    import urllib.request
    try:
        urllib.request.urlopen(f"http://{address}/lan/hello", timeout=6).close()  # noqa: S310 - the owner's own server
        return True
    except urllib.error.HTTPError:
        return True
    except OSError:
        return False


def job() -> dict[str, Any]:
    """On the spare, every 30 minutes."""
    me = jsonfile.load(MINE, {}) or {}
    return {"line": visit(tuple(me.get("library") or ()))["line"]} if me.get("address") and not me.get("taken") else {"line": "not a spare"}


def back() -> dict[str, Any]:
    me = jsonfile.load(MINE, {}) or {}
    if not me.get("taken"):
        raise ValueError("this computer is not in charge")
    me.update(taken=0, missed=0)
    jsonfile.save(MINE, me, private=True)
    return {"message": "This computer waits as a spare again."}
