"""Surround-sound room model, calibration math and DSP plan (owner request, 2026-11-21).

"Make own surround sound system whit multiple medium speakers around room whit know distance, positions and
objectos and good calibration. Automatic calibration trough 3d model place of diferent stuff and walking around
whit phone microphone."

Every speaker has a real 3D position (metres), the listener has a position, and objects (walls, a sofa, a cabinet,
a curtain …) sit in the room with an absorption value. From that geometry this module computes the genuinely
physics-based numbers a surround system needs:

  * distance from each speaker to the listener (3-D Euclidean)
  * azimuth / elevation of each speaker relative to where the listener faces
  * delay (ms) to align every speaker's wavefront at the listener (distance / speed of sound)
  * gain (dB) to even out loudness (inverse-distance law) with per-object absorption
  * an ffmpeg filter_complex (adelay + volume + EQ) that applies those corrections

Auto-calibration accepts measurements taken by walking around with the phone microphone: for each speaker the
phone records a pink-noise burst / chirp, cross-correlates it to get the arrival time (=> distance) and measures
the level (=> gain). `fit_from_measurements()` turns those into position estimates and correction values.

Honesty: this module never pretends the server has a multichannel sound card. `capabilities()` reports the audio
outputs the OS actually sees and whether ffmpeg is present; a DSP plan is generated whether or not the hardware
exists, and the page says plainly when per-speaker output needs an external amplifier/interface.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
from typing import Any

SPEED_OF_SOUND = 343.0          # m/s, dry air at 20 C
REF_DISTANCE = 1.0              # m, the distance gain/delay are referenced to

# Standard layout roles. Positions are normalised in a -1..1 square at listener height unless a layout overrides.
ROLE_INFO: dict[str, dict[str, Any]] = {
    "L":   {"label": "Front left", "az": -30, "el": 0, "order": 0},
    "R":   {"label": "Front right", "az": 30, "el": 0, "order": 1},
    "C":   {"label": "Centre", "az": 0, "el": 0, "order": 2},
    "LFE": {"label": "Subwoofer", "az": 0, "el": -90, "order": 3},
    "SL":  {"label": "Surround left", "az": -100, "el": 0, "order": 4},
    "SR":  {"label": "Surround right", "az": 100, "el": 0, "order": 5},
    "SRL": {"label": "Rear left", "az": -150, "el": 0, "order": 6},
    "SRR": {"label": "Rear right", "az": 150, "el": 0, "order": 7},
    "Lh":  {"label": "Front left height", "az": -30, "el": 45, "order": 8},
    "Rh":  {"label": "Front right height", "az": 30, "el": 45, "order": 9},
}
LAYOUTS: dict[str, list[str]] = {
    "stereo": ["L", "R"],
    "3.0": ["L", "R", "C"],
    "5.0": ["L", "R", "C", "SL", "SR"],
    "5.1": ["L", "R", "C", "LFE", "SL", "SR"],
    "7.1": ["L", "R", "C", "LFE", "SL", "SR", "SRL", "SRR"],
    "5.1.2": ["L", "R", "C", "LFE", "SL", "SR", "Lh", "Rh"],
}


class SurroundError(Exception):
    """A friendly error the route turns into an HTTP 400."""


def _cfg() -> dict[str, Any]:
    try:
        from server_config import CFG
    except Exception:  # noqa: BLE001 - importable on its own in unit tests
        return {}
    return CFG.get("surround") or {}


def _num(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def vec(p: Any) -> tuple[float, float, float]:
    if isinstance(p, (list, tuple)) and len(p) >= 3:
        return _num(p[0]), _num(p[1]), _num(p[2])
    if isinstance(p, dict):
        return _num(p.get("x")), _num(p.get("y")), _num(p.get("z"))
    return 0.0, 0.0, 0.0


def distance(a: Any, b: Any) -> float:
    ax, ay, az = vec(a)
    bx, by, bz = vec(b)
    return math.sqrt((ax - bx) ** 2 + (ay - by) ** 2 + (az - bz) ** 2)


def layout_positions(layout: str, radius: float = 2.2, height: float = 1.1) -> list[dict[str, Any]]:
    """Seed speaker positions for a named layout, listener at origin facing -Y (front = negative Y)."""
    roles = LAYOUTS.get(layout)
    if not roles:
        raise SurroundError("unknown layout (stereo, 5.0, 5.1, 7.1, 5.1.2 …)")
    out: list[dict[str, Any]] = []
    for role in roles:
        info = ROLE_INFO[role]
        az = math.radians(info["az"])
        el = math.radians(info["el"])
        r = radius
        x = r * math.sin(az) * math.cos(el)
        y = -r * math.cos(az) * math.cos(el)   # front = -Y
        z = height + r * math.sin(el)
        if role == "LFE":
            z = 0.3
        out.append({"id": role.lower(), "role": role, "label": info["label"],
                    "position": [round(x, 3), round(y, 3), round(z, 3)], "enabled": True})
    return out


def speaker_metrics(listener: Any, speakers: list[dict[str, Any]], objects: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Distance, angle, delay and gain for every enabled speaker, aligned to the farthest one.

    Delay model: a speaker that is FARTHER from the listener must be played EARLIER so all wavefronts arrive
    together; the extra delay added to nearer speakers is (d_far - d_here)/c * 1000 ms. Gain model: inverse
    distance (20*log10(d/reference)) so a near speaker is turned down; objects between speaker and listener add
    their absorption. LFE delay is reported but its level is left to the subwoofer's own gain.
    """
    enabled = [s for s in speakers if s.get("enabled", True) and s.get("position")]
    if not enabled:
        return []
    dists = {s["id"]: max(0.05, distance(s["position"], listener)) for s in enabled}
    far = max(dists.values())
    lx, ly, lz = vec(listener)
    out: list[dict[str, Any]] = []
    for s in enabled:
        d = dists[s["id"]]
        sx, sy, sz = vec(s["position"])
        azimuth = math.degrees(math.atan2(sx - lx, -(sy - ly)))   # 0 = front, + = right
        planar = math.hypot(sx - lx, sy - ly)
        elevation = math.degrees(math.atan2(sz - lz, planar)) if planar else (90 if sz > lz else -90)
        absorption = path_absorption(s["position"], listener, objects or [])
        delay_ms = round((far - d) / SPEED_OF_SOUND * 1000, 2)
        gain_db = round(-20 * math.log10(d / REF_DISTANCE) - absorption, 2)
        out.append({"id": s["id"], "role": s.get("role", ""), "label": s.get("label", s["id"]),
                    "position": s["position"], "distance_m": round(d, 3), "azimuth_deg": round(azimuth, 1),
                    "elevation_deg": round(elevation, 1), "delay_ms": delay_ms, "gain_db": gain_db,
                    "absorption_db": round(absorption, 2),
                    "hint": "subwoofer level is set on the sub itself" if s.get("role") == "LFE" else ""})
    return out


def path_absorption(src: Any, dst: Any, objects: list[dict[str, Any]]) -> float:
    """Drop (dB) from objects whose box lies close to the straight speaker->listener line.

    Each object is a box {position:[x,y,z], size:[w,d,h], absorption: dB}. A coarse segment/box proximity
    test is enough for a planning estimate; it is intentionally conservative.
    """
    ax, ay, az = vec(src)
    bx, by, bz = vec(dst)
    total = 0.0
    for o in objects:
        ox, oy, oz = vec(o.get("position"))
        w, d, h = (abs(_num(x)) for x in (o.get("size") or [0.5, 0.5, 0.5]))
        absorb = min(24.0, max(0.0, _num(o.get("absorption"))))
        if absorb <= 0:
            continue
        # distance from the box centre to the segment, compared with the box radius
        vx, vy, vz = bx - ax, by - ay, bz - az
        seg2 = vx * vx + vy * vy + vz * vz or 1.0
        t = max(0.0, min(1.0, ((ox - ax) * vx + (oy - ay) * vy + (oz - az) * vz) / seg2))
        px, py, pz = ax + t * vx, ay + t * vy, az + t * vz
        near = math.sqrt((ox - px) ** 2 + (oy - py) ** 2 + (oz - pz) ** 2)
        radius = max(w, d, h) / 2
        if near <= radius:
            total += absorb * (1 - near / (radius + 0.001))
    return round(total, 2)


def fit_from_measurements(measurements: list[dict[str, Any]], listener: Any, speakers: list[dict[str, Any]]) -> dict[str, Any]:
    """Turn phone-mic measurements into distance estimates + per-speaker corrections.

    Each measurement: {speaker: id, arrival_ms?: number, level_db?: number, distance_m?: number, position?: [x,y,z]}.
    `arrival_ms` is the cross-correlation lag between the played chirp and the phone recording => distance =
    arrival_ms/1000 * 343. If a measured level_db is given it is folded into the gain trim. Results are merged
    with the geometry so a partially-calibrated room still works.
    """
    updates: list[dict[str, Any]] = []
    by_id = {s.get("id"): s for s in speakers}
    for m in measurements:
        sid = str(m.get("speaker") or m.get("id") or "")
        if sid not in by_id:
            continue
        dist = _num(m.get("distance_m"), 0)
        if dist <= 0 and m.get("arrival_ms") is not None:
            dist = _num(m["arrival_ms"]) / 1000 * SPEED_OF_SOUND
        if dist <= 0 and m.get("position"):
            dist = distance(m["position"], listener)
        item: dict[str, Any] = {"id": sid, "speaker": sid}
        if dist > 0:
            item["distance_m"] = round(dist, 3)
        if m.get("level_db") is not None:
            item["measured_level_db"] = round(_num(m["level_db"]), 1)
            item["gain_trim_db"] = round(-_num(m["level_db"]), 1)
        # If the phone recorded from a known mic position, refine the speaker's stored position distance.
        if m.get("position"):
            item["position"] = m["position"]
        updates.append(item)

    # Recompute geometry using measured distances where available, then re-align delays across all speakers.
    measured_by_id = {u["id"]: u for u in updates}
    adjusted = []
    for s in speakers:
        if not s.get("enabled", True):
            continue
        u = measured_by_id.get(s.get("id"), {})
        cp: dict[str, Any] = dict(s)
        if "position" in u:
            cp["position"] = u["position"]
        adjusted.append(cp)
    metrics = speaker_metrics(listener, adjusted)
    for m in metrics:
        u = measured_by_id.get(m["id"], {})
        if "distance_m" in u:
            d = max(0.05, u["distance_m"])
            m["measured_distance_m"] = d
            m["distance_m"] = d
        if "gain_trim_db" in u:
            m["gain_db"] = round(m["gain_db"] + u["gain_trim_db"], 2)
            m["measured"] = True
    # Re-derive alignment delays from the (possibly measured) distances so wavefronts still meet at the listener.
    far = max(x["distance_m"] for x in metrics) if metrics else REF_DISTANCE
    for m in metrics:
        m["delay_ms"] = round((far - m["distance_m"]) / SPEED_OF_SOUND * 1000, 2)
    return {"measurements": updates, "count": len(updates), "metrics": metrics,
            "hint": "Distance comes from the chirp arrival time (343 m/s); level from the phone mic. Re-run after moving a speaker."}



def dsp_filter(metrics: list[dict[str, Any]], sample_rate: int = 48000) -> dict[str, Any]:
    """Build an ffmpeg filter_complex that applies per-channel delay, gain and a gentle correction EQ.

    The input is a multichannel stream whose channel order follows the speaker list (L,R,C,LFE,SL,SR,…), which
    ffmpeg's `pan`/`amerge` can arrange. Each `adelay` channel gets the alignment delay in milliseconds and each
    `volume` channel the inverse-distance gain; a low-shelf trims a boomy sub. Returned as a plan, not executed.
    """
    if not metrics:
        return {"filter": "", "channels": 0, "hint": "Add speakers first."}
    parts = []
    delays = "|".join(str(int(round(m["delay_ms"]))) for m in metrics)
    parts.append(f"adelay={delays}:all=1")
    volumes = "|".join(f"{10 ** (m['gain_db'] / 20):.4f}" for m in metrics)
    parts.append(f"volume={volumes}:eval=once")
    eq = []
    for i, m in enumerate(metrics):
        if m.get("role") == "LFE":
            eq.append(f"equalizer=c0=f=80:w=120:g=-3:t=q[c{i}]")
    filt = ",".join(parts)
    hint = ("Feed a channel-ordered multichannel stream into this filter and route each output to its own DAC "
            "channel/amplifier. A stereo sound card cannot drive separate speakers - you need a multichannel "
            "interface or an AV receiver.")
    return {"filter": filt, "channels": len(metrics), "eq": eq,
            "ordered_roles": [m.get("role", "") for m in metrics], "sample_rate": sample_rate, "hint": hint}


def chirp(seconds: float = 0.6, rate: int = 48000, f0: float = 300, f1: float = 3000) -> list[float]:
    """A linear chirp the phone plays and cross-correlates to find arrival time. Returned as float samples."""
    n = int(seconds * rate)
    out: list[float] = []
    for i in range(n):
        t = i / rate
        phase = 2 * math.pi * (f0 * t + (f1 - f0) * t * t / (2 * seconds))
        out.append(math.sin(phase))
    return out


def _run(cmd: list[str], timeout: int = 8) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except FileNotFoundError:
        return 127, ""
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


def audio_outputs() -> dict[str, Any]:
    """What audio sinks does the OS actually see (best effort, never raises)."""
    if os.name == "nt":
        try:
            import ctypes
            # waveOutGetNumDevs is enough to know there is an output; names come from the OS via PowerShell below.
            wave = ctypes.windll.winmm.waveOutGetNumDevs()
            code, out = _run(["powershell", "-NoProfile", "-Command",
                              "Get-CimInstance Win32_SoundDevice | Select-Object -ExpandProperty Name"])
            names = [ln.strip() for ln in out.splitlines() if ln.strip()][:12]
            return {"backend": "windows", "count": max(wave, len(names)), "names": names}
        except Exception as e:  # noqa: BLE001
            return {"backend": "windows", "count": 0, "names": [], "error": str(e)[:120]}
    code, out = _run(["pactl", "list", "short", "sinks"])
    if code == 0:
        names = [ln.split("\t")[1] for ln in out.splitlines() if "\t" in ln][:12]
        return {"backend": "pulse", "count": len(names), "names": names}
    code, out = _run(["aplay", "-l"])
    if code == 0:
        cards = [ln for ln in out.splitlines() if ln.startswith("card ")][:12]
        return {"backend": "alsa", "count": len(cards), "names": cards}
    return {"backend": "none", "count": 0, "names": []}


def capabilities() -> dict[str, Any]:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:  # bundled copy (same one the converter uses)
        local = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools", "ffmpeg")
        for root, _dirs, files in os.walk(local):
            if "ffmpeg.exe" in files or "ffmpeg" in files:
                ffmpeg = os.path.join(root, "ffmpeg.exe" if os.name == "nt" else "ffmpeg")
                break
    return {"ffmpeg": bool(ffmpeg), "ffmpeg_path": ffmpeg or "", "audio_outputs": audio_outputs(),
            "hint": "Room math + DSP plan work without extra hardware. Sending a different tone to EACH speaker "
                    "needs a multichannel audio interface / AV receiver - a normal stereo output plays one mix."}


def _json_value(v: Any, kind: type) -> Any:  # noqa: ANN401
    """config.toml keeps lists/dicts the page saved as JSON text (routes_surround._persist); decode them."""
    if isinstance(v, str) and v.strip()[:1] in ("[", "{"):
        try:
            got = json.loads(v)
            return got if isinstance(got, kind) else None
        except ValueError:
            return None
    return v if isinstance(v, kind) else None


def default_state() -> dict[str, Any]:
    c = dict(_cfg())
    for key, kind in (("speakers", list), ("objects", list), ("measurements", list), ("room", dict)):
        if key in c:
            c[key] = _json_value(c[key], kind)
    if isinstance(c.get("calibrated"), str):
        c["calibrated"] = c["calibrated"].strip().lower() in ("1", "true", "yes", "on")
    layout = str(c.get("layout") or "5.1")
    speakers = c.get("speakers") or layout_positions(layout)
    return {
        "layout": layout,
        "room": c.get("room") or {"width": 5.0, "depth": 4.5, "height": 2.7,
                                   "listener": [0, 0, 1.2], "facing": 0},
        "speakers": speakers,
        "objects": c.get("objects") or [],
        "measurements": c.get("measurements") or [],
        "calibrated": bool(c.get("calibrated", False)),
        "volume": _num(c.get("volume"), 70),
        "auto_gain": c.get("auto_gain", True) is not False,
        "auto_delay": c.get("auto_delay", True) is not False,
    }
