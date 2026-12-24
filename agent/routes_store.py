"""Extras store (2026-12-07): the catalog the phone app's Extras store shows, and a way to share new extras.

  GET    /v1/extras               {extras: [{...manifest, source: builtin|shared, sha}]}
  POST   /v1/extras/check  {..}   {ok, errors, warnings}            (any paired device; nothing is saved)
  POST   /v1/extras        {..}   {extra}                           (manager devices; saved to the shared folder)
  DELETE /v1/extras/{id}                                            (manager; shared ones only)

Built-in extras live in agent/extras_builtin/, shared ones in ~/homelab/extras/ (config [extras] dir). Every file is
checked with extras_format.validate() on the way in and again when listed, so a hand-copied broken file is skipped,
not shown. Nothing here touches the internet.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException

import extras_format as xf
from server_app import CFG, app, auth, manager_auth

BUILTIN = Path(__file__).resolve().parent / "extras_builtin"
SHARED = Path(str((CFG.get("extras") or {}).get("dir") or Path.home() / "homelab" / "extras")).expanduser()


def catalog(builtin: Path = BUILTIN, shared: Path = SHARED) -> list[dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for src, folder in (("builtin", builtin), ("shared", shared)):
        if not folder.is_dir():
            continue
        for f in sorted(folder.glob("*.json")):
            try:
                raw = f.read_bytes()
                obj = json.loads(raw)
            except (OSError, ValueError):
                continue
            if xf.validate(obj)[0]:
                continue
            out[obj["id"]] = {**obj, "source": src, "sha": hashlib.sha256(raw).hexdigest()[:16]}   # shared wins over builtin
    return sorted(out.values(), key=lambda e: (e["type"], e["name"].lower()))


def save(obj: dict[str, Any], shared: Path = SHARED) -> dict[str, Any]:
    errors, _ = xf.validate(obj)
    if errors:
        raise ValueError("; ".join(errors))
    shared.mkdir(parents=True, exist_ok=True)
    dst = shared / f"{obj['id']}.json"
    tmp = dst.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, dst)
    return {**obj, "source": "shared"}


@app.get("/v1/extras", dependencies=[Depends(auth)])
async def extras_list() -> Any:  # noqa: ANN401
    return {"extras": await asyncio.to_thread(catalog), "format": xf.FORMAT}


@app.post("/v1/extras/check", dependencies=[Depends(auth)])
async def extras_check(body: dict[str, Any]) -> Any:  # noqa: ANN401
    errors, warnings = xf.validate(body)
    return {"ok": not errors, "errors": errors, "warnings": warnings}


@app.post("/v1/extras", dependencies=[Depends(manager_auth)])
async def extras_share(body: dict[str, Any]) -> Any:  # noqa: ANN401
    try:
        return {"extra": await asyncio.to_thread(save, body)}
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.delete("/v1/extras/{xid}", dependencies=[Depends(manager_auth)])
async def extras_delete(xid: str) -> Any:  # noqa: ANN401
    if not xf.ID_RE.match(xid):
        raise HTTPException(400, "bad id")
    f = SHARED / f"{xid}.json"
    if not f.exists():
        raise HTTPException(404, "only shared extras can be removed (built-in ones ship with the server)")
    f.unlink()
    return {}
