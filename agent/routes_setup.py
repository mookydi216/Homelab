"""Setup wizard (K): one checklist, live pass/fail against the server's real state, instead of a
guide to read and cross off by hand. Every check reads something that already exists elsewhere
(the web password's key file, the tunnel, the device list, backup plans, the retro library) - this
module adds no new state of its own.
"""

from __future__ import annotations

from typing import Any

from fastapi import Depends

import tailscale as tailscale_mod

from server_app import (
    CFG, PORT, WEB_KEY_PATH, app, auth, backup_plans, retro_library, security, seen, tunnel,
)


def _check(ok: bool, label: str, detail: str, fix: str = "", fix_link: str = "", optional: bool = False) -> dict[str, Any]:
    return {"ok": ok, "label": label, "detail": detail, "fix": fix, "fix_link": fix_link, "optional": optional}


@app.get("/v1/setup/checklist", dependencies=[Depends(auth)])
async def setup_checklist() -> Any:  # noqa: ANN401
    ts = tailscale_mod.resolve(str(CFG.get("tailscale_url", "")), PORT)
    away = bool(tunnel.url) or bool(ts)
    items = [
        _check(WEB_KEY_PATH.exists(), "Web password set",
              "Lets you open the browser UI and pair devices with just a password." if WEB_KEY_PATH.exists()
              else "No web password yet - the browser UI is off.",
              fix="Set one: agent.py webpassword (or from a paired phone)."),
        _check(away, "Reachable away from home",
              f"Tunnel: {tunnel.url}" if tunnel.url else (f"Tailscale: {ts}" if ts else "No tunnel and no Tailscale configured."),
              fix="A Cloudflare quick tunnel starts on its own; for a fixed address set tailscale_url in config.toml."),
        _check(bool(security.devices()), "A manager device is paired",
              f"{len(security.devices())} device(s) enrolled." if security.devices() else "No phone or watch has paired yet.",
              fix="Pair a phone or watch - the first one becomes the manager automatically."),
        _check(bool(seen.list()), "Something has connected at least once",
              f"{len(seen.list())} device(s) have talked to this server." if seen.list() else "Nothing has connected yet.",
              fix="Install the phone, watch, or desktop app and sign in once."),
        _check(bool(backup_plans.state.get("plans")), "A backup plan exists",
              f"{len(backup_plans.state.get('plans', {}))} plan(s) configured." if backup_plans.state.get("plans")
              else "No backup plan yet - nothing is being protected automatically.",
              fix="Add a [[backup]] section to config.toml, or set one from a manager phone."),
        _check(bool(retro_library.list_roms()), "Retro ROM library has content",
              f"{len(retro_library.list_roms())} rom(s) in the library." if retro_library.list_roms()
              else "No ROMs yet - skip this if you're not using the retro-handheld feature.",
              fix="Upload from More -> Retro handhelds, or copy files into retro/roms/<system>/.", optional=True),
    ]
    return {"items": items, "done": sum(1 for i in items if i["ok"]), "total": len(items)}
