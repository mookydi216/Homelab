"""The pen's logic with no console or GUI in it, so both the text menu (pen.py) and the
graphical browser UI (webui.py) can drive the same code.

A PenCore wraps the identity, the encrypted channel, the vault and the workspace. The three
-factor ceremony (device signature + home password + phone/watch approval) lives here; the
approval wait blocks, so a UI runs connect()/setup() on a background thread and watches the
result.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
from typing import Any, Callable

from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

import channel
from channel import Agent, AgentError
from identity import Identity
from vault import Vault, VaultLocked
from workspace import Workspace

LEVELS = ("view", "files", "shell")


def pw_proof(ch: dict[str, Any], challenge: bytes, password: str) -> str:
    """Prove the home password over a server challenge without ever sending it."""
    salt = bytes.fromhex(ch["pw_salt"])
    key = Scrypt(salt=salt, length=32, n=ch["n"], r=ch["r"], p=ch["p"]).derive(password.encode())
    return hmac.new(key, b"connect" + challenge, hashlib.sha256).hexdigest()


class PenCore:
    def __init__(self, pen_dir: Path) -> None:
        self.pen_dir = Path(pen_dir)
        self.identity = Identity(self.pen_dir)
        self.vault = Vault(self.pen_dir / "vault")
        self.workspace = Workspace(self.pen_dir, {})
        self.agent: Agent | None = None
        self.sess: str = ""
        self.level: str = ""
        self._deployed: list[Path] = []        # vault files copied to the borrowed PC

    # ------------------------------------------------------------------ discovery

    @staticmethod
    def discover(base: str) -> dict[str, Any] | None:
        """Ask a candidate agent who it is (for the Setup form)."""
        return channel.hello(base, timeout=3.0)

    @staticmethod
    def scan(port: int = 8791, timeout: float = 0.7) -> list[dict[str, Any]]:
        """Find agents on this computer's /24 (so Setup doesn't need a typed address)."""
        import socket as _s
        import concurrent.futures as _f
        ip = ""
        try:
            with _s.socket(_s.AF_INET, _s.SOCK_DGRAM) as s:
                s.connect(("192.0.2.1", 9))
                ip = s.getsockname()[0]
        except OSError:
            return []
        parts = ip.split(".")
        if len(parts) != 4:
            return []
        prefix = ".".join(parts[:3])
        found: list[dict[str, Any]] = []

        def probe(host: int) -> None:
            base = f"http://{prefix}.{host}:{port}"
            info = channel.hello(base, timeout=timeout)
            if info:
                found.append({"base": base, "name": info.get("name", base), "fp": info.get("fp", ""),
                              "pairable": bool(info.get("salt"))})

        with _f.ThreadPoolExecutor(max_workers=64) as ex:
            ex.map(probe, [h for h in range(1, 255) if str(h) != parts[3]])
        return sorted(found, key=lambda f: f["name"])

    def _need_connected(self) -> None:
        """Nothing about the PC is shown until a connect was approved on the phone/watch."""
        if not self.sess:
            raise AgentError(401, "Connect first (approve on your phone/watch)")

    def health(self) -> dict[str, Any]:
        self._need_connected()
        return self.agent.call("GET", f"/v1/pen/health?sess={self.sess}")  # type: ignore[union-attr]

    def audit(self, limit: int = 60) -> list[dict[str, Any]]:
        self._need_connected()
        return self.agent.call("GET", f"/v1/pen/audit?limit={limit}&sess={self.sess}")["log"]  # type: ignore[union-attr]

    def _resolve_base(self) -> str:
        # The agent's /lan/hello "fp" is the CHANNEL fingerprint (from the token), not the
        # device-key fingerprint, so compare against that.
        want = channel.Channel(self.identity.token).fingerprint if self.identity.token else ""
        saved = self.identity.public.get("lan", "")
        if saved and want:
            info = channel.hello(saved, timeout=1.5)
            if info and info.get("fp") == want:
                return saved
        if self.identity.url:
            return self.identity.url
        if saved:
            return saved  # last resort: the saved Wi-Fi address (may be stale)
        raise AgentError(0, "Can't reach your agent. Join its Wi-Fi, or set a tunnel address in Setup.")

    # ------------------------------------------------------------------ the ceremony

    def _ceremony(self, kind: str, *, password: str, on_wait: Callable[[], None] | None = None,
                  name: str = "", pub: str = "", level: str = "view") -> dict[str, Any]:
        assert self.agent is not None
        ch = self.agent.call("GET", "/v1/access/challenge")
        if ch.get("set_pw"):
            raise AgentError(400, "No home password is set on the agent. Run 'python agent.py password' there.")
        challenge = base64.b64decode(ch["challenge"])
        sig = base64.b64encode(self.identity.sign(challenge)).decode()
        body = {"cid": ch["cid"], "pw": pw_proof(ch, challenge, password), "sig": sig}
        if kind == "enroll":
            r = self.agent.call("POST", "/v1/access/enroll", {**body, "pub": pub, "name": name})
        else:
            r = self.agent.call("POST", "/v1/access/connect", {**body, "fp": self.identity.public["fp"], "level": level})
        if on_wait:
            on_wait()  # tell the UI we are now waiting for the phone/watch
        return self.agent.call("POST", "/v1/access/await", {"aid": r["await"]}, timeout=130)

    # ------------------------------------------------------------------ setup & connect

    def setup(self, base: str, words: str, pen_pass: str, name: str, home_pass: str,
              on_wait: Callable[[], None] | None = None) -> None:
        """Pair, create the pen identity, and enrol it (needs the home password + approval)."""
        secret = channel.pair(base, words)
        # set up again: the identity that works now comes back when the new one is refused or nobody answers
        files = (self.identity.pub_path, self.identity.sec_path)
        before = {f: f.read_bytes() for f in files} if self.identity.exists else {}
        try:
            self.identity.create(pen_pass, token=secret["token"], url=secret.get("url", ""), name=name)
            self.identity.public["lan"] = base
            (self.pen_dir / "device.json").write_text(json.dumps(self.identity.public, indent=2))
            self.agent = Agent(base, self.identity.token)
            self._ceremony("enroll", password=home_pass, on_wait=on_wait,
                           name=name, pub=self.identity.public["pub"])
        except BaseException:
            for f, data in before.items():
                f.write_bytes(data)
            if before:
                self.identity.lock()
            raise

    def unlock(self, pen_pass: str) -> None:
        self.identity.unlock(pen_pass)

    def connect(self, level: str, pen_pass: str, home_pass: str,
                on_wait: Callable[[], None] | None = None) -> dict[str, Any]:
        if not self.identity.exists:
            raise AgentError(0, "This pen isn't set up yet — do Setup first.")
        if not self.identity.unlocked:
            self.identity.unlock(pen_pass)  # raises BadPassphrase
        base = self._resolve_base()
        self.agent = Agent(base, self.identity.token, self.identity.public.get("name", ""))
        if level not in LEVELS:
            level = "files"
        out = self._ceremony("connect", password=home_pass, on_wait=on_wait, level=level)
        self.sess, self.level = out["sess"], out["level"]
        out["route"] = "Wi-Fi" if base == self.identity.public.get("lan") else "tunnel"
        return out

    def disconnect(self) -> None:
        if self.agent and self.sess:
            try:
                self.agent.call("POST", "/v1/access/disconnect", {"sess": self.sess})
            except Exception:  # noqa: BLE001
                pass
        self.sess = self.level = ""

    @property
    def connected(self) -> bool:
        return bool(self.sess)

    # ------------------------------------------------------------------ features

    def dashboard(self) -> dict[str, Any]:
        self._need_connected()
        return self.agent.call("GET", f"/v1/pen/overview?sess={self.sess}")  # type: ignore[union-attr]

    def shares(self) -> list[dict[str, Any]]:
        return self.agent.call("GET", f"/v1/files?sess={self.sess}").get("shares", [])  # type: ignore[union-attr]

    def list_dir(self, share: str, path: str) -> dict[str, Any]:
        from urllib.parse import quote
        return self.agent.call("GET", f"/v1/files/list?share={quote(share)}&path={quote(path)}&sess={self.sess}")  # type: ignore[union-attr]

    def download(self, share: str, path: str) -> bytes:
        from urllib.parse import quote
        data = self.agent.call("GET", f"/v1/files/get?share={quote(share)}&path={quote(path)}&sess={self.sess}")  # type: ignore[union-attr]
        return data if isinstance(data, bytes) else b""

    def upload(self, share: str, path: str, data: bytes) -> None:
        self.agent.call("POST", "/v1/files/put", {"sess": self.sess, "share": share, "path": path,  # type: ignore[union-attr]
                                                  "data": base64.b64encode(data).decode()})

    def run_cmd(self, cmd: str) -> dict[str, Any]:
        return self.agent.call("POST", "/v1/shell/run", {"sess": self.sess, "cmd": cmd}, timeout=130)  # type: ignore[union-attr]

    # ------------------------------------------------------------------ profile sync (vault -> borrowed PC)

    def deploy_profile(self, dest: str) -> dict[str, Any]:
        """Extract every vault file to `dest` on the borrowed PC, tracked for wiping.

        For carrying your own config/keys to a borrowed session; wiped on disconnect/quit.
        """
        if not self.vault.unlocked:
            raise VaultLocked("open the vault first")
        folder = Path(os.path.expanduser(dest))
        folder.mkdir(parents=True, exist_ok=True)
        files = [(e["id"], folder / e["name"]) for e in self.vault.list()]
        # a file that was already on this PC would be overwritten now and deleted by the wipe later
        taken = [out.name for _, out in files if out.exists() and out not in self._deployed]
        if taken:
            raise ValueError(f"Already in that folder: {', '.join(taken[:3])}. Choose an empty folder.")
        for fid, out in files:
            self._deployed.append(out)         # noted first, so a copy that stops halfway is wiped too
            self.vault.extract(fid, out)
        return {"dest": str(folder), "count": len(files)}

    def wipe_profile(self) -> int:
        """Remove the files we deployed to this computer (best-effort overwrite)."""
        n = 0
        for p in self._deployed:
            try:
                if p.exists():
                    size = p.stat().st_size
                    with open(p, "r+b", buffering=0) as f:
                        f.write(os.urandom(size)); f.flush(); os.fsync(f.fileno())
                    p.unlink()
                    n += 1
            except OSError:
                pass
        self._deployed = []
        return n
