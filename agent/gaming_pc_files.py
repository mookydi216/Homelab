"""Read-only file access on the paired gaming PC, through its LAN helper.

The gaming PC's helper (tools/gaming-pc/helper.ps1) answers on 192.168.x.x:8795 with a token the owner paired once.
This module turns those folders into ordinary file-manager roots, so the phone's existing Files screen can browse,
search, read and download them over the homelab connection (home Wi-Fi / Tailscale) like any other root. Nothing here
can write to the PC: the roots are created with writable=False, so every write route is refused by file_manager.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import gaming_pc as gp
from file_manager import FileError, Root
from server_config import CONFIG_PATH

PREFIX = "gpc:"
PIECE = 4 * 1024 * 1024
_STATE_PATH = CONFIG_PATH.parent / "gaming-pc.json"
_CACHE: dict[str, Any] = {"key": "", "at": 0.0, "roots": [], "info": {}}


class GamingPcFilesError(FileError):
    """A file-manager error that carries an HTTP status (the helper may answer 404 / 409 / 502)."""

    def __init__(self, msg: str, status: int = 409) -> None:
        super().__init__(msg)
        self.status = status


def _state() -> gp.GamingPC:
    """Load the pairing fresh each call: pairing from the phone replaces the token in gaming-pc.json."""
    return gp.GamingPC(_STATE_PATH)


def _key(st: gp.GamingPC) -> str:
    return f"{st.cfg.get('host', '')}|{str(st.cfg.get('token', ''))[:8]}"


def paired() -> bool:
    st = _state()
    return bool(st.cfg.get("host") and st.cfg.get("token"))


def is_root(root_id: str) -> bool:
    return str(root_id or "").startswith(PREFIX)


def _unwrap(root_id: str) -> str:
    return str(root_id or "")[len(PREFIX):] if is_root(root_id) else str(root_id or "")


def _request(path: str, params: dict[str, Any] | None = None, timeout: float = 6.0, *, raw: bool = False) -> Any:  # noqa: ANN401
    st = _state()
    if not st.cfg.get("host") or not st.cfg.get("token"):
        raise GamingPcFilesError("Pair the gaming PC first (Server > Gaming PC), then its files show up here")
    query = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
    url = st._url(path) + ("?" + urllib.parse.urlencode(query) if query else "")
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + str(st.cfg["token"]),
                                               "User-Agent": "Homelab/2.97"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - LAN address from the pairing
            data = r.read(PIECE + 1024 * 1024 if raw else 4 * 1024 * 1024)
            headers = {str(k).lower(): str(v) for k, v in r.headers.items()}
            return (data, headers) if raw else (json.loads(data) if data.strip() else {})
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            body = e.read(64 * 1024)
            if body.strip():
                detail = str((json.loads(body) or {}).get("error", ""))
        except Exception:  # noqa: BLE001
            pass
        raise GamingPcFilesError(detail or f"the PC helper answered {e.code}", e.code) from None
    except (OSError, ValueError) as e:
        raise GamingPcFilesError("the gaming PC isn't answering (is it awake and on this Wi-Fi?)") from e


def roots() -> list[Root]:
    """The PC's folders as file-manager roots. A sleeping / unpaired PC simply contributes no roots."""
    st = _state()
    if not st.cfg.get("host") or not st.cfg.get("token"):
        _CACHE.update(key="", roots=[], info={})
        return []
    key = _key(st)
    if _CACHE["key"] == key and time.time() - _CACHE["at"] < 30:
        return list(_CACHE["roots"])
    try:
        data = _request("/files/roots", timeout=3)
    except FileError:
        _CACHE.update(key=key, at=time.time(), roots=[], info={})
        return []
    out: list[Root] = []
    info: dict[str, dict[str, Any]] = {}
    for row in data.get("roots") or []:
        raw_id = str(row.get("id") or "").strip()
        if not raw_id:
            continue
        rid = PREFIX + raw_id
        name = str(row.get("name") or "Gaming PC").strip()
        if "gaming" not in name.lower():
            name = "Gaming PC · " + name
        info[rid] = {"exists": bool(row.get("exists", True)), "total": row.get("total") or 0,
                     "free": row.get("free") or 0, "kind": row.get("kind") or "folder"}
        out.append(Root(rid, name, Path("gaming-pc") / raw_id, "gamingpc", False,
                        extra={"helper_id": raw_id, **info[rid]}))
    _CACHE.update(key=key, at=time.time(), roots=out, info=info)
    return out


def info(root_id: str) -> dict[str, Any] | None:
    return _CACHE.get("info", {}).get(root_id)


def refresh() -> None:
    _CACHE.update(at=0.0)


def status() -> dict[str, Any]:
    """For the Files screen: is the PC paired / awake, and which roots did it offer?"""
    st = _state()
    have = bool(st.cfg.get("host") and st.cfg.get("token"))
    out: dict[str, Any] = {"paired": have, "online": bool(have and st.online()),
                           "host": str(st.cfg.get("host") or ""), "name": str(st.cfg.get("name") or "Gaming PC")}
    try:
        out["roots"] = [r.public() for r in roots()]
    except Exception:  # noqa: BLE001 - status must not break the files screen
        out["roots"] = []
    return out


def _helper_ids(root_ids: list[str]) -> list[str]:
    ids = [_unwrap(r) for r in root_ids if is_root(r)]
    if ids:
        return ids
    return [r.extra.get("helper_id", _unwrap(r.id)) for r in roots()]


def _csv(ids: list[str]) -> str:
    return ",".join(ids)


def list_dir(root: str, path: str, sort: str, desc: bool, hidden: bool, kind: str = "") -> dict[str, Any]:
    data = _request("/files/list", {"root": _unwrap(root), "path": path, "sort": sort,
                                    "desc": 1 if desc else 0, "hidden": 1 if hidden else 0, "kind": kind}, 15)
    entries = []
    for row in data.get("entries") or []:
        entries.append({"name": str(row.get("name") or ""), "dir": bool(row.get("dir")),
                        "size": int(row.get("size") or 0), "mtime": int(row.get("mtime") or 0),
                        "kind": str(row.get("kind") or "other")})
    return {"root": root, "path": data.get("path", path), "entries": entries}


def stat(root: str, path: str) -> dict[str, Any]:
    data = _request("/files/stat", {"root": _unwrap(root), "path": path}, 10)
    return {**data, "root": root, "path": data.get("path", path)}


def folder_info(root: str, path: str) -> dict[str, Any]:
    data = _request("/files/folder", {"root": _unwrap(root), "path": path}, 20)
    return {**data, "root": root, "path": data.get("path", path)}


def search(query: str, root_ids: list[str], kind: str = "", limit: int = 200, offset: int = 0,
           within: str = "") -> tuple[list[dict[str, Any]], int, int]:
    ids = _helper_ids(root_ids)
    if not ids:
        return [], 0, offset
    # A whole-drive root (C:/D:/...) is a recursive scan and can take tens of seconds; give it room.
    data = _request("/files/search", {"root": _csv(ids), "path": within, "q": query, "kind": kind,
                                      "limit": limit, "offset": offset}, 90)
    rows = []
    for row in data.get("results") or []:
        rid = str(row.get("root") or ids[0])
        if not is_root(rid):
            rid = PREFIX + rid
        rows.append({**row, "root": rid})
    return rows, int(data.get("total") or len(rows)), int(data.get("offset") or offset)


def find_name(query: str, root: str, within: str, limit: int) -> list[dict[str, Any]]:
    rows, _, _ = search(query, [root], within=within, limit=limit)
    return rows


def read(root: str, path: str, offset: int, length: int) -> tuple[bytes, dict[str, str]]:
    n = max(1, min(int(length), PIECE))
    data, headers = _request("/files/read", {"root": _unwrap(root), "path": path, "offset": max(0, int(offset)),
                                             "length": n}, 40, raw=True)
    name = path.rstrip("/").rsplit("/", 1)[-1] or "file"
    safe_headers = {"x-file-size": headers.get("x-file-size", ""),
                    "x-file-name": headers.get("x-file-name", urllib.parse.quote(name, safe="")),
                    "accept-ranges": "bytes"}
    return data, safe_headers
