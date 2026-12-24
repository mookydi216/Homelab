"""Add-ons (2026-12-08, owner: "make it easy to add extra modules and code bundles to the app, with an app store inside the
app for things built by other people; make the app and program very interchangeable and modular").

An add-on is an extra of type "addon" (extras_format.py, docs/EXTRAS.md): a few screens (panels, drawn by the phone and the
web UI exactly like the built-in ones), shortcuts, and optionally a small program ("service"). Installing one never runs
code. The program is started only after the owner has read it and switched it on (`trusted`), and then:
  * it runs as its OWN process (python3 / node / sh, no shell) in ~/homelab/addons/<id>/, never inside the agent, so a
    crash or a bad add-on can't take the server down;
  * it listens on 127.0.0.1:<port> only (env PORT); the agent forwards /v1/addon/<id>/<path> to it, after the usual
    device check, so the add-on never sees keys or tokens and its screens can't call anything else;
  * env HOMELAB_NET_HOLD=1 tells it the owner is holding internet use (phone 4G) - well-behaved add-ons skip downloads.
Removing an add-on stops it and deletes its folder. Pure state + a small process supervisor; tests: test_addons.py.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import extras_format
import jsonfile

PORT_BASE = 18900


def sha(obj: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


class Addons:
    def __init__(self, root: str | os.PathLike[str]) -> None:
        self.root = Path(root).expanduser()
        self.state_path = self.root / "state.json"
        self.state: dict[str, Any] = jsonfile.load(self.state_path, {}) or {}
        self.procs: dict[str, subprocess.Popen[bytes]] = {}
        self.lock = threading.Lock()

    def _save(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        jsonfile.save(self.state_path, self.state, indent=2)

    # ---- install / remove -------------------------------------------------------------------------------------
    def install(self, extra: dict[str, Any]) -> dict[str, Any]:
        errors, _ = extras_format.validate(extra)
        if errors:
            raise ValueError("; ".join(errors))
        if extra.get("type") != "addon":
            raise ValueError("only add-ons are installed here; themes, looks and shortcuts are applied on the phone")
        xid = extra["id"]
        with self.lock:
            self._stop(xid)
            d = self.root / xid
            if d.exists():
                shutil.rmtree(d)
            files = (extra["addon"].get("service") or {}).get("files") or {}
            if files:
                (d / "files").mkdir(parents=True)
                for name, text in files.items():
                    (d / "files" / name).write_text(text)
            new_sha = sha(extra)
            old = self.state.get(xid) or {}
            # an update with different code must be read and switched on again
            trusted = bool(old.get("trusted")) and old.get("sha") == new_sha
            self.state[xid] = {"extra": extra, "sha": new_sha, "installed": int(time.time()), "trusted": trusted,
                               "port": self._port(xid)}
            self._save()
        return self.public(xid)

    def remove(self, xid: str) -> bool:
        with self.lock:
            if xid not in self.state:
                return False
            self._stop(xid)
            shutil.rmtree(self.root / xid, ignore_errors=True)
            self.state.pop(xid)
            self._save()
        return True

    def _port(self, xid: str) -> int:
        used = {v.get("port") for k, v in self.state.items() if k != xid}
        p = PORT_BASE + int(hashlib.sha1(xid.encode()).hexdigest(), 16) % 500
        while p in used:
            p += 1
        return p

    # ---- trust + processes ------------------------------------------------------------------------------------
    def set_trusted(self, xid: str, on: bool) -> dict[str, Any]:
        with self.lock:
            st = self.state.get(xid)
            if st is None:
                raise KeyError(xid)
            st["trusted"] = bool(on)
            if not on:
                self._stop(xid)
            self._save()
        if on:
            self.ensure(xid)
        return self.public(xid)

    def _stop(self, xid: str) -> None:
        p = self.procs.pop(xid, None)
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()

    def stop_all(self) -> None:
        with self.lock:
            for xid in list(self.procs):
                self._stop(xid)

    def ensure(self, xid: str) -> int:
        """Start the add-on's program if it is trusted and not running; returns its port. Raises with a plain reason."""
        with self.lock:
            st = self.state.get(xid)
            if st is None:
                raise KeyError(xid)
            sv = st["extra"]["addon"].get("service")
            if not sv:
                raise ValueError("this add-on has no program")
            if not st.get("trusted"):
                raise PermissionError("switch the add-on's program on first (Extras store > the add-on > Run its program)")
            p = self.procs.get(xid)
            if p and p.poll() is None:
                return st["port"]
            exe = shutil.which(sv["run"][0])
            if not exe:
                raise ValueError(f"{sv['run'][0]} is not installed on the server")
            d = self.root / xid
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PORT": str(st["port"]), "HOST": "127.0.0.1",
                   "HOMELAB_ADDON_ID": xid, "HOME": str(d), "HOMELAB_NET_HOLD": "1" if _held() else "0"}
            with open(d / "addon.log", "ab") as log:
                self.procs[xid] = subprocess.Popen([exe, *sv["run"][1:]], cwd=d / "files", env=env, stdin=subprocess.DEVNULL,
                                                   stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            port = st["port"]
        for _ in range(40):   # up to 4 s for it to listen
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=0.3):
                    break
            except urllib.error.HTTPError:
                break
            except OSError:
                time.sleep(0.1)
        return port

    def forward(self, xid: str, method: str, sub: str, query: str, body: bytes | None) -> tuple[int, bytes, str]:
        port = self.ensure(xid)
        url = f"http://127.0.0.1:{port}/{sub.lstrip('/')}" + (f"?{query}" if query else "")
        req = urllib.request.Request(url, data=body if method != "GET" else None, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, r.read(2_000_000), r.headers.get("Content-Type", "application/json")
        except urllib.error.HTTPError as e:
            return e.code, e.read(200_000), e.headers.get("Content-Type", "application/json")

    # ---- what the app sees ------------------------------------------------------------------------------------
    def public(self, xid: str) -> dict[str, Any]:
        st = self.state[xid]
        x = st["extra"]
        sv = x["addon"].get("service")
        p = self.procs.get(xid)
        return {"id": xid, "name": x["name"], "author": x.get("author", ""), "version": x.get("version", ""),
                "about": x.get("about", ""), "sha": st["sha"], "trusted": st.get("trusted", False),
                "has_program": bool(sv), "running": bool(p and p.poll() is None),
                "screens": [p_["title"] for p_ in x["addon"].get("panels", [])],
                "code": ({"run": sv["run"], "files": sv["files"]} if sv else None)}

    def listing(self) -> list[dict[str, Any]]:
        return [self.public(x) for x in sorted(self.state)]

    def panels(self) -> list[dict[str, Any]]:
        """Every installed add-on's screens as ordinary panels (ids "x-<addon>-<panel>")."""
        out = []
        for xid, st in sorted(self.state.items()):
            x = st["extra"]
            for p in x["addon"].get("panels", []):
                out.append({"id": f"x-{xid}-{p['id']}", "title": p["title"], "sub": p.get("sub") or f"Add-on: {x['name']}",
                            "place": p.get("place", "tools"), "blocks": p["blocks"], "addon": xid})
        return out


def _held() -> bool:
    try:
        import net_hold
        return bool(net_hold.held())
    except Exception:  # noqa: BLE001
        return False
