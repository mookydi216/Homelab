"""The old server's side of direct server-to-server sync - see `peer_sync.py` for the whole design.
Reachable only with the peer key (scope "peer"), only while an offer is open, never via the tunnel."""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request, Response

import fleet_export
import migrate_pack
import peer_sync
import server_app
import spare_server
from server_app import app, auth, library
from version import __version__


def _open(request: Request, pin: str) -> None:
    if request.headers.get("x-device-kind", "") != "peer":
        raise HTTPException(403, "only another Homelab server, with a sync code, may ask for this")
    if not peer_sync.offer_accepts(server_app.PEER_OFFER_PATH, pin) and not spare_server.accepts(pin, request.headers.get("x-device-name", "")):
        raise HTTPException(403, "no sync is open on this server: run `agent.py peer-offer` there and use the new code it prints")


def _roots() -> dict[str, list[Path]]:
    """Category -> its folders here. The server's own data has one each; a library kind may have several."""
    out: dict[str, list[Path]] = {name: [Path(root)] for name, root in migrate_pack.data_roots(server_app).items()}
    if spare_server.OFFER.exists():        # a standing spare also gets what this server remembers (follows, calendar, quotes...)
        out["state"] = [spare_server.snapshot(server_app.CONFIG_PATH.parent, server_app.CONFIG_PATH.parent / "spare-snapshot")]
    for kind in peer_sync.LIBRARY_KINDS:
        out["library-" + kind] = [Path(d) for d in library.dirs.get(kind, [])]
    return out


def _listing(folders: list[Path]) -> list[dict[str, Any]]:
    """One list for a category. With several folders (two books folders, say) the same relative
    path could exist twice: the first folder wins, and each entry remembers which folder it is in."""
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for i, root in enumerate(folders):
        for f in peer_sync.list_files(root):
            if f["p"] not in seen:
                seen.add(f["p"])
                out.append({**f, "r": i})
    return out


@app.get("/v1/peer/info", dependencies=[Depends(auth)])
async def peer_info(request: Request, pin: str = "") -> dict[str, Any]:
    _open(request, pin)

    def build() -> dict[str, Any]:
        cats = {}
        for cat, folders in _roots().items():
            files = _listing(folders)
            cats[cat] = {"files": len(files), "bytes": sum(f["s"] for f in files)}
        return {"name": server_app.NAME, "version": __version__, "until": peer_sync.offer_until(server_app.PEER_OFFER_PATH), "categories": cats}
    return await asyncio.to_thread(build)


@app.get("/v1/peer/identity", dependencies=[Depends(auth)])
async def peer_identity(request: Request, pin: str = "") -> Response:
    """The fleet identity, sealed a second time with this offer's pin (on top of the envelope)."""
    _open(request, pin)
    import cli_admin  # the one list of identity files; imported late, it is a CLI module

    def build() -> bytes:
        with tempfile.TemporaryDirectory() as t:
            out = Path(t) / "fleet.hlfe"
            fleet_export.export_bundle(cli_admin._FLEET_PATHS, out, pin)
            return out.read_bytes()
    return Response(await asyncio.to_thread(build), media_type="application/octet-stream")


@app.get("/v1/peer/list", dependencies=[Depends(auth)])
async def peer_list(request: Request, cat: str = "", pin: str = "") -> dict[str, Any]:
    _open(request, pin)

    def build() -> list[dict[str, Any]]:
        roots = _roots()
        if cat not in roots:
            raise HTTPException(404, f"this server has no '{cat}' to sync")
        return _listing(roots[cat])
    return {"files": await asyncio.to_thread(build)}


@app.get("/v1/peer/read", dependencies=[Depends(auth)])
async def peer_read(request: Request, cat: str = "", p: str = "", offset: int = 0, length: int = peer_sync.PIECE, pin: str = "") -> Response:
    _open(request, pin)

    def read() -> bytes:
        for root in _roots().get(cat) or []:
            try:
                return peer_sync.read_piece(root, p, offset, length)
            except FileNotFoundError:
                continue
        raise FileNotFoundError(p)
    try:
        data = await asyncio.to_thread(read)
    except ValueError as e:
        raise HTTPException(400, "bad path") from e
    except OSError as e:
        raise HTTPException(404, "that file is not there any more") from e
    return Response(data, media_type="application/octet-stream")
