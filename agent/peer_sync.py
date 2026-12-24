"""Direct server-to-server sync over the local network (owner request, 2026-11-11: "add the ability
to sync the new linux homelab server to this pc's homelab server over p2p wifi").

No external drive, no internet, no cloud in between: the NEW server pulls straight from the OLD one
over whatever local link joins them - the home router, or a hotspot one of the two makes when there
is no router ("p2p"). It is the same move as `migrate_pack` (identity + this server's own data), and
it can be run again and again: only files that are new or changed are fetched, so it also works as a
keep-in-step sync while both servers are still alive.

How it is kept safe:
  * **Closed unless opened.** The old server answers nothing here until its owner runs
    `agent.py peer-offer`, and only for the hours that offer names (`peer-offer.json`, read on each
    request - no restart). `agent.py peer-offer --close` ends it at once.
  * **Never through the tunnel.** `secure.Gate._call_app` refuses `/v1/peer` from the internet side.
  * **Encrypted and authenticated** like every app: the same sealed `/x` envelope, with its own
    key (`peer-token.txt`, scope "peer", reaching only `/v1/peer`). The key never travels.
  * **One code per offer.** The code the owner types on the new server is that key plus a pin made
    fresh for each offer, so a code from last month opens nothing.
  * **Paths cannot escape.** Both sides check every relative path against its root.
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import os
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

import jsonfile
from secure import Channel

OFFER_NAME = "peer-offer.json"
PIECE = 4 * 1024 * 1024
PART = ".syncing"
LIBRARY_KINDS = ("movies", "music", "books")


# ---------------------------------------------------------------------------- the offer (old server)

def _pin_hash(pin: str) -> str:
    return hashlib.sha256(b"homelab-peer-pin/" + pin.encode()).hexdigest()


def open_offer(path: Path, hours: float, protect: Callable[[Path], None] | None = None) -> str:
    """Opens the window and returns the fresh pin (shown once, kept only as a hash)."""
    pin = secrets.token_hex(4)
    jsonfile.save(path, {"until": int(time.time() + max(0.1, min(float(hours), 72.0)) * 3600), "pin": _pin_hash(pin)}, private=True)
    if protect:
        try:
            protect(path)
        except OSError:
            pass
    return pin


def close_offer(path: Path) -> bool:
    try:
        path.unlink()
        return True
    except OSError:
        return False


def offer_until(path: Path) -> int:
    """When the open offer ends (epoch seconds), 0 if there is none."""
    try:
        until = int((jsonfile.load(path, {}) or {}).get("until", 0))
    except (OSError, ValueError, TypeError):
        return 0
    return until if until > time.time() else 0


def offer_accepts(path: Path, pin: str) -> bool:
    try:
        o = jsonfile.load(path, {}) or {}
        return int(o.get("until", 0)) > time.time() and hmac.compare_digest(str(o.get("pin", "")), _pin_hash(pin or ""))
    except (OSError, ValueError, TypeError):
        return False


def make_code(token: str, pin: str) -> str:
    return f"{token}.{pin}"


def split_code(code: str) -> tuple[str, str]:
    token, _, pin = code.strip().rpartition(".")
    if len(token) < 24 or not pin:
        raise ValueError("that is not a sync code (copy the whole thing `agent.py peer-offer` printed)")
    return token, pin


# ---------------------------------------------------------------------------- files, both sides

def safe_join(root: Path, rel: str) -> Path:
    """`root/rel`, or ValueError if that would land anywhere outside `root`."""
    rel = (rel or "").replace("\\", "/")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." or ":" in p or p.startswith("~") for p in parts) or rel.startswith("/"):
        raise ValueError(f"bad path: {rel!r}")
    out = root.joinpath(*parts)
    base = root.resolve()
    real = out.resolve()
    if real != base and base not in real.parents:
        raise ValueError(f"bad path: {rel!r}")
    return out


def list_files(root: Path) -> list[dict[str, Any]]:
    """Every file under `root` as {"p": relative path, "s": size, "m": mtime}. Hidden folders and
    half-written files are left out, the same way `migrate_pack.copy_tree_incremental` leaves them."""
    out: list[dict[str, Any]] = []
    if not root.is_dir():
        return out
    for dirpath, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith((".", "$")))
        for name in sorted(files):
            if name.endswith((PART, ".migrating")):
                continue
            f = Path(dirpath) / name
            try:
                st = f.stat()
            except OSError:
                continue
            out.append({"p": f.relative_to(root).as_posix(), "s": st.st_size, "m": int(st.st_mtime)})
    return out


def read_piece(root: Path, rel: str, offset: int, length: int) -> bytes:
    f = safe_join(root, rel)
    if not f.is_file():
        raise FileNotFoundError(rel)
    with f.open("rb") as fh:
        fh.seek(max(0, int(offset)))
        return fh.read(max(0, min(int(length), PIECE)))


def is_current(dest: Path, size: int, mtime: int) -> bool:
    """Already here: same size and not older than the other side's copy."""
    try:
        st = dest.stat()
    except OSError:
        return False
    return dest.is_file() and st.st_size == size and int(st.st_mtime) >= mtime


# ---------------------------------------------------------------------------- the puller (new server)

class PeerError(Exception):
    pass


class Peer:
    """Talks to the old server's `/v1/peer` over the sealed envelope."""

    def __init__(self, address: str, code: str, timeout: float = 60.0) -> None:
        address = address.strip().rstrip("/")
        if "://" not in address:
            address = "http://" + address
        self.url = address
        token, self.pin = split_code(code)
        self.channel = Channel(token)
        self.timeout = timeout

    def call(self, path: str, **query: Any) -> bytes:
        query["pin"] = self.pin
        full = path + "?" + urllib.parse.urlencode(query)
        last: Exception | None = None
        for attempt in range(4):
            nonce, blob = self.channel.seal_request("GET", full)
            req = urllib.request.Request(self.url + "/x", data=blob, method="POST", headers={"content-type": "application/octet-stream"})
            try:
                raw = urllib.request.urlopen(req, timeout=self.timeout).read()  # noqa: S310 - the owner's own address
            except urllib.error.HTTPError as e:
                detail = ""
                try:
                    detail = str(json.loads(e.read() or b"{}").get("detail", ""))
                except ValueError:
                    pass
                if detail == "clock":
                    raise PeerError("the two computers' clocks disagree by more than a few minutes - set the date and time on both, then try again") from e
                raise PeerError("the other server did not accept the code (wrong code, or it is not running the version with peer sync)") from e
            except (OSError, http.client.HTTPException) as e:      # HTTPException: the link dropped inside an answer
                last = e
                time.sleep(1.5 * (attempt + 1))
                continue
            try:
                status, _ctype, body = self.channel.open_response(nonce, raw)
            except Exception as e:  # noqa: BLE001 - wrong key / not an agent at that address
                raise PeerError("the answer could not be read - wrong code, or that address is not the Homelab server") from e
            if status >= 400:
                try:
                    detail = str(json.loads(body or b"{}").get("detail", ""))
                except ValueError:
                    detail = ""
                raise PeerError(detail or f"the other server answered {status}")
            return body
        raise PeerError(f"cannot reach {self.url} ({last}) - are both on the same Wi-Fi, and is the address right?")

    def info(self) -> dict[str, Any]:
        return json.loads(self.call("/v1/peer/info"))

    def identity(self) -> bytes:
        return self.call("/v1/peer/identity")

    def files(self, cat: str) -> list[dict[str, Any]]:
        return list(json.loads(self.call("/v1/peer/list", cat=cat)).get("files") or [])

    def piece(self, cat: str, rel: str, offset: int, length: int) -> bytes:
        return self.call("/v1/peer/read", cat=cat, p=rel, offset=offset, length=length)


def pull_category(peer: Any, cat: str, dest_root: Path, log: Callable[[str], None] | None = None) -> dict[str, int]:  # noqa: ANN401 - a Peer, or a test double
    """Fetches what `dest_root` is missing of one category. Nothing here is ever deleted. A file cut
    off half way carries on from where it stopped the next time, if it is still the same file over there."""
    copied = skipped = failed = moved = 0
    for entry in peer.files(cat):
        rel, size, mtime = str(entry.get("p", "")), int(entry.get("s", 0)), int(entry.get("m", 0))
        try:
            dest = safe_join(dest_root, rel)
        except ValueError:
            failed += 1
            continue
        if is_current(dest, size, mtime):
            skipped += 1
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + PART)
        try:
            st = part.stat() if part.is_file() else None
            got = st.st_size if st and st.st_size <= size and int(st.st_mtime) == mtime else 0
            try:
                with part.open("r+b" if got else "wb") as fh:
                    fh.seek(got)
                    while got < size:
                        data = peer.piece(cat, rel, got, min(PIECE, size - got))
                        if not data:
                            raise PeerError("the file changed on the other server while it was being fetched")
                        fh.write(data)
                        got += len(data)
            except BaseException:
                os.utime(part, (mtime, mtime))      # which version this half is of, for the next run
                raise
            os.replace(part, dest)
            if mtime:
                os.utime(dest, (mtime, mtime))
        except (PeerError, OSError) as e:
            failed += 1
            if log:
                log(f"  ! {rel}: {e}")
            continue
        copied += 1
        moved += size
        if log:
            log(f"  {rel}")
    return {"copied": copied, "already_there": skipped, "failed": failed, "bytes": moved}


# ---------------------------------------------------------------------------- config from another OS

_WIN_PATH = r'''["'][A-Za-z]:[\\/]'''
_POSIX_PATH = r'''["']/[^"'/]'''


def merge_config(old: str, mine: str, windows_here: bool) -> tuple[str, list[str]]:
    """The old server's config.toml made fit for THIS machine: everything the old one says, except
    folders that only exist over there. `[library]` is always this server's own (its drives are its
    own); any other line pointing at a path of the other operating system is swapped for this
    server's line of the same name, or switched off with a note. Returns (text, what was changed)."""
    import re

    def table(text: str, name: str) -> str:
        m = re.search(rf"(?ms)^\[{re.escape(name)}\]\s*\n.*?(?=^\[|\Z)", text)
        return m.group(0) if m else ""

    notes: list[str] = []
    out = old
    theirs_lib, my_lib = table(old, "library"), table(mine, "library")
    if theirs_lib:
        out = out.replace(theirs_lib, "")
        notes.append("[library]: kept this server's own folders" if my_lib else "[library]: dropped (the old server's folders do not exist here) - set it in config.toml")
    foreign = re.compile(_POSIX_PATH if windows_here else _WIN_PATH)
    my_top = {}
    first_table = re.search(r"(?m)^\s*\[", mine)
    for line in mine[:first_table.start() if first_table else len(mine)].splitlines():
        m = re.match(r"\s*([A-Za-z0-9_-]+)\s*=", line)
        if m:
            my_top[m.group(1)] = line
    lines, in_table = [], False
    for line in out.splitlines():
        if re.match(r"\s*\[", line):
            in_table = True
        m = re.match(r"\s*([A-Za-z0-9_-]+)\s*=", line)
        if m and not line.lstrip().startswith("#") and foreign.search(line):
            key = m.group(1)
            if not in_table and key in my_top:
                lines.append(my_top[key])
                notes.append(f"{key}: kept this server's own value")
            else:
                lines.append("# (old server's path, not valid here) " + line.strip())
                notes.append(f"{key}: switched off - it pointed at a folder on the old server")
            continue
        lines.append(line)
    text = "\n".join(lines).rstrip() + "\n"
    if my_lib:
        text += "\n" + my_lib.rstrip() + "\n"
    return text, notes


# --------------------------------------------------------------------------- status helpers
def peer_size_text(n: int) -> str:
    """A file size in plain words for a peer-sync file row."""
    v = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if v < 1024 or unit == "GB":
            return f"{v:.0f} {unit}" if unit in ("B", "KB") else f"{v:.1f} {unit}"
        v /= 1024
    return f"{v:.1f} GB"


def file_line(entry: dict[str, Any]) -> str:
    """One line for a peer-sync file: path and size."""
    e = entry or {}
    return f"{e.get('p') or '?'} - {peer_size_text(int(e.get('s') or 0))}"


def pull_line(result: dict[str, Any]) -> str:
    """One line for a peer-sync pull: copied / already there / failed and bytes moved."""
    r = result or {}
    return (f"{int(r.get('copied') or 0)} copied, {int(r.get('already_there') or 0)} already there, "
            f"{int(r.get('failed') or 0)} failed - {peer_size_text(int(r.get('bytes') or 0))}")


def code_mask(code: str) -> str:
    """A sync code shortened for a status row, never printed in full."""
    c = str(code or "")
    return c[:8] + "…" if len(c) > 8 else (c or "none")


def offer_state(until: int, now: float | None = None) -> str:
    """A plain word for whether a peer offer is still open."""
    end = int(until or 0)
    if not end:
        return "closed"
    return "open" if end > (time.time() if now is None else now) else "expired"
