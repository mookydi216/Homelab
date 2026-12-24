"""Ring doorbell / cameras through ring-mqtt (https://github.com/tsightler/ring-mqtt) on the MQTT broker: motion and
doorbell-press alerts, the latest snapshot, local video clips and live-stream addresses.

ring-mqtt publishes
  ring/<location>/camera/<device>/motion/state   ON / OFF
  ring/<location>/camera/<device>/ding/state     ON / OFF   (doorbells)
  ring/<location>/camera/<device>/info/state     JSON (batteryLevel, wirelessSignal, ...)
  ring/<location>/camera/<device>/snapshot/image JPEG bytes
  homeassistant/<component>/<location>/<device>_<entity>/config   discovery JSON with device.name / device.mdl
and serves live video at rtsp://<user>:<pass>@<host>:8554/<device>_live (starts the camera's stream on demand).

Clips: Ring keeps recordings only with a paid Ring Protect plan (cloud). Here, on each motion / ding, ffmpeg records the
live stream for `record_s` seconds into <dir>/clips/<device>/<YYYYmmdd-HHMMSS>-<kind>.mp4 - a local copy, no plan
needed. The stream takes a few seconds to start, so a clip begins ~3-6 s after the event. Battery cameras drain faster
with every live stream: switch recording off per camera (`no_record`) for those if the battery suffers.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

import jsonfile

DEFAULTS: dict[str, Any] = {"motion_alerts": True, "ding_alerts": True, "record": True, "record_s": 30, "keep_days": 14,
                            "no_record": []}
ALERT_S = {"ding": 1800, "motion": 600}  # how long an event stays an alert
MAX_EVENTS = 400
SAFE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _run_ffmpeg(cmd: list[str], timeout: float) -> int:
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout, check=False).returncode  # noqa: S603
    except (OSError, subprocess.SubprocessError):
        return -1


class RingCams:
    def __init__(self, root: Path, rtsp_base: str = "rtsp://127.0.0.1:8554", rtsp_user: str = "", rtsp_pass: str = "",
                 ffmpeg: str = "ffmpeg", runner: Callable[[list[str], float], int] = _run_ffmpeg,
                 now: Callable[[], float] = time.time, background: bool = True) -> None:
        self.root = Path(root)
        self.rtsp_base, self.rtsp_user, self.rtsp_pass = rtsp_base.rstrip("/"), rtsp_user, rtsp_pass
        self.ffmpeg, self.runner, self.now, self.background = ffmpeg, runner, now, background
        self.settings_path = self.root / "settings.json"
        self.events_path = self.root / "events.json"
        self.settings: dict[str, Any] = {**DEFAULTS, **jsonfile.load(self.settings_path, {})}
        self.events: list[dict[str, Any]] = jsonfile.load(self.events_path, [])
        self.cams: dict[str, dict[str, Any]] = {}
        self.recording: set[str] = set()
        self.last_seen = 0.0  # last ring/... message: proves ring-mqtt is logged in and talking
        self._lock = threading.RLock()  # re-entered when a clip records inline (tests)

    # ------------------------------------------------------------------ MQTT in
    def _cam(self, dev: str, loc: str = "") -> dict[str, Any]:
        c = self.cams.get(dev)
        if c is None:
            c = self.cams[dev] = {"id": dev, "name": dev, "model": "", "location": loc, "motion": False, "ding": False,
                                  "last_motion": None, "last_ding": None, "battery": None, "info": {}, "snapshot_t": None,
                                  "doorbell": False}
        if loc and not c["location"]:
            c["location"] = loc
        return c

    def on_message(self, topic: str, payload: str) -> None:
        parts = topic.split("/")
        if parts[0] == "homeassistant" and len(parts) == 5 and parts[4] == "config":
            self._discovery(parts[3], payload)
            return
        if parts[0] != "ring" or len(parts) < 6:
            return
        self.last_seen = self.now()
        _, loc, cat, dev, entity, suffix = parts[:6]
        if cat != "camera" or not SAFE.match(dev):
            return
        with self._lock:
            c = self._cam(dev, loc)
            if suffix == "state" and entity in ("motion", "ding"):
                on = payload.strip().upper() == "ON"
                was = c[entity]
                c[entity] = on
                if entity == "ding":
                    c["doorbell"] = True
                if on and not was:
                    self._event(c, entity)
            elif entity == "info" and suffix == "state":
                try:
                    info = json.loads(payload)
                except ValueError:
                    return
                if isinstance(info, dict):
                    c["info"] = {k: info[k] for k in list(info)[:20]}
                    if info.get("batteryLevel") is not None:
                        c["battery"] = info.get("batteryLevel")

    def _discovery(self, node: str, payload: str) -> None:
        dev = node.split("_", 1)[0]
        if not SAFE.match(dev):
            return
        try:
            d = json.loads(payload) if payload.strip() else {}
        except ValueError:
            return
        device = d.get("device") if isinstance(d, dict) else None
        if not isinstance(device, dict) or "ring" not in str(device.get("mf") or device.get("manufacturer") or "").lower():
            return
        with self._lock:
            c = self._cam(dev)
            c["name"] = str(device.get("name") or c["name"])[:80]
            c["model"] = str(device.get("mdl") or device.get("model") or c["model"])[:80]
            if node.endswith("_ding"):
                c["doorbell"] = True

    def on_raw(self, topic: str, payload: bytes) -> None:
        parts = topic.split("/")
        if len(parts) >= 6 and parts[0] == "ring" and parts[2] == "camera" and parts[4] == "snapshot" and SAFE.match(parts[3]):
            if not payload.startswith(b"\xff\xd8") or len(payload) > 8 * 1024 * 1024:
                return
            d = self.root / "snapshots"
            d.mkdir(parents=True, exist_ok=True)
            tmp = d / f"{parts[3]}.jpg.part"
            tmp.write_bytes(payload)
            tmp.replace(d / f"{parts[3]}.jpg")
            with self._lock:
                self._cam(parts[3], parts[1])["snapshot_t"] = self.now()

    # ------------------------------------------------------------------ events and clips
    def _event(self, c: dict[str, Any], kind: str) -> None:
        t = self.now()
        c["last_" + kind] = t
        ev = {"id": f"{c['id']}-{kind}-{int(t)}", "cam": c["id"], "name": c["name"], "kind": kind, "t": t, "clip": None}
        self.events.append(ev)
        del self.events[:-MAX_EVENTS]
        self._save_events()
        if self.settings.get("record") and c["id"] not in self.settings.get("no_record", []):
            self.record(c["id"], ev)

    def _save_events(self) -> None:
        jsonfile.save(self.events_path, self.events, indent=None)

    def live_url(self, dev: str, host: str = "") -> str:
        """rtsp://user:pass@<host>:8554/<device>_live - `host` replaces the configured one (LAN / tailnet address)."""
        u = urllib.parse.urlparse(self.rtsp_base)
        netloc = f"{host or u.hostname}:{u.port or 8554}"
        if self.rtsp_user and self.rtsp_pass:
            netloc = f"{urllib.parse.quote(self.rtsp_user, safe='')}:{urllib.parse.quote(self.rtsp_pass, safe='')}@{netloc}"
        return f"rtsp://{netloc}/{dev}_live"

    def record(self, dev: str, ev: dict[str, Any] | None = None, seconds: int | None = None) -> str:
        """Record the live stream now. Returns the clip's file name, or "" when this camera is already recording."""
        if not SAFE.match(dev):
            raise ValueError("bad camera id")
        if dev in self.recording:
            return ""
        secs = max(5, min(int(seconds or self.settings.get("record_s") or 30), 300))
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.now()))
        kind = ev["kind"] if ev else "manual"
        out = self.root / "clips" / dev / f"{stamp}-{kind}.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        cmd = [self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-rtsp_transport", "tcp", "-i", self.live_url(dev),
               "-t", str(secs), "-c", "copy", "-movflags", "+faststart", "-y", str(out)]
        self.recording.add(dev)

        def go() -> None:
            try:
                code = self.runner(cmd, secs + 45)
                ok = code == 0 and out.exists() and out.stat().st_size > 0
                if not ok and out.exists() and out.stat().st_size == 0:
                    out.unlink()
                if ev is not None:
                    with self._lock:
                        ev["clip"] = f"{dev}/{out.name}" if ok else None
                        if not ok:
                            ev["clip_error"] = f"ffmpeg exit {code}"
                        self._save_events()
                self.prune()
            finally:
                self.recording.discard(dev)

        if self.background:
            threading.Thread(target=go, daemon=True, name=f"ringclip-{dev}").start()
        else:
            go()
        return f"{dev}/{out.name}"

    def clip_path(self, rel: str) -> Path | None:
        parts = rel.split("/")
        if len(parts) != 2 or not SAFE.match(parts[0]) or not re.match(r"^[0-9]{8}-[0-9]{6}-[a-z]+\.mp4$", parts[1]):
            return None
        p = self.root / "clips" / parts[0] / parts[1]
        return p if p.is_file() else None

    def clips(self, dev: str = "", n: int = 100) -> list[dict[str, Any]]:
        base = self.root / "clips"
        files = sorted(base.glob(f"{dev}/*.mp4" if dev and SAFE.match(dev) else "*/*.mp4"), key=lambda p: p.name, reverse=True)
        return [{"clip": f"{p.parent.name}/{p.name}", "cam": p.parent.name, "size": p.stat().st_size, "t": p.stat().st_mtime}
                for p in files[:n]]

    def delete_clip(self, rel: str) -> bool:
        p = self.clip_path(rel)
        if p is None:
            return False
        p.unlink()
        with self._lock:
            for ev in self.events:
                if ev.get("clip") == rel:
                    ev["clip"] = None
            self._save_events()
        return True

    def prune(self) -> int:
        """Delete clips older than keep_days."""
        cut = self.now() - float(self.settings.get("keep_days") or 14) * 86400
        n = 0
        for p in (self.root / "clips").glob("*/*.mp4"):
            try:
                if p.stat().st_mtime < cut:
                    p.unlink()
                    n += 1
            except OSError:
                pass
        return n

    # ------------------------------------------------------------------ views
    def update_settings(self, new: dict[str, Any]) -> dict[str, Any]:
        s = dict(self.settings)
        for k in ("motion_alerts", "ding_alerts", "record"):
            if k in new:
                s[k] = bool(new[k])
        if "record_s" in new:
            s["record_s"] = max(5, min(int(new["record_s"]), 300))
        if "keep_days" in new:
            s["keep_days"] = max(1, min(int(new["keep_days"]), 365))
        if "no_record" in new:
            s["no_record"] = [str(x) for x in new["no_record"] if SAFE.match(str(x))][:50]
        self.settings = s
        jsonfile.save(self.settings_path, s, indent=1)
        return s

    def cameras(self) -> list[dict[str, Any]]:
        with self._lock:
            out = []
            for c in sorted(self.cams.values(), key=lambda c: c["name"].lower()):
                row = {k: v for k, v in c.items() if k != "info"}
                row["recording"] = c["id"] in self.recording
                row["has_snapshot"] = (self.root / "snapshots" / f"{c['id']}.jpg").exists()
                row["wifi"] = c["info"].get("wirelessSignal")
                out.append(row)
            return out

    def recent(self, n: int = 50, dev: str = "") -> list[dict[str, Any]]:
        evs = [e for e in self.events if not dev or e["cam"] == dev]
        return list(reversed(evs[-n:]))

    def alerts(self) -> list[dict[str, Any]]:
        now = self.now()
        out = []
        for e in self.events[-50:]:
            if not self.settings.get(f"{e['kind']}_alerts", True) or now - e["t"] > ALERT_S.get(e["kind"], 600):
                continue
            when = time.strftime("%H:%M", time.localtime(e["t"]))
            x = f"Doorbell: someone rang at {e['name']} ({when})" if e["kind"] == "ding" else f"Motion at {e['name']} ({when})"
            out.append({"id": f"ring:{e['id']}", "x": x})
        return out


# --------------------------------------------------------------------------- status helpers
def event_word(kind: str) -> str:
    """A friendly word for a camera event kind."""
    return {"ding": "doorbell", "motion": "motion", "person": "person"}.get(str(kind or ""), str(kind or "event"))


def camera_line(cam: dict[str, Any]) -> str:
    """One line for a camera: name, where it is, state and battery."""
    c = cam or {}
    bits = [str(c.get("name") or "?")]
    if c.get("location"):
        bits[0] += f" ({c['location']})"
    state = "recording" if c.get("recording") else "idle"
    line = f"{bits[0]} - {state}"
    if c.get("battery") is not None:
        line += f" - {int(c['battery'])}% battery"
    return line


def event_line(event: dict[str, Any]) -> str:
    """One line for a camera event: kind, camera and time."""
    e = event or {}
    when = ""
    if e.get("t"):
        when = time.strftime("%H:%M", time.localtime(float(e["t"])))
    line = f"{event_word(e.get('kind'))} at {e.get('name') or '?'}"
    return line + (f" ({when})" if when else "")


def cameras_summary(cams: list[dict[str, Any]]) -> dict[str, Any]:
    """A status card for the cameras: total, recording and those with a snapshot."""
    rows = cams or []
    return {"total": len(rows), "recording": sum(1 for c in rows if c.get("recording")),
            "snapshots": sum(1 for c in rows if c.get("has_snapshot")),
            "text": f"{len(rows)} camera{'s' if len(rows) != 1 else ''}, {sum(1 for c in rows if c.get('recording'))} recording"}


def wifi_bars(signal: int | None) -> str:
    """A short signal-strength string for a camera's Wi-Fi, from its dBm value."""
    if signal is None:
        return "unknown"
    s = int(signal)
    return "strong" if s >= -60 else "ok" if s >= -70 else "weak" if s >= -80 else "poor"
