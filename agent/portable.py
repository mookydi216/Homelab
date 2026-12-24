"""Extra agent endpoints the portable pen client uses: file transfer and (opt-in) terminal.

Both are off unless you turn them on in ``config.toml``, and both stay inside limits:

  * File transfer is confined to the ``[[shares]]`` folders you list. A requested path is
    resolved to its real location and must still sit inside a share, so ".." and symlinks
    cannot escape. Uploads land on a temp name and are renamed only once complete.
  * The terminal runs only if ``shell = true`` and only the shell you configure. It is a
    separate permission exactly because it is powerful; leave it off unless you want it.

Nothing here deletes anything outside a writable share, and nothing touches OS logs.
"""

from __future__ import annotations

import asyncio
import base64
import os
import stat
import time
from pathlib import Path
from typing import Any, Callable

from fastapi import Depends, FastAPI, HTTPException, Request, Response


class Share:
    def __init__(self, spec: dict[str, Any]) -> None:
        self.name = str(spec.get("name") or Path(str(spec.get("path", ""))).name or "share")
        self.root = Path(os.path.expanduser(str(spec.get("path", "")))).resolve()
        self.writable = bool(spec.get("writable", False))


class FileStore:
    """Browse / download / upload inside a fixed set of share folders, safely."""

    def __init__(self, shares: list[dict[str, Any]]) -> None:
        self.shares = [Share(s) for s in shares if s.get("path")]
        self.by_name = {s.name: s for s in self.shares}

    @property
    def enabled(self) -> bool:
        return bool(self.shares)

    def _resolve(self, share_name: str, rel: str, *, for_write: bool = False) -> tuple[Share, Path]:
        share = self.by_name.get(share_name)
        if not share:
            raise HTTPException(404, "no such share")
        if for_write and not share.writable:
            raise HTTPException(403, "that share is read-only")
        # Resolve against the share root, then confirm the result is still inside it.
        rel = (rel or "").replace("\\", "/").lstrip("/")
        target = (share.root / rel).resolve()
        if target != share.root and share.root not in target.parents:
            raise HTTPException(403, "outside the share")
        return share, target

    def roots(self) -> list[dict[str, Any]]:
        return [{"name": s.name, "writable": 1 if s.writable else 0} for s in self.shares]

    def listing(self, share_name: str, rel: str) -> dict[str, Any]:
        share, target = self._resolve(share_name, rel)
        if not target.exists():
            raise HTTPException(404, "not found")
        if target.is_file():
            st = target.stat()
            return {"share": share.name, "path": rel, "file": True,
                    "entries": [_entry(target, st)]}
        entries = []
        for child in sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
            try:
                entries.append(_entry(child, child.stat()))
            except OSError:
                continue
        return {"share": share.name, "path": rel, "writable": 1 if share.writable else 0, "entries": entries}

    def read(self, share_name: str, rel: str) -> bytes:
        _share, target = self._resolve(share_name, rel)
        if not target.is_file():
            raise HTTPException(404, "not a file")
        if target.stat().st_size > 64 * 1024 * 1024:
            raise HTTPException(413, "file too large for transfer (64 MB limit)")
        return target.read_bytes()

    def write(self, share_name: str, rel: str, data: bytes) -> dict[str, Any]:
        share, target = self._resolve(share_name, rel, for_write=True)
        if target == share.root:
            raise HTTPException(400, "need a filename")
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.part-{int(time.time()*1000)}")
        try:
            tmp.write_bytes(data)
            os.replace(tmp, target)  # appears atomically under its final name
        except OSError:
            tmp.unlink(missing_ok=True)
            raise
        return {"share": share.name, "path": rel, "size": len(data)}

    def delete(self, share_name: str, rel: str) -> None:
        share, target = self._resolve(share_name, rel, for_write=True)
        if target == share.root:
            raise HTTPException(400, "cannot delete the share root")
        if not target.exists():
            return
        if target.is_dir():
            raise HTTPException(400, "only files can be deleted from here")
        target.unlink()

    def mkdir(self, share_name: str, rel: str) -> None:
        _share, target = self._resolve(share_name, rel, for_write=True)
        target.mkdir(parents=True, exist_ok=True)


def _entry(path: Path, st: os.stat_result) -> dict[str, Any]:
    return {"n": path.name, "dir": 1 if stat.S_ISDIR(st.st_mode) else 0,
            "size": st.st_size, "mtime": int(st.st_mtime)}


class Shell:
    """A configured login shell, run one command at a time. Off unless shell = true."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.enabled = bool(cfg.get("shell", False))
        default = "powershell" if os.name == "nt" else (os.environ.get("SHELL") or "/bin/bash")
        self.shell = str(cfg.get("shell_cmd") or default)
        self.cwd = os.path.expanduser(str(cfg.get("shell_cwd") or "~"))

    async def run(self, command: str, timeout: float = 120.0) -> dict[str, Any]:
        if not self.enabled:
            raise HTTPException(403, "the terminal is off (set shell = true to use it)")
        if os.name == "nt":
            argv = [self.shell, "-NoProfile", "-NonInteractive", "-Command", command]
        else:
            argv = [self.shell, "-l", "-c", command]
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=self.cwd,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout)
            code = proc.returncode or 0
        except TimeoutError:
            proc.kill()
            out, code = b"timed out", 124
        return {"code": code, "out": out.decode(errors="replace")}


def register(app: FastAPI, auth: Callable[..., Any], cfg: dict[str, Any], access: Any = None,
             may_approve: Callable[[str, str], bool] | None = None,
             other_approvals: Callable[[str, bool], bool] | None = None,
             overview: Callable[[], Any] | None = None, health: Callable[[], Any] | None = None,
             gaming: Callable[[str], Any] | None = None) -> None:
    """`may_approve(device_id, kind)` gates who can approve (manager phones/watches only);
    `other_approvals(aid, ok)` resolves non-pen requests that share the same Approve button
    (web sign-ins "web:...", desktop-app launches "desk:...")."""
    files = FileStore(cfg.get("shares", []) or [])
    shell = Shell(cfg)

    def gate(sess: str, need: str) -> dict[str, Any]:
        """Every portable feature needs a live, high-enough session from a connect."""
        if access is None:
            raise HTTPException(503, "access control not configured")
        try:
            return access.check_session(sess, need)
        except PermissionError as e:
            raise HTTPException(401, str(e)) from None

    def note(sess: str, kind: str, detail: str) -> None:
        if access is not None:
            s = access._sessions.get(sess or "")
            access.audit(kind, detail, s["fp"] if s else "")

    # ---- three-factor access ceremony (device key + home password + app approval) ----

    @app.get("/v1/access/challenge", dependencies=[Depends(auth)])
    async def access_challenge() -> Any:  # noqa: ANN401
        return access.new_challenge()

    @app.post("/v1/access/enroll", dependencies=[Depends(auth)])
    async def access_enroll(body: dict[str, Any]) -> Any:  # noqa: ANN401
        try:
            return access.enroll(str(body.get("cid", "")), str(body.get("pub", "")), str(body.get("name", "")),
                                 str(body.get("pw", "")), str(body.get("sig", "")))
        except PermissionError as e:
            raise HTTPException(403, str(e)) from None

    @app.post("/v1/access/connect", dependencies=[Depends(auth)])
    async def access_connect(body: dict[str, Any]) -> Any:  # noqa: ANN401
        try:
            return access.connect(str(body.get("cid", "")), str(body.get("fp", "")), str(body.get("pw", "")),
                                  str(body.get("sig", "")), str(body.get("level", "view")))
        except PermissionError as e:
            raise HTTPException(403, str(e)) from None

    @app.post("/v1/access/await", dependencies=[Depends(auth)])
    async def access_await(body: dict[str, Any]) -> Any:  # noqa: ANN401
        """Long-poll: blocks until the phone/watch approves (or it times out / is denied)."""
        try:
            return await access.wait_approval(str(body.get("aid", "")))
        except PermissionError as e:
            raise HTTPException(403, str(e)) from None

    @app.post("/v1/access/approve", dependencies=[Depends(auth)])
    async def access_approve(body: dict[str, Any], request: Request) -> Any:  # noqa: ANN401
        """Called by the phone/watch app to approve or deny a pending connect/enroll/web sign-in."""
        if may_approve is not None and not may_approve(request.headers.get("x-device-id", ""),
                                                       request.headers.get("x-device-kind", "")):
            raise HTTPException(403, "only a manager phone or watch can approve sign-ins")
        aid, yes = str(body.get("aid", "")), bool(body.get("ok", False))
        if aid.startswith(("web:", "desk:", "drop:", "linkblk:")) and other_approvals is not None:
            ok = other_approvals(aid, yes)
        else:
            ok = access.resolve_approval(aid, yes)
        if not ok:
            raise HTTPException(409, "nothing to approve")
        return {}

    @app.post("/v1/access/disconnect", dependencies=[Depends(auth)])
    async def access_disconnect(body: dict[str, Any]) -> Any:  # noqa: ANN401
        access.revoke(str(body.get("sess", "")))
        return {}

    @app.get("/v1/access/devices", dependencies=[Depends(auth)])
    async def access_devices() -> Any:  # noqa: ANN401
        return {"has_pw": 1 if access.has_password else 0, "devices": access.devices(), "sessions": access.sessions()}

    @app.post("/v1/access/device/{fp}/{verb}", dependencies=[Depends(auth)])
    async def access_device(fp: str, verb: str) -> Any:  # noqa: ANN401
        if verb == "disable":
            access.set_disabled(fp, True)
        elif verb == "enable":
            access.set_disabled(fp, False)
        elif verb == "revoke":
            access.remove_device(fp)
        else:
            raise HTTPException(400, "unknown verb")
        return {}

    # ---- files (restricted shares), gated by a 'files' session ----

    @app.get("/v1/files", dependencies=[Depends(auth)])
    async def files_roots(sess: str = "") -> Any:  # noqa: ANN401
        gate(sess, "files")
        return {"on": 1 if files.enabled else 0, "shares": files.roots()}

    @app.get("/v1/files/list", dependencies=[Depends(auth)])
    async def files_list(share: str, path: str = "", sess: str = "") -> Any:  # noqa: ANN401
        gate(sess, "files")
        return await asyncio.to_thread(files.listing, share, path)

    @app.get("/v1/files/get", dependencies=[Depends(auth)])
    async def files_get(share: str, path: str, sess: str = "") -> Any:  # noqa: ANN401
        gate(sess, "files")
        return Response(content=await asyncio.to_thread(files.read, share, path), media_type="application/octet-stream")

    @app.post("/v1/files/put", dependencies=[Depends(auth)])
    async def files_put(body: dict[str, Any]) -> Any:  # noqa: ANN401
        gate(str(body.get("sess", "")), "files")
        try:
            data = base64.b64decode(str(body.get("data", "")))
        except ValueError:
            raise HTTPException(400, "data must be base64") from None
        out = await asyncio.to_thread(files.write, str(body.get("share", "")), str(body.get("path", "")), data)
        note(str(body.get("sess", "")), "file", f"uploaded {body.get('share')}/{body.get('path')}")
        return out

    @app.post("/v1/files/delete", dependencies=[Depends(auth)])
    async def files_delete(body: dict[str, Any]) -> Any:  # noqa: ANN401
        gate(str(body.get("sess", "")), "files")
        files.delete(str(body.get("share", "")), str(body.get("path", "")))
        note(str(body.get("sess", "")), "file", f"deleted {body.get('share')}/{body.get('path')}")
        return {}

    @app.post("/v1/files/mkdir", dependencies=[Depends(auth)])
    async def files_mkdir(body: dict[str, Any]) -> Any:  # noqa: ANN401
        gate(str(body.get("sess", "")), "files")
        files.mkdir(str(body.get("share", "")), str(body.get("path", "")))
        return {}

    # ---- terminal (opt-in), gated by a 'shell' session ----

    @app.get("/v1/shell", dependencies=[Depends(auth)])
    async def shell_info(sess: str = "") -> Any:  # noqa: ANN401
        gate(sess, "shell")
        return {"on": 1 if shell.enabled else 0, "shell": shell.shell if shell.enabled else "", "cwd": shell.cwd}

    @app.post("/v1/shell/run", dependencies=[Depends(auth)])
    async def shell_run(body: dict[str, Any]) -> Any:  # noqa: ANN401
        gate(str(body.get("sess", "")), "shell")
        cmd = str(body.get("cmd", "")).strip()
        if not cmd:
            raise HTTPException(400, "empty command")
        note(str(body.get("sess", "")), "shell", f"ran: {cmd[:80]}")
        return await shell.run(cmd, float(body.get("timeout", 120)))

    # ---- what a connected pen may see, all behind an approved session (the pen key reaches nothing else) ----

    @app.get("/v1/pen/overview", dependencies=[Depends(auth)])
    async def pen_overview(sess: str = "") -> Any:  # noqa: ANN401
        gate(sess, "view")
        return await overview() if overview else {}

    @app.get("/v1/pen/health", dependencies=[Depends(auth)])
    async def pen_health(sess: str = "") -> Any:  # noqa: ANN401
        gate(sess, "view")
        return await health() if health else {}

    @app.get("/v1/pen/audit", dependencies=[Depends(auth)])
    async def pen_audit(sess: str = "", limit: int = 60) -> Any:  # noqa: ANN401
        gate(sess, "view")
        return {"log": access.audit_log(min(limit, 300))}

    @app.post("/v1/pen/gaming/start", dependencies=[Depends(auth)])
    async def pen_gaming(body: dict[str, Any]) -> Any:  # noqa: ANN401
        gate(str(body.get("sess", "")), "view")
        return await gaming("start") if gaming else {}

    @app.get("/v1/access/audit", dependencies=[Depends(auth)])
    async def access_audit(limit: int = 100) -> Any:  # noqa: ANN401
        return {"log": access.audit_log(min(limit, 300))}
