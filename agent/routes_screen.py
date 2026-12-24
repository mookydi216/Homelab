"""Screens for the web UI (R9, R10, R17): the PC's screen, the Linux test machine and the remote browser.
See screen.py (the bridge and tickets) and vm.py (what runs)."""

from __future__ import annotations

import asyncio
import threading
from typing import Any

from fastapi import Depends, HTTPException, Request, Response

import gaming_pc as gaming_pc_mod
import screen as screen_mod
import screen_targets
import tor_browser as tor_browser_mod
import tor_downloads as tor_downloads_mod
import vm as vm_mod
import vnc_native
from routes_cloud import _needs, profile_session
from server_app import app, auth, screen_tickets
from server_config import CFG, CONFIG_PATH

_cfg: dict[str, Any] = {**(CFG.get("screen") or {})}
_vmcfg: dict[str, Any] = {**(CFG.get("vm") or {})}
_torcfg: dict[str, Any] = {**(CFG.get("tor_browser") or {})}
linux_vm = vm_mod.LinuxVM(CONFIG_PATH.parent / "vm", port=int(_vmcfg.get("port", 5911)), memory=int(_vmcfg.get("memory", 2048)),
                          cpus=int(_vmcfg.get("cpus", 2)), iso=str(_vmcfg.get("iso", "")), disk_gb=int(_vmcfg.get("disk_gb", 24)),
                           ssh_port=int(_vmcfg.get("ssh_port", 2222)), web_port=int(_vmcfg.get("web_port", 8088)),
                           hostname=str(_vmcfg.get("hostname", "homelab-vm")),
                           health_text=str(_vmcfg.get("health_text", "homelab-vm ready")))
remote_browser = vm_mod.RemoteBrowser(CONFIG_PATH.parent / "browser", port=int(_cfg.get("browser_port", 5912)))
# 2026-11-30: Tor Browser is a separate small container. Its downloads/bookmarks never enter a media library.
tor_browser = tor_browser_mod.from_config(_torcfg)
tor_links = tor_downloads_mod.TorLinks(tor_browser.folder, tor_browser.proxy)
PC_PORT = int(_cfg.get("vnc_port", 5900))
# A paired gaming PC is the default host; [screen] gaming_vnc_host can override it. No host = no chip.
GAMING_HOST = str(_cfg.get("gaming_vnc_host") or (CFG.get("gaming_pc") or {}).get("host", "")).strip()
SCREENS = screen_targets.build(_cfg, GAMING_HOST, PC_PORT, remote_browser.port, linux_vm.port, tor_browser.port)
PERM = {name: screen_targets.permission(name) for name in SCREENS}


def _targets() -> dict[str, tuple[str, int, str]]:
    """Resolve at request time so a changed port/host (or a test server) is picked up immediately."""
    return screen_targets.build(_cfg, GAMING_HOST, PC_PORT, remote_browser.port, linux_vm.port, tor_browser.port)


def _check(request: Request, target: str) -> None:
    if target not in PERM:
        raise HTTPException(404, "no such screen")
    if request.headers.get("x-profile-session"):
        _needs(profile_session(request), PERM[target])


def _allowed(request: Request, target: str) -> bool:
    try:
        _check(request, target)
        return True
    except HTTPException:
        return False


@app.get("/v1/screen", dependencies=[Depends(auth)])
async def screen_list(request: Request) -> Any:  # noqa: ANN401
    """Which screens exist for this caller and whether they are up."""
    return await asyncio.to_thread(_screens, request)      # asks docker and several ports


def _screens(request: Request) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if _allowed(request, "pc"):
        out["pc"] = {"up": screen_mod.port_open(PC_PORT), "setup": "run screen-setup (see the guide) to install the PC screen server"}
    if _allowed(request, "vm"):
        out["vm"] = {**linux_vm.status(), "up": screen_mod.port_open(linux_vm.port)}
    if _allowed(request, "browser"):
        out["browser"] = {**remote_browser.status(), "up": screen_mod.port_open(remote_browser.port)}
    if _allowed(request, "tor"):
        out["tor"] = {**tor_browser.status(), "up": screen_mod.port_open(tor_browser.port)}
    if GAMING_HOST and _allowed(request, "gaming"):
        host, port, password = _targets()["gaming"]
        out["gaming"] = {"up": screen_mod.port_open(port, host), "host": host, "port": port,
                         "online": gaming_pc_mod._tcp(host, gaming_pc_mod.HELPER_PORT),
                         "vnc_password_set": bool(password),
                         "setup": "Install the gaming PC screen server (tools/gaming-pc/screen-setup.ps1), or use Moonlight for game streaming."}
    return out


_vm_installing = False
_background: set[asyncio.Task[Any]] = set()   # the loop itself only keeps a weak reference
_switching = threading.Lock()                 # two taps on Start must not start two machines


def _in_background(work: Any) -> None:  # noqa: ANN401
    task = asyncio.create_task(asyncio.to_thread(work))
    _background.add(task)
    task.add_done_callback(_background.discard)


@app.post("/v1/screen/vm/install", dependencies=[Depends(auth)])
async def vm_install(request: Request) -> Any:  # noqa: ANN401
    """Unattended install of the Linux VM (cloud image + cloud-init). Start once, then poll GET /v1/screen."""
    global _vm_installing
    _check(request, "vm")
    if _vm_installing:
        raise HTTPException(409, "an install is already running")
    _vm_installing = True

    def work() -> None:
        global _vm_installing
        try:
            linux_vm.install()
        finally:
            _vm_installing = False

    _in_background(work)
    return {"started": True}


@app.get("/v1/screen/vm/check", dependencies=[Depends(auth)])
async def vm_check(request: Request) -> Any:  # noqa: ANN401
    """Has the VM finished installing and is its web server answering? For the WebUI's check button."""
    _check(request, "vm")
    return await asyncio.to_thread(linux_vm.check)


@app.post("/v1/screen/vm/reset", dependencies=[Depends(auth)])
async def vm_reset(request: Request) -> Any:  # noqa: ANN401
    """Start the Linux VM over: keep the old disk, write a fresh seed and reinstall. Poll GET /v1/screen."""
    global _vm_installing
    _check(request, "vm")
    if _vm_installing:
        raise HTTPException(409, "an install is already running")
    _vm_installing = True

    def work() -> None:
        global _vm_installing
        try:
            linux_vm.reset()
        finally:
            _vm_installing = False

    _in_background(work)
    return {"started": True}


@app.post("/v1/screen/vm/snapshot", dependencies=[Depends(auth)])
async def vm_snapshot(request: Request) -> Any:  # noqa: ANN401
    """Keep a named copy of the VM disk before a reset or an experiment."""
    _check(request, "vm")
    b = await request.json() if request.headers.get("content-length") else {}
    return await asyncio.to_thread(linux_vm.snapshot, str((b or {}).get("name", "")))


# ---- 2026-11-30 (owner): links sent to the Tor screen. Files, pages and bookmarks stay in a server folder,
# never in a media library. These are registered before the {target}/{action} catch-all below. -------------------
@app.post("/v1/screen/tor/page", dependencies=[Depends(auth)])
async def tor_page_save(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    _check(request, "tor")
    try:
        return await asyncio.to_thread(tor_links.save_page, str(body.get("url", "")))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.post("/v1/screen/tor/bookmark", dependencies=[Depends(auth)])
async def tor_bookmark(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    _check(request, "tor")
    try:
        return await asyncio.to_thread(tor_links.bookmark, str(body.get("url", "")), str(body.get("title", "")))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.post("/v1/screen/tor/download", dependencies=[Depends(auth)])
async def tor_link_download(request: Request, body: dict[str, Any]) -> Any:  # noqa: ANN401
    _check(request, "tor")
    try:
        locked = request.headers.get("x-device-id", "") if body.get("locked") else ""
        return await asyncio.to_thread(tor_links.download, str(body.get("url", "")), locked)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.get("/v1/tor/status", dependencies=[Depends(auth)])
async def tor_status(request: Request) -> Any:  # noqa: ANN401
    """The phone's own Tor browser (2026-11-30): the server's Tor SOCKS port, if it runs. The phone connects to the
    same address it uses for this agent (home Wi-Fi or Tailscale) and falls back to Tor on the phone otherwise."""
    _check(request, "tor")
    st = await asyncio.to_thread(tor_browser.proxy_status)
    return {"proxy": st, "socks_port": st["port"] if st["running"] else 0}


@app.post("/v1/tor/start", dependencies=[Depends(auth)])
async def tor_proxy_start(request: Request) -> Any:  # noqa: ANN401
    _check(request, "tor")
    err = await asyncio.to_thread(tor_browser.proxy_start)
    if err:
        raise HTTPException(409, err)
    return await tor_status(request)


@app.get("/v1/screen/tor/links", dependencies=[Depends(auth)])
async def tor_link_list(request: Request) -> Any:  # noqa: ANN401
    _check(request, "tor")
    return await asyncio.to_thread(tor_links.items)


@app.post("/v1/screen/{target}/ticket", dependencies=[Depends(auth)])
async def screen_ticket(request: Request, target: str) -> Any:  # noqa: ANN401
    _check(request, target)
    host, port, password = _targets()[target]
    if not await asyncio.to_thread(screen_mod.port_open, port, host):
        raise HTTPException(409, {"pc": "The PC screen server isn't running.", "vm": "Start the Linux machine first.",
                                  "browser": "Start the browser first.",
                                  "tor": "Start the Tor container first (build it once from tools/services/tor-browser).",
                                  "gaming": "The gaming PC screen server isn't running. Wake the PC or use Moonlight for game streaming."}.get(target, "That screen is off."))
    return {"ticket": screen_tickets.issue(host, port), "password": password}


@app.post("/v1/screen/{target}/{action}", dependencies=[Depends(auth)])
async def screen_control(request: Request, target: str, action: str) -> Any:  # noqa: ANN401
    _check(request, target)
    if action == "input":
        # This catch-all route is registered before /v1/screen/{target}/input, so it receives every tap/key from the
        # phone; before 2026-11-22 it answered 404 "Not Found" and the mouse never moved. Hand it to the real handler.
        try:
            body = await request.json()
        except ValueError:
            body = {}
        return await screen_input(request, target, body if isinstance(body, dict) else {})
    # The gaming PC is woken through /v1/gamingpc (or Moonlight); it has no agent-side start/stop button.
    if target not in screen_targets.CONTROLLABLE or action not in ("start", "stop"):
        raise HTTPException(404)
    thing = {"vm": linux_vm, "browser": remote_browser, "tor": tor_browser}[target]

    def switch() -> str:
        with _switching:
            return (thing.stop() if action == "stop" else thing.start()) or ""
    problem = await asyncio.to_thread(switch)
    if problem:
        raise HTTPException(409, problem)
    return {}


# ---- native screens for the phone app (2.92): a JPEG of the picture + taps / keys, through the agent's own VNC client
_native = vnc_native.Screens()


def _session(target: str) -> vnc_native.Session:
    host, port, password = _targets()[target]
    if not screen_mod.port_open(port, host):
        raise HTTPException(409, {"pc": "The server's screen isn't running.", "vm": "Start the Linux machine first.",
                                  "browser": "Start the browser first.",
                                  "tor": "Start the Tor container first.",
                                  "gaming": "The gaming PC screen server isn't running."}.get(target, "That screen is off."))
    try:
        return _native.get(target, port, password, host)
    except PermissionError as e:
        raise HTTPException(403, str(e)) from None
    except OSError as e:
        raise HTTPException(502, f"could not open the screen: {e}") from None


@app.get("/v1/screen/{target}/frame", dependencies=[Depends(auth)])
async def screen_frame(request: Request, target: str, w: int = 1280, q: int = 65, since: int = -1) -> Any:  # noqa: ANN401
    """The screen as a JPEG (x-version: the picture's number - unchanged since `since` -> 204, nothing sent)."""
    _check(request, target)
    s = await asyncio.to_thread(_session, target)
    if since == s.version:
        return Response(status_code=204, headers={"x-version": str(s.version)})
    data = await asyncio.to_thread(s.jpeg, max(320, min(int(w), 2560)), q)
    return Response(data, media_type="image/jpeg", headers={"x-version": str(s.version), "x-screen": f"{s.w}x{s.h}"})


@app.post("/v1/screen/{target}/input", dependencies=[Depends(auth)])
async def screen_input(request: Request, target: str, body: dict[str, Any]) -> Any:  # noqa: ANN401
    """{type: tap|right|middle|move|scroll|key|text, x, y (0..1), double?, down?, dy?, key?, mods?, text?} or {events: [...]}."""
    _check(request, target)
    s = await asyncio.to_thread(_session, target)
    for ev in (body.get("events") or [body])[:50]:
        await asyncio.to_thread(_native.input, s, ev)
    return {"ok": True}


@app.get("/v1/screen/{target}/clipboard", dependencies=[Depends(auth)])
async def screen_clipboard(request: Request, target: str) -> Any:  # noqa: ANN401
    """2026-12-18 (AnyDesk-style viewer): the text last copied on the remote computer {text, at}. To paste text INTO the
    remote computer, POST input {type: "clipboard", text} and then Ctrl+V."""
    _check(request, target)
    s = await asyncio.to_thread(_session, target)
    return {"text": s.clip, "at": s.clip_at}
