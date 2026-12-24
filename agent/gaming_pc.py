"""The gaming PC as a power-managed device (owner items 11 + 16, 2026-11-13).

The PC (Windows, RTX GPU) runs a small "Homelab PC helper" (tools/gaming-pc/, PowerShell, a scheduled task at logon)
that answers on the LAN at port 8795:  GET  /hello                 no login: {app: "homelab-pc-helper", version, name, paired}
POST /pair {code}           once, with the 6-digit code the installer shows: -> {token, name, macs: [{name, mac, wired}]}
GET  /status                (Bearer token) {idle_s, gpu: {name, util, mem_used, mem_total, power_w}, gpu_apps: [..], games: [..], sunshine: {installed, running}, streaming, services: {ollama, whisper, immich_ml}, ollama_loaded: [..], uptime_s, version}
POST /sunshine/start        (Bearer) start Sunshine (service, else the program)
POST /sleep                 (Bearer) put the PC to sleep a few seconds later

The server side (this file) keeps gaming-pc.json: the PC's address, MAC, the helper token, the auto-sleep rule and the
energy log. The direction is server -> PC only, so the helper needs no account on this server: the token it handed out
at pairing is what proves the server is allowed to sleep it. Everything here is LAN only.

What the server does with it:
- Wake-on-LAN (compute.send_magic) and online detection (TCP to the helper, Sunshine 47989, RDP 3389, SMB 445).
- Auto-sleep: when the PC has had no input, no game, no Moonlight stream, no GPU work and no job from this server for N
  minutes (default 45), ask the helper to sleep it. The asleep time after an auto-sleep (capped at 8 h each time) is the
  energy-saved estimate: hours x (idle watts - sleep watts).
- "Play": wake -> wait for the helper -> start Sunshine -> wait for 47989 -> ready (the app then opens Moonlight).
- GPU on demand: after pairing the PC's Ollama becomes the compute node "gaming-pc" (tried first, short timeout, the
  server's own CPU otherwise) and Immich's machine-learning URL list gets the PC first and the local container after it.
"""

from __future__ import annotations

import ipaddress
import functools
import json
import os
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

import jsonfile
from compute import MASK, send_magic

HELPER_PORT = 8795
SUNSHINE_PORT = 47989
PROBE_PORTS = (HELPER_PORT, SUNSHINE_PORT, 3389, 445)
OLLAMA_PORT, WHISPER_PORT, IMMICH_ML_PORT = 11434, 8000, 3003
NODE_ID = "gaming-pc"
LOCAL_ML = "http://immich-machine-learning:3003"
SLEEP_CAP_H = 8.0  # an auto-sleep counts at most this long as "saved" (the PC would have been switched off sometime)
GPU_BUSY = 15  # % GPU use that counts as a GPU job
INPUT_ACTIVE_S = 120
MAC_RE = re.compile(r"([0-9a-f]{2}:){5}[0-9a-f]{2}")
HOST_RE = re.compile(r"[a-z0-9]([a-z0-9\-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9\-]{0,61}[a-z0-9])?)+")
DEFAULTS: dict[str, Any] = {
    "name": "Gaming PC", "host": "", "mac": "", "broadcast": "255.255.255.255", "token": "", "auto_sleep": False,
    "idle_minutes": 45, "idle_watts": 70.0, "sleep_watts": 3.0, "price_kwh": 0.22, "immich_ml": True, "route_ai": True,
    "events": [], "saved_kwh": 0.0, "since": 0,
}


def _tcp(host: str, port: int, timeout: float = 0.8) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _http(method: str, url: str, body: Any = None, token: str = "", timeout: float = 4) -> Any:  # noqa: ANN401
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
    data = json.dumps(body).encode() if body is not None else (b"{}" if method == "POST" else None)
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - a LAN address the owner paired
        raw = r.read(1024 * 1024)
    return json.loads(raw) if raw.strip() else {}


def lan_candidates() -> list[str]:
    """Addresses to look at for the helper: the ARP neighbours first, then the rest of this server's /24."""
    seen: list[str] = []
    try:
        out = subprocess.run(["ip", "-4", "neigh"], capture_output=True, text=True, timeout=5, check=False).stdout
        seen += [ln.split()[0] for ln in out.splitlines() if ln and ln.split()[0].count(".") == 3]
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr"], capture_output=True, text=True, timeout=5, check=False).stdout
        for m in re.finditer(r"inet (\d+\.\d+\.\d+\.\d+)/(\d+)", out):
            ip = ipaddress.ip_address(m.group(1))
            if ip.is_private and not ip.is_loopback and not m.group(1).startswith("172."):
                net = ipaddress.ip_network(f"{m.group(1)}/24", strict=False)
                seen += [str(h) for h in net.hosts() if str(h) != m.group(1)]
    except (OSError, subprocess.TimeoutExpired):
        pass
    out_l: list[str] = []
    for a in seen:
        if a not in out_l and ipaddress.ip_address(a).is_private and not a.startswith("172."):
            out_l.append(a)
    return out_l


@functools.lru_cache(maxsize=1)
def _server_gpu() -> bool:
    """Whether this server has a working NVIDIA card (asked once: the status page needs it on every refresh)."""
    try:
        return subprocess.run(["nvidia-smi"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


class GamingPC:
    def __init__(self, path: str | Path, http: Callable[..., Any] = _http, tcp: Callable[[str, int], bool] = _tcp,
                 magic: Callable[[str, str], bool] = send_magic, now: Callable[[], float] = time.time,
                 busy: Callable[[], bool] = lambda: False) -> None:
        self.path = Path(path)
        self.http, self.tcp, self.magic, self.now = http, tcp, magic, now
        self.busy = busy  # this server is using the PC right now (an autosubs job): never sleep it then
        self.cfg: dict[str, Any] = {**DEFAULTS, **(jsonfile.load(self.path, {}) or {})}
        self.cfg["events"] = list(self.cfg.get("events") or [])
        if not self.cfg.get("since"):
            self.cfg["since"] = int(self.now())
        self.live: dict[str, Any] = {"online": False, "helper": None, "checked": 0, "error": ""}
        self.quiet_since: float | None = None
        self.used_at = 0.0  # last time this server sent the PC work
        self.play: dict[str, Any] = {"step": "", "msg": "", "t": 0}
        self._lock = threading.Lock()
        self.on_paired: list[Callable[[], None]] = []

    # ---- settings

    def _save(self) -> None:
        self.cfg["events"] = self.cfg["events"][-50:]
        jsonfile.save(self.path, self.cfg, indent=1)

    def public(self) -> dict[str, Any]:
        c = {k: v for k, v in self.cfg.items() if k not in ("token", "events")}
        c["paired"] = bool(self.cfg.get("token"))
        return c

    def capabilities(self, helper: dict[str, Any] | None = None) -> dict[str, Any]:
        """What can run heavy AI: the attached PC while its helper answers, else this server.

        The old code always measured the SERVER (os.cpu_count / local nvidia-smi), so it reported "gaming-pc" as the
        active compute node even on a machine with no GPU and no PC. The helper's /status tells us the PC's GPU and
        which of its AI services are up - that is the hardware a job would actually run on.
        """
        cpu_count = os.cpu_count() or 0
        gpu_name, gpu_found, heavy = "", False, False
        if isinstance(helper, dict) and helper:
            gpu = helper.get("gpu") or {}
            gpu_name = str(gpu.get("name") or "")
            svc = helper.get("services") or {}
            gpu_found = bool(gpu_name)
            heavy = gpu_found or any(svc.get(k) for k in ("ollama", "whisper", "immich_ml"))
            source = "gaming-pc"
        else:
            gpu_found = _server_gpu()
            heavy = gpu_found or cpu_count >= 4
            source = "server"
        return {"cpu_count": cpu_count, "gpu_present": gpu_found, "gpu": gpu_name or None, "source": source, "is_heavy": heavy}

    def settings(self, d: dict[str, Any] | None = None) -> dict[str, Any]:
        if d is None:
            d = {}
        if not isinstance(d, dict):
            raise ValueError("settings must be an object")
        if "name" in d:
            n = str(d.get("name") or "").strip()[:60]
            if not n:
                raise ValueError("give the PC a name")
            self.cfg["name"] = n
        if "host" in d:
            h = str(d.get("host") or "").strip()
            if not h:
                raise ValueError("the host's address is required")
            ok = False
            try:
                ip = ipaddress.ip_address(h)
                ok = ip.is_private and not ip.is_loopback
            except ValueError:
                ok = "." in h and bool(HOST_RE.fullmatch(h.lower()))
            if not ok:
                raise ValueError("the host must be a LAN address, like 192.168.1.50")
            self.cfg["host"] = h
        if "mac" in d:
            m = str(d.get("mac") or "").strip().lower().replace("-", ":")
            if m and not MAC_RE.fullmatch(m):
                raise ValueError("the MAC address must look like aa:bb:cc:dd:ee:ff")
            self.cfg["mac"] = m
        for k in ("auto_sleep", "immich_ml", "route_ai"):
            if k in d:
                self.cfg[k] = bool(d.get(k))
        for k in ("idle_minutes", "idle_watts", "sleep_watts", "price_kwh"):
            if k in d:
                v = float(d.get(k) or 0)
                if v < 0:
                    raise ValueError(k + " cannot be negative")
                self.cfg[k] = v
        self._save()
        return self.public()

    def event(self, kind: str, msg: str = "") -> None:
        self.cfg["events"].append({"t": int(self.now()), "kind": kind, "msg": str(msg)[:200]})

    def mark_used(self) -> None:
        self.used_at = self.now()

    # ---- the helper

    def _url(self, path: str, port: int = HELPER_PORT) -> str:
        return f"http://{self.cfg['host']}:{port}{path}"

    def helper(self, method: str, path: str, body: Any = None, timeout: float = 4) -> Any:  # noqa: ANN401
        if not self.cfg.get("host") or not self.cfg.get("token"):
            raise PermissionError("the PC helper is not paired yet")
        return self.http(method, self._url(path), body, self.cfg["token"], timeout)

    def find(self, candidates: list[str] | None = None) -> list[dict[str, Any]]:
        """Helpers answering /hello on the LAN (the configured host is tried first)."""
        cands = ([self.cfg["host"]] if self.cfg.get("host") else []) + (candidates if candidates is not None else lan_candidates())
        cands = [c for c in dict.fromkeys(cands) if c]

        def one(ip: str) -> dict[str, Any] | None:
            if not self.tcp(ip, HELPER_PORT):
                return None
            try:
                h = self.http("GET", f"http://{ip}:{HELPER_PORT}/hello", None, "", 2)
            except Exception:  # noqa: BLE001
                return None
            if isinstance(h, dict) and h.get("app") == "homelab-pc-helper":
                return {"host": ip, **h}
            return None

        with ThreadPoolExecutor(32) as ex:
            return [r for r in ex.map(one, cands) if r]

    def pair(self, code: str, host: str = "") -> dict[str, Any]:
        code = re.sub(r"\D", "", str(code))
        if len(code) != 6:
            raise ValueError("type the 6-digit code the installer showed on the PC")
        if host:
            self.settings({"host": host})
        if not self.cfg.get("host"):
            found = self.find()
            if not found:
                raise LookupError("no PC helper found on the network: is the PC on and the installer finished?")
            self.cfg["host"] = found[0]["host"]
        try:
            r = self.http("POST", self._url("/pair"), {"code": code}, "", 6)
        except urllib.error.HTTPError as e:
            raise ValueError("the PC refused that code" + (" (too many tries: run the installer again)" if e.code == 429 else "")) from None
        except OSError as e:
            raise LookupError(f"the PC helper does not answer at {self.cfg['host']} ({e})") from None
        tok = str((r or {}).get("token", ""))
        if len(tok) < 20:
            raise ValueError("the PC answered without a token")
        self.cfg["token"] = tok
        if (r or {}).get("name"):
            self.cfg["pc_name"] = str(r["name"])[:60]
        wired = [m for m in (r or {}).get("macs") or [] if m.get("wired") and m.get("mac")]
        if wired or (r or {}).get("macs"):
            mac = str((wired or (r or {}).get("macs"))[0]["mac"]).lower().replace("-", ":")
            if MAC_RE.fullmatch(mac):
                self.cfg["mac"] = mac
        self.event("paired", str(self.cfg.get("pc_name") or ""))
        self._save()
        for f in self.on_paired:
            try:
                f()
            except Exception:  # noqa: BLE001 - the follow-ups (AI routing, Immich) must not undo the pairing
                pass
        return self.public()

    def unpair(self) -> None:
        self.cfg["token"] = ""
        self.event("unpaired")
        self._save()

    # ---- power

    def wake(self) -> bool:
        if not self.cfg.get("mac"):
            raise ValueError("the PC's MAC address is not known yet: pair the helper once while the PC is on, or type it in")
        ok = self.magic(self.cfg["mac"], self.cfg.get("broadcast") or "255.255.255.255")
        if ok:
            self.quiet_since = None
            self.event("wake")
            self._save()
        return ok

    def sleep(self, reason: str = "asked") -> dict[str, Any]:
        r = self.helper("POST", "/sleep", {}, 5)
        self.cfg["slept_at"] = int(self.now())
        self.cfg["slept_auto"] = reason == "auto"
        self.event("sleep", reason)
        self._save()
        self.quiet_since = None
        return r if isinstance(r, dict) else {}

    def start_sunshine(self) -> dict[str, Any]:
        r = self.helper("POST", "/sunshine/start", {}, 20)
        return r if isinstance(r, dict) else {}

    def online(self) -> bool:
        host = self.cfg.get("host")
        return bool(host) and any(self.tcp(host, p) for p in PROBE_PORTS)

    # ---- the regular check (every minute)

    def _asleep_kwh(self, now: float) -> float:
        t = self.cfg.get("slept_at")
        if not t or not self.cfg.get("slept_auto"):
            return 0.0
        h = min(max(0.0, (now - float(t)) / 3600), SLEEP_CAP_H)
        return h * max(0.0, float(self.cfg.get("idle_watts") or 0) - float(self.cfg.get("sleep_watts") or 0)) / 1000

    def _woke(self, now: float) -> None:
        """Count the asleep time of the last auto-sleep into the energy estimate."""
        kwh = self._asleep_kwh(now)
        self.cfg["saved_kwh"] = round(float(self.cfg.get("saved_kwh") or 0) + kwh, 4)
        h = min(max(0.0, (now - float(self.cfg.get("slept_at") or now)) / 3600), SLEEP_CAP_H)
        self.cfg["slept_auto"] = False  # counted: switching the PC off by hand and on again must not add it twice
        self.event("woke", f"asleep {h:.1f} h, saved ~{kwh:.2f} kWh")
        self._save()

    def activity(self, st: dict[str, Any] | None = None) -> list[str]:
        """Why the PC counts as in use right now (empty = quiet)."""
        st = st if st is not None else (self.live.get("helper") or {})
        why: list[str] = []
        idle = st.get("idle_s")
        if idle is not None and float(idle) < INPUT_ACTIVE_S:
            why.append("someone is using it")
        if st.get("games"):
            why.append("game: " + ", ".join(map(str, st["games"][:2])))
        if st.get("streaming"):
            why.append("Moonlight stream")
        if float((st.get("gpu") or {}).get("util") or 0) >= GPU_BUSY:
            why.append("GPU busy")
        if st.get("ollama_loaded"):
            why.append("AI model in use")
        if self.busy() or self.now() - self.used_at < 600:
            why.append("job from the server")
        if self.play.get("step") in ("waking", "starting"):
            why.append("getting ready to play")
        return why

    def sleep_reason(self) -> dict[str, Any]:
        """Plain-language answer to 'why didn't it go to sleep yet?' for the PC page."""
        if not self.cfg.get("auto_sleep"):
            return {"eligible": False, "reason": "Automatic sleep is switched off."}
        if not self.live.get("online"):
            return {"eligible": False, "reason": "The PC is already asleep or off."}
        why = self.activity()
        if why:
            return {"eligible": False, "reason": "Still in use: " + ", ".join(why) + "."}
        idle_min = float(self.cfg.get("idle_minutes") or 45)
        quiet = self.now() - (self.quiet_since or self.now())
        left = max(0, idle_min * 60 - quiet)
        return {"eligible": left <= 0, "reason": (f"Going to sleep in {int(left / 60) + 1} min if it stays idle."
                                                  if left else "Idle long enough - it can sleep now.")}

    def poll(self) -> dict[str, Any]:
        now = self.now()
        was = self.live.get("online")
        on = self.online()
        st = None
        err = ""
        if on and self.cfg.get("token"):
            try:
                st = self.helper("GET", "/status", None, 5)
            except Exception as e:  # noqa: BLE001
                err = str(e)[:120]
        with self._lock:
            self.live = {"online": on, "helper": st, "checked": int(now), "error": err}
        if on and not was:
            self._woke(now)
        if not on:
            self.quiet_since = None
        return self.live

    def tick(self) -> str | None:
        """Poll, then apply the auto-sleep rule. Returns "slept" when it put the PC to sleep."""
        live = self.poll()
        st = live.get("helper")
        if not live.get("online") or not st:  # off, or the helper did not say what the PC is doing
            self.quiet_since = None
            return None
        why = self.activity(st)
        if why:
            self.quiet_since = None
            return None
        idle_min = float(self.cfg.get("idle_minutes") or 45)
        self.quiet_since = self.now() - min(float(st.get("idle_s") or 0), idle_min * 60)
        if self.cfg.get("auto_sleep") and self.now() - self.quiet_since >= idle_min * 60:
            try:
                self.sleep("auto")
                return "slept"
            except Exception as e:  # noqa: BLE001
                self.event("sleep-failed", str(e))
                self._save()
                return None
        return None

    # ---- wake -> Sunshine -> ready

    def play_flow(self, wait: float = 150, step_sleep: float = 3, sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
        def say(step: str, msg: str) -> None:
            self.play = {"step": step, "msg": msg, "t": int(self.now())}

        try:
            end = self.now() + wait
            if not self.online():
                say("waking", "Waking the PC…")
                self.wake()
            while not self.online():
                if self.now() > end:
                    say("failed", "The PC did not wake up. Is Wake-on-LAN on in its BIOS and the cable in?")
                    return self.play
                sleep(step_sleep)
            say("starting", "Starting Sunshine…")
            if self.cfg.get("token"):
                ok = False
                while not ok and self.now() <= end:
                    try:
                        self.start_sunshine()
                        ok = True
                    except Exception:  # noqa: BLE001 - the helper starts at logon, a few seconds after the PC is up
                        sleep(step_sleep)
            while not self.tcp(self.cfg["host"], SUNSHINE_PORT):
                if self.now() > end:
                    say("failed", "The PC is on but Sunshine does not answer.")
                    return self.play
                sleep(step_sleep)
            say("ready", "Ready: opening Moonlight")
        except Exception as e:  # noqa: BLE001
            say("failed", str(e)[:150])
        return self.play

    # ---- status

    def status(self) -> dict[str, Any]:
        live = self.live
        st = live.get("helper") or {}
        why = self.activity(st)
        quiet_min = int((self.now() - float(self.quiet_since or self.now())) / 60) if (self.quiet_since and live.get("online") and not why) else 0
        if not self.cfg.get("host"):
            line = "Not set up: run the installer on the PC, then Pair"
        elif not live.get("online"):
            line = "Asleep or off"
        elif not st:
            line = "On" + (" (helper not answering)" if self.cfg.get("token") else " (helper not paired)")
        elif why:
            line = "On · " + ", ".join(why)
        else:
            line = f"On · idle {quiet_min} min" + (f", sleeps at {self.cfg.get('idle_minutes')}" if self.cfg.get("auto_sleep") else "")
        kwh = float(self.cfg.get("saved_kwh") or 0)
        energy = {"kwh": kwh, "eur": round(kwh * float(self.cfg.get("price_kwh") or 0), 2), "since": self.cfg.get("since"),
                  "sleeps": sum(1 for e in (self.cfg.get("events") or []) if e.get("kind") == "sleep" and e.get("msg") == "auto")}
        caps = self.capabilities(st if live.get("online") else None)
        on_pc = bool(live.get("online") and self.cfg.get("token") and st and caps.get("is_heavy") and self.cfg.get("route_ai", True))
        active_compute = "gaming-pc" if on_pc else "local-server"
        if on_pc:
            ai_reason = "Heavy AI runs on the PC's graphics card."
        elif not self.cfg.get("host"):
            ai_reason = "No PC is set up."
        elif not live.get("online"):
            ai_reason = "The PC is asleep or off."
        elif not (self.cfg.get("token") and st):
            ai_reason = "The PC helper is not paired or not answering."
        elif not caps.get("is_heavy"):
            ai_reason = "This PC is not powerful enough for heavy AI."
        else:
            ai_reason = "You switched 'Use this PC for heavy AI' off."
        sv = st.get("services") or {}
        h = self.cfg.get("host")
        out: dict[str, str] = {}
        for k, port in (("ollama", OLLAMA_PORT), ("whisper", WHISPER_PORT), ("immich_ml", IMMICH_ML_PORT)):
            if h and sv.get(k):
                out[k] = f"http://{h}:{port}"
        return {**self.public(), "online": live.get("online"), "line": line, "helper": st or None, "busy": why, "quiet_min": quiet_min,
                "checked": live.get("checked"), "error": live.get("error", ""), "play": self.play, "energy": energy,
                "services": out, "events": self.cfg.get("events")[-10:], "capabilities": caps, "active_compute": active_compute, "ai_reason": ai_reason, "sleep_reason": self.sleep_reason()}

    # ---- the AI's own listening ports on the PC

    def whisper_url(self) -> str:
        """The PC's whisper server if it answers right now ('' otherwise)."""
        h = self.cfg.get("host")
        return f"http://{h}:{WHISPER_PORT}" if h and self.tcp(h, WHISPER_PORT) else ""

    def ollama_url(self) -> str:
        h = self.cfg.get("host")
        return f"http://{h}:{OLLAMA_PORT}" if h and self.tcp(h, OLLAMA_PORT) else ""


def sync_compute(pc: GamingPC, compute: Any, features: tuple[str, ...] = ("tagging", "ai_chat", "docs_chat", "assistant")) -> dict[str, Any] | None:  # noqa: ANN401
    """Make (or refresh) the compute node for the PC's Ollama and let the switched-on AI features try it first."""
    if not pc.cfg.get("host") or not pc.cfg.get("route_ai", True):
        return None
    old = compute.state["nodes"].get(NODE_ID, {})
    node = compute.save({"id": NODE_ID, "name": pc.cfg.get("name") or "Gaming PC", "url": f"http://{pc.cfg['host']}:{OLLAMA_PORT}",
                         "mac": pc.cfg.get("mac", ""), "role": "heavy", "enabled": old.get("enabled", True),
                         "wake": old.get("wake", False), "model": old.get("model", ""), "api_key": MASK if old.get("api_key") else "",
                         # 2026-12-02: the PC's other AI servers, so speech to text and photo tagging use its GPU
                         # instead of the server's CPU (localai.where_now reads this map).
                         "services": {"whisper": f"http://{pc.cfg['host']}:{WHISPER_PORT}",
                                      "immich_ml": f"http://{pc.cfg['host']}:{IMMICH_ML_PORT}"}})
    for f in features:
        try:
            cur = compute.feature(f)
        except KeyError:
            continue
        if cur.get("on") and cur.get("where") == "server":
            compute.set_feature(f, where="auto")
    return node


def immich_ml_urls(current: list[str], pc_url: str, on: bool) -> list[str]:
    """Immich's machineLearning.urls with the PC first (on) or without it (off); the local container is always kept."""
    rest = [u for u in current if u.rstrip("/") != pc_url.rstrip("/")]
    if LOCAL_ML not in rest and not rest:
        rest = [LOCAL_ML]
    return ([pc_url] + rest) if on else rest


def set_immich_ml(http: Any, pc_url: str, on: bool, dry_run: bool = False) -> dict[str, Any]:  # noqa: ANN401
    """Change Immich's ML URL list (admin API key). `http` is an integrations.Http on <immich>/api."""
    cfg = http.call("/system-config")
    ml = cfg.get("machineLearning") or {}
    before = list(ml.get("urls") or ([ml["url"]] if ml.get("url") else []))
    after = immich_ml_urls(before, pc_url, on)
    if after != before and not dry_run:
        ml["urls"] = after
        cfg["machineLearning"] = ml
        http.call("/system-config", cfg, "PUT")
    return {"before": before, "after": after, "changed": after != before, "dry_run": dry_run}
