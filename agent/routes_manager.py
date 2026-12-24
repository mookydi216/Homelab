"""Manager routes: devices and their keys, lockdown, the PC's passwords, pairing words and accounts.
Manager phones/watches only (`manager_auth`), except the read-only `/v1/manager/state`.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import Depends, HTTPException, Request

import profiles as profiles_mod
import logs as logs_mod
import webui_server

from server_config import CFG, CONFIG_PATH, HERE, TOKEN, WEB_KEY_PATH
from host_monitor import access
import server_app
from server_app import (
    DESKTOP_TOKEN_PATH, PEN_TOKEN_PATH, _key_file, _profile_sessions, albums, app, auth, cloud, device_keys, finder_token,
    manager_auth, profiles, secure_app, security, seen, sync_dest, web_ui,
)


@app.get("/v1/manager/state", dependencies=[Depends(auth)])
async def manager_state(request: Request) -> Any:  # noqa: ANN401
    """Read-only for any device: tells a client whether it is the manager (to show/hide the tab)."""
    device_id = request.headers.get("x-device-id", "")

    def build() -> dict[str, Any]:
        # API-08 (2026-11-28): one file-backed snapshot per request, off the event loop. Repeated
        # security.devices() calls used to re-read/re-decrypt the same state several times.
        devices = security.devices()
        is_mgr = security.is_manager(device_id) or not devices
        out: dict[str, Any] = {
            "enforce": server_app.SECURITY_ENFORCE, "lockdown": security.lockdown_info(), "is_manager": is_mgr,
        }
        if is_mgr:
            enrolled = {d["id"]: d for d in devices}
            out.update(devices=devices, connections=security.connections(),
                       log=security.log_tail(100), has_master=security.has_master,
                       # every device that has actually talked to the agent, enrolled or not
                       seen=[{**d, "enrolled": d["id"] in enrolled,
                              "role": enrolled.get(d["id"], {}).get("role", "")} for d in seen.list()],
                       pens=access.devices(), pen_sessions=access.sessions(),
                       keys=device_keys.list(), blocked=security.blocked())
            own = {k["id"] for k in out["keys"] if k["used"]}
            for d in out["seen"]:
                d["own_key"] = d["id"] in own
        return out

    return await asyncio.to_thread(build)


@app.delete("/v1/manager/seen/{did}", dependencies=[Depends(manager_auth)])
async def manager_forget_seen(did: str) -> Any:  # noqa: ANN401
    seen.forget(did)
    device_keys.revoke(did)  # forgetting a device also cuts off its own key
    return {"ok": True}


@app.delete("/v1/manager/devices/{did}/key", dependencies=[Depends(manager_auth)])
async def manager_revoke_key(did: str, request: Request) -> Any:  # noqa: ANN401
    """Cut one phone/watch off: its own key stops working at once; it must pair again with new words."""
    if did == request.headers.get("x-device-id", ""):
        raise HTTPException(400, "that's this device - revoke it from another manager")
    if not device_keys.revoke(did):
        raise HTTPException(404, "that device has no key of its own")
    security.log("revoke", "device key revoked", did)
    return {"ok": True}


@app.post("/v1/manager/enroll", dependencies=[Depends(manager_auth)])
async def manager_enroll(request: Request) -> Any:  # noqa: ANN401
    body = await request.json()
    device_id = str(body.get("device_id", "")).strip()
    if not device_id:
        raise HTTPException(400, "a device_id is required")
    token = security.enroll_device(device_id, str(body.get("name", "")), body.get("role"))
    return {"device_id": device_id, "token": token, "role": security.device(device_id)["role"]}


@app.post("/v1/manager/devices/{device_id}/name", dependencies=[Depends(manager_auth)])
async def manager_name(device_id: str, request: Request) -> Any:  # noqa: ANN401
    """Give a device a name of your own (shown in the manager list, the watch's "who looked" history and the finder). Empty = remove it."""
    name = str((await request.json()).get("name", ""))
    if not seen.set_label(device_id, name):
        raise HTTPException(404, "that device hasn't talked to the server yet")
    if security.device(device_id) and name.strip():
        security.rename_device(device_id, name)
    return {"ok": True, "name": seen.name_of(device_id)}


@app.post("/v1/manager/device-name", dependencies=[Depends(manager_auth)])
async def manager_name_form(request: Request) -> Any:  # noqa: ANN401
    """Body {id, name} - the form on the "More" page (it can't put the id in the path from a text box)."""
    body = await request.json()
    device_id = str(body.get("id", "")).strip()
    if not device_id:
        raise HTTPException(400, "which device? send its id")
    name = str(body.get("name", ""))
    if not seen.set_label(device_id, name):
        raise HTTPException(404, "that device hasn't talked to the server yet")
    if security.device(device_id) and name.strip():
        security.rename_device(device_id, name)
    return {"ok": True, "name": seen.name_of(device_id)}


def _keep_a_manager(device_id: str) -> None:
    """Without this the last manager could shut everyone out; only `agent.py` on the PC would help then."""
    if security.last_manager(device_id):
        raise HTTPException(400, "that's the only manager - make another device manager first")


@app.post("/v1/manager/devices/{device_id}/role", dependencies=[Depends(manager_auth)])
async def manager_role(device_id: str, request: Request) -> Any:  # noqa: ANN401
    role = str((await request.json()).get("role", "user"))
    if role not in ("manager", "user"):
        raise HTTPException(400, "role must be 'manager' or 'user'")
    if role == "user":
        _keep_a_manager(device_id)
    security.set_role(device_id, role)
    return {"ok": True}


@app.post("/v1/manager/devices/{device_id}/manager", dependencies=[Depends(manager_auth)])
async def manager_promote(device_id: str, request: Request) -> Any:  # noqa: ANN401
    """Make a device (e.g. the watch) a second manager, or take that away, from the manager app.

    Safe on a fresh setup: if nobody is enrolled yet, the CALLER is enrolled as manager first —
    otherwise enrolling the target would make it the only manager and lock the caller out.
    Refuses to remove the last manager."""
    b = await request.json()
    on = bool(b.get("on", True))
    caller = request.headers.get("x-device-id", "")
    names = {d["id"]: d.get("name", "") for d in seen.list()}
    if on:
        if not security.devices() and caller and caller != device_id:
            security.enroll_device(caller, names.get(caller, "") or "manager phone", "manager")
        if security.device(device_id):
            security.set_role(device_id, "manager")
        else:
            security.enroll_device(device_id, str(b.get("name", "")) or names.get(device_id, ""), "manager")
    else:
        _keep_a_manager(device_id)
        if security.device(device_id):
            security.set_role(device_id, "user")
    return {"ok": True, "devices": security.devices()}


@app.post("/v1/manager/devices/{device_id}/disable", dependencies=[Depends(manager_auth)])
async def manager_disable(device_id: str, request: Request) -> Any:  # noqa: ANN401
    disabled = bool((await request.json()).get("disabled", True))
    if disabled:
        _keep_a_manager(device_id)
    security.set_disabled(device_id, disabled)
    return {"ok": True}


@app.delete("/v1/manager/devices/{device_id}", dependencies=[Depends(manager_auth)])
async def manager_remove(device_id: str) -> Any:  # noqa: ANN401
    if len(security.devices()) > 1:   # removing the only device is a fresh start, and stays possible
        _keep_a_manager(device_id)
    security.remove_device(device_id)
    # 2026-11-29: the Devices list is the `seen` store - forget it there too, or a removed device stayed listed.
    seen.forget(device_id)
    return {"ok": True}


@app.post("/v1/manager/connections/{cid}/kill", dependencies=[Depends(manager_auth)])
async def manager_kill(cid: str) -> Any:  # noqa: ANN401
    return {"ok": security.kill_connection(cid)}


@app.post("/v1/manager/lockdown/enter", dependencies=[Depends(manager_auth)])
async def manager_lock() -> Any:  # noqa: ANN401
    security.enter_lockdown("entered from the manager device")
    return {"ok": True, "lockdown": security.lockdown_info()}


@app.post("/v1/manager/lockdown/lift")
async def manager_unlock(request: Request) -> Any:  # noqa: ANN401
    """Lift lockdown. Always requires the master control code; the device must be the manager.
    Not behind `auth`, because in lockdown `auth` blocks non-managers anyway and this must stay
    reachable for the manager to recover."""
    auth(request)
    device_id = request.headers.get("x-device-id", "")
    security.lift_with_code(device_id, str((await request.json()).get("code", "")))
    return {"ok": True, "lockdown": security.lockdown_info()}


@app.post("/v1/manager/devices/{device_id}/unblock", dependencies=[Depends(manager_auth)])
async def manager_unblock(device_id: str, request: Request) -> Any:  # noqa: ANN401
    """Let a device that was blocked after too many wrong passwords sign in again (I4)."""
    if not security.unblock(device_id, request.headers.get("x-device-id", "")):
        raise HTTPException(404, "that device isn't blocked")
    return {"ok": True, "blocked": security.blocked()}


@app.get("/v1/manager/logs", dependencies=[Depends(manager_auth)])
async def manager_logs(lines: int = 200) -> Any:  # noqa: ANN401
    """The newest lines of the agent's log and the security log, secrets masked (I14)."""
    n = max(10, min(int(lines), 1000))
    source, agent_lines = await asyncio.to_thread(logs_mod.agent_log, HERE, CONFIG_PATH.parent, n)
    known = [TOKEN, finder_token(), _key_file(DESKTOP_TOKEN_PATH), _key_file(PEN_TOKEN_PATH)] + [
        str(CFG.get(k, "") or "") for k in ("tunnel_token", "web_password", "claude_bridge_token", "steam_api_key")]
    return {"source": source, "agent": [logs_mod.mask(ln, known) for ln in agent_lines],
            "security": [{**e, "x": logs_mod.mask(str(e.get("x", "")), known)} for e in security.log_tail(n)]}


def _owner_cloud(user: str, pw: str) -> None:
    """Keep the manager's personal cloud account (same name + password) in step with the web password."""
    try:
        profiles.ensure_owner(user, pw)
    except ValueError:
        pass  # a name a cloud folder can't have: the web sign-in still works, just without a cloud


@app.get("/v1/manager/passwords", dependencies=[Depends(manager_auth)])
async def passwords_state() -> Any:  # noqa: ANN401
    """Which of the PC's own passwords are set (never the passwords themselves)."""
    return {"web": web_ui.enabled, "web_user": web_ui.user, "pen": access.has_password, "master": security.has_master}


@app.post("/v1/manager/passwords/{which}", dependencies=[Depends(manager_auth)])
async def passwords_set(which: str, request: Request) -> Any:  # noqa: ANN401
    """New web UI or pen home password from a manager phone. It arrives inside the encrypted channel;
    only a salted key is stored, the old password stops working at once and its sessions end."""
    device_id = request.headers.get("x-device-id", "")
    body = await request.json()
    pw = str(body.get("password", ""))
    if which == "web":
        user = str(body.get("user", "") or "").strip()
        if pw and len(pw) < 8:
            raise HTTPException(400, "use at least 8 characters")
        if user and user.lower() != web_ui.user.lower() and profiles.exists(user):
            raise HTTPException(400, "an account already has that name; pick another username")
        await asyncio.to_thread(webui_server.store_password, WEB_KEY_PATH, pw, user or None)
        if pw:
            await asyncio.to_thread(_owner_cloud, webui_server.stored_user(WEB_KEY_PATH), pw)
        web_ui.claims("/")  # apply now: signs out every browser using the old password
        security.log("password", "web UI password " + ("changed" if pw else "removed (web UI off)")
                     + (f", username {user}" if user else ""), device_id)
    elif which == "pen":
        if len(pw) < 8:
            raise HTTPException(400, "use at least 8 characters")
        access.set_password(pw)
        security.log("password", "pen home password changed", device_id)
    else:
        raise HTTPException(404, "unknown password (web or pen)")
    return {"ok": True, "web": web_ui.enabled, "web_user": web_ui.user, "pen": access.has_password}


@app.post("/v1/manager/pairing/words", dependencies=[Depends(manager_auth)])
async def pairing_words(request: Request) -> Any:  # noqa: ANN401
    """Fresh pairing words on a manager phone/watch, to add a device without going to the PC (N5).
    Same single-use, 10-minute words as `agent.py pair`; they only ever travel inside the encrypted
    channel (the gate refuses this route in the clear from outside this PC), and the log never holds
    them."""
    try:  # 2026-12-17: {"digits": 8} = an 8-digit code for a handheld's D-pad number pad instead of five words
        body = await request.json()
    except ValueError:
        body = {}
    digits = int(body.get("digits") or 0) if isinstance(body, dict) else 0
    words = await asyncio.to_thread(secure_app.pairing.new, digits=digits)
    security.log("pairing", f"pairing {'code' if digits else 'words'} shown on a manager device",
                 request.headers.get("x-device-id", ""))
    return {"words": words, "minutes": 10, "code": bool(digits)}


@app.delete("/v1/manager/pairing/words", dependencies=[Depends(manager_auth)])
async def pairing_words_cancel(request: Request) -> Any:  # noqa: ANN401
    """Cancel the words early (e.g. the device was paired, or they were seen by someone else)."""
    secure_app.pairing.words = None
    security.log("pairing", "pairing words cancelled", request.headers.get("x-device-id", ""))
    return {"ok": True}


@app.get("/v1/manager/profiles", dependencies=[Depends(manager_auth)])
async def profiles_list() -> Any:  # noqa: ANN401
    rows = await asyncio.to_thread(lambda: [{**p, "trash": cloud.trash_bytes(p["name"])} for p in profiles.list()])
    return {"profiles": rows,
            "permissions": list(profiles_mod.PERMISSIONS),
            "permission_info": profiles_mod.PERMISSION_INFO, "presets": profiles_mod.PRESETS}


@app.post("/v1/manager/profiles", dependencies=[Depends(manager_auth)])
async def profiles_create(request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    try:
        profiles.create(str(b.get("name", "")), str(b.get("password", "")),
                        perms=b.get("perms") or ["view"], quota_bytes=int(b.get("quota", 0)),
                        dual_drive=bool(b.get("dual", False)))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return {"ok": True}


@app.post("/v1/manager/profiles/{name}/perms", dependencies=[Depends(manager_auth)])
async def profiles_perms(name: str, request: Request) -> Any:  # noqa: ANN401
    try:
        profiles.set_perms(name, list((await request.json()).get("perms", [])))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except KeyError:
        raise HTTPException(404, "no such profile") from None
    return {"ok": True}


@app.post("/v1/manager/profiles/{name}/media", dependencies=[Depends(manager_auth)])
async def profiles_media(name: str, request: Request) -> Any:  # noqa: ANN401
    """Per-account media rules (2026-11-22): {off: [movies|series|anime|music], music_folders: ["Rock", ...]}."""
    b = await request.json()
    try:
        cur = profiles.media_rules(name)
        profiles.set_media_rules(name, b.get("off", cur["off"]), b.get("music_folders", cur["music_folders"]))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except KeyError:
        raise HTTPException(404, "no such profile") from None
    return {"ok": True, **profiles.media_rules(name)}


@app.post("/v1/manager/profiles/{name}/quota", dependencies=[Depends(manager_auth)])
async def profiles_quota(name: str, request: Request) -> Any:  # noqa: ANN401
    b = await request.json()
    try:
        if "quota" in b:
            profiles.set_quota(name, int(b["quota"]))
        if "dual" in b:
            profiles.set_dual(name, bool(b["dual"]))
    except KeyError:
        raise HTTPException(404, "no such profile") from None
    return {"ok": True}


@app.post("/v1/manager/profiles/{name}/password", dependencies=[Depends(manager_auth)])
async def profiles_password(name: str, request: Request) -> Any:  # noqa: ANN401
    try:
        profiles.set_password(name, str((await request.json()).get("password", "")))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except KeyError:
        raise HTTPException(404, "no such profile") from None
    return {"ok": True}


@app.delete("/v1/manager/profiles/{name}", dependencies=[Depends(manager_auth)])
async def profiles_remove(name: str, files: int = 0) -> Any:  # noqa: ANN401
    """Delete an account. Its cloud files stay on the PC unless `files=1`."""
    if not profiles.exists(name):
        raise HTTPException(404, "no such profile")
    profiles.remove(name)
    albums.forget_account(name)  # its albums go, and it leaves everyone else's (F4)
    for token, s in list(_profile_sessions.items()):  # signed-in phones lose access at once
        if s["name"] == name:
            _profile_sessions.pop(token, None)
    kept = str(sync_dest.root_for(name) or "")
    if files:
        await asyncio.to_thread(cloud.remove_profile, name)  # does nothing for a folder the manager chose
    sync_dest.forget(name)
    return {"ok": True, **({"kept": kept} if kept else {})}
