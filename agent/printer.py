"""3D printer (2026-12-19, owner's picks; the printer is an Anycubic Vyper): what it is doing, pause / stop, the camera that
pauses a print that goes wrong, filament per spool, and the model library with preview pictures.

The Vyper has no network of its own: a small computer on its USB cable runs OctoPrint or Klipper/Moonraker, and this talks to
that. The model library and the filament list work without a printer."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import os
import re
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

import jsonfile
from server_config import CFG, CONFIG_PATH

STATE = CONFIG_PATH.parent / "printer.json"
THUMBS = CONFIG_PATH.parent / "printer-previews"
BED = (245, 245, 260)                                   # Vyper, mm
DENSITY = {"PLA": 1.24, "PETG": 1.27, "TPU": 1.21, "ABS": 1.04, "ASA": 1.07, "PC": 1.2, "NYLON": 1.14}
_lock = threading.RLock()


def state() -> dict[str, Any]:
    d = jsonfile.load(STATE, {}) or {}
    for k, v in (("kind", ""), ("url", ""), ("key", ""), ("camera", ""), ("watch", True), ("stop", False), ("spools", []), ("active", ""), ("folders", []), ("job", {}), ("log", [])):
        d.setdefault(k, v)
    return d


def save(d: dict[str, Any]) -> None:
    with _lock:
        jsonfile.save(STATE, d)


def change(**new: Any) -> None:  # noqa: ANN401
    with _lock:
        save({**state(), **new})


# ------------------------------------------------------------------ the printer
def _http(method: str, path: str, body: Any = None, d: dict[str, Any] | None = None) -> Any:  # noqa: ANN401
    d = d or state()
    if not d["url"]:
        raise ValueError("No printer is connected yet.")
    h = {"Content-Type": "application/json", **({"X-Api-Key": d["key"]} if d["key"] else {})}
    r = urllib.request.Request(d["url"].rstrip("/") + path, method=method, headers=h, data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(r, timeout=8) as x:
            raw = x.read(2_000_000)
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        if e.code == 409:                        # OctoPrint: the printer itself is off, or there is nothing to pause
            return {"off": True}
        raise ValueError("The key is wrong." if e.code in (401, 403) else f"The printer's computer answered with error {e.code}.") from None
    except (OSError, ValueError) as e:
        raise ValueError(f"The printer's computer does not answer ({getattr(e, 'reason', e)}).") from None


def connect(kind: str, url: str, key: str, camera: str) -> dict[str, Any]:
    url = url.strip().rstrip("/")
    if url and not url.startswith(("http://", "https://")):
        url = "http://" + url
    old = state()
    new = {"url": url, "key": key.strip() or old["key"], "camera": camera.strip()}
    if not url:
        change(**{**new, "kind": "", "key": ""})
        return {"message": "The printer is disconnected."}
    d, err = {**old, **new}, ValueError("The printer's computer answered with nothing.")
    for k in ([kind] if kind in ("octoprint", "moonraker") else ["moonraker", "octoprint"]):
        try:
            r = _http("GET", "/printer/info" if k == "moonraker" else "/api/version", d=d)
            if r:
                change(**new, kind=k)
                return {"message": f"Connected to {'Moonraker' if k == 'moonraker' else 'OctoPrint'}."}
        except ValueError as e:
            err = e
    raise err


def now() -> dict[str, Any]:
    """{state, file, pct, left_s, nozzle, bed, used_mm} in one shape for both programs."""
    d = state()
    if not d["kind"]:
        return {"state": "Not connected", "busy": False}
    if d["kind"] == "moonraker":
        s = _http("GET", "/printer/objects/query?print_stats&virtual_sdcard&extruder&heater_bed")["result"]["status"]
        ps, pct = s.get("print_stats") or {}, float((s.get("virtual_sdcard") or {}).get("progress") or 0) * 100
        el = float(ps.get("print_duration") or 0)
        st = {"printing": "Printing", "paused": "Paused", "complete": "Finished", "standby": "Ready", "cancelled": "Stopped", "error": "Error"}.get(ps.get("state"), str(ps.get("state")))
        return {"state": st, "busy": st in ("Printing", "Paused"), "file": ps.get("filename") or "", "pct": round(pct), "left_s": int(el * (100 - pct) / pct) if pct > 2 else 0,
                "nozzle": round((s.get("extruder") or {}).get("temperature") or 0), "bed": round((s.get("heater_bed") or {}).get("temperature") or 0), "used_mm": float(ps.get("filament_used") or 0)}
    p, j = _http("GET", "/api/printer"), _http("GET", "/api/job")
    if p.get("off"):
        return {"state": "Printer is off", "busy": False}
    t, jb, pr = p.get("temperature") or {}, j.get("job") or {}, j.get("progress") or {}
    pct = float(pr.get("completion") or 0)
    f = p.get("state", {}).get("flags") or {}
    st = "Paused" if f.get("paused") or f.get("pausing") else "Printing" if f.get("printing") else "Finished" if pct >= 100 else "Ready"
    whole = sum(float((x or {}).get("length") or 0) for x in (jb.get("filament") or {}).values())
    return {"state": st, "busy": st in ("Printing", "Paused"), "file": (jb.get("file") or {}).get("name") or "", "pct": round(pct), "left_s": int(pr.get("printTimeLeft") or 0),
            "nozzle": round((t.get("tool0") or {}).get("actual") or 0), "bed": round((t.get("bed") or {}).get("actual") or 0), "used_mm": whole * pct / 100}


def command(what: str) -> dict[str, Any]:
    if what not in ("pause", "resume", "cancel"):
        raise ValueError("unknown command")
    if state()["kind"] == "moonraker":
        r = _http("POST", f"/printer/print/{what}", {})
    else:
        r = _http("POST", "/api/job", {"command": "cancel"} if what == "cancel" else {"command": "pause", "action": what})
    if isinstance(r, dict) and r.get("off"):
        raise ValueError("The printer is off, or it is not printing.")
    return {"message": {"pause": "Pausing.", "resume": "Going on.", "cancel": "Stopping the print."}[what]}


def camera_url(d: dict[str, Any] | None = None) -> str:
    d = d or state()
    return d["camera"] or (d["url"].rstrip("/") + "/webcam/?action=snapshot" if d["url"] else "")


def picture() -> bytes:
    u = camera_url()
    if not u:
        raise ValueError("No camera is set.")
    try:
        with urllib.request.urlopen(u, timeout=8) as r:
            b = r.read(10_000_000)
    except (OSError, ValueError) as e:
        raise ValueError(f"The camera does not answer ({e}).") from None
    if b[:3] != b"\xff\xd8\xff" and b[:4] != b"\x89PNG":
        raise ValueError("The camera address does not give a single picture.")
    return b


# ------------------------------------------------------------------ the watcher
ASK = ("This is a photo of a 3D printer that is printing. Has the print failed: loose tangled plastic strings like spaghetti, or the part knocked off the bed? "
       "Answer with one word: FAILED or FINE.")
_bad = {"n": 0}


def judge(answer: str) -> bool | None:
    """True = failed, False = fine, None = no clear answer (never acted on)."""
    w = re.findall(r"[a-z]+", answer.lower())
    bad, ok = "failed" in w or "spaghetti" in w, "fine" in w or "ok" in w
    return None if bad == ok or "not" in w else bad


def grams(mm: float, kind: str = "PLA", width: float = 1.75) -> float:
    return mm * math.pi * (width / 2) ** 2 / 1000 * DENSITY.get(kind.upper(), 1.24)


def tick(look: Any = None, describe: Any = None, act: Any = None) -> dict[str, Any]:
    """Once a minute: counts filament, and while printing looks at the camera. Three clear "failed" answers in a row pause
    the print (or stop it, if the owner chose that)."""
    if not state()["kind"]:
        return {}
    n = (look or now)()
    with _lock:                                      # read after the slow network call, so a spool added meanwhile stays
        d = state()
        job = d["job"]
        if n["busy"]:
            if job.get("file") != n["file"] or n["used_mm"] + 1 < job.get("mm", 0):
                _book(d, job)
                job = {"file": n["file"], "start": int(time.time()), "mm": 0}
            job["mm"], job["pct"] = max(float(job.get("mm", 0)), n["used_mm"]), n["pct"]
            d["job"] = job
            save(d)
        elif job:
            _book(d, {**job, "mm": max(float(job.get("mm", 0)), n["used_mm"] if n.get("file") == job.get("file") else 0)})
            d["job"] = {}
            save(d)
    if n["state"] == "Printing" and d["watch"] and camera_url(d):
        try:
            bad = judge((describe or _describe)())
        except Exception:  # noqa: BLE001 - no camera or no local AI: the print itself goes on
            bad = None
        _bad["n"] = _bad["n"] + 1 if bad else 0 if bad is False else _bad["n"]
        if _bad["n"] >= 3:
            (act or command)("cancel" if d["stop"] else "pause")      # when this fails it is tried again next minute
            _bad["n"] = 0
            did = "stopped" if d["stop"] else "paused"
            change(problem={"t": int(time.time()), "file": n["file"], "did": did})
            return {"acted": did}
    else:
        _bad["n"] = 0
    return {}


def _describe() -> str:
    from routes_home import smart
    return str(smart.ai.describe_image("printer", picture(), ASK, 8).get("text", "")) if hasattr(smart, "ai") else ""


def _book(d: dict[str, Any], job: dict[str, Any]) -> None:
    """Take what a print used off the spool that is on the printer."""
    if not job or job.get("mm", 0) < 10:
        return
    sp = next((s for s in d["spools"] if s["id"] == d["active"]), None)
    g = round(grams(job["mm"], (sp or {}).get("kind", "PLA")), 1)
    if sp:
        sp["left"] = round(max(0, sp["left"] - g), 1)
    d["log"] = ([{"t": int(time.time()), "file": job["file"], "g": g, "spool": (sp or {}).get("name", "no spool chosen")}] + d["log"])[:100]


# ------------------------------------------------------------------ filament
def spool_add(name: str, kind: str, weight: Any, left: Any = "") -> dict[str, Any]:  # noqa: ANN401
    num = lambda v, dflt: float(str(v).replace(",", ".") or dflt) if str(v).strip() else dflt  # noqa: E731
    try:
        w = num(weight, 1000.0)
        rest = num(left, w)
    except ValueError:
        raise ValueError("Type the weight in grams, for example 1000.") from None
    if not name.strip() or not 0 <= rest <= w <= 20000:
        raise ValueError("Give it a name, and a rest that is not more than the full weight.")
    s = {"id": hashlib.sha1(f"{name}{time.time()}".encode()).hexdigest()[:8], "name": name.strip()[:60], "kind": (kind.strip() or "PLA").upper()[:12], "full": w, "left": rest}
    with _lock:
        d = state()
        d["spools"].append(s)
        d["active"] = d["active"] or s["id"]
        save(d)
    return {"message": f"{s['name']} added."}


def spool_do(sid: str, what: str, value: str = "") -> dict[str, Any]:
    with _lock:
        d = state()
        s = next((x for x in d["spools"] if x["id"] == sid), None)
        if s is None:
            raise ValueError("no such spool")
        if what == "use":
            d["active"] = sid
        elif what == "remove":
            d["spools"].remove(s)
            d["active"] = "" if d["active"] == sid else d["active"]
        elif what == "left":
            try:
                s["left"] = min(s["full"], max(0.0, float(value.replace(",", "."))))
            except ValueError:
                raise ValueError("Type the grams that are left.") from None
        save(d)
    return {"message": "Saved."}


# ------------------------------------------------------------------ models
def folders() -> list[Path]:
    extra = [Path(x).expanduser() for x in [*(state()["folders"]), *((CFG.get("printer") or {}).get("folders") or [])]]
    return [p for p in dict.fromkeys([Path.home() / "3D models", Path.home() / "projects", *extra]) if p.is_dir()]


_models: dict[str, Any] = {"at": 0.0, "rows": {}}
SKIP = {"node_modules", ".git", "build", "__pycache__", ".venv", "venv", "site-packages"}


def models(force: bool = False) -> dict[str, dict[str, Any]]:
    if force or time.time() - _models["at"] > 600:
        rows = {}
        for root in folders():
            for dp, dns, fns in os.walk(root):
                dns[:] = [x for x in dns if x not in SKIP and not x.startswith(".")]
                for f in fns:
                    if f.lower().endswith((".stl", ".3mf", ".gcode")):
                        p = Path(dp, f)
                        try:
                            st = p.stat()
                        except OSError:
                            continue
                        rows[hashlib.sha1(str(p).encode()).hexdigest()[:12]] = {"path": p, "name": p.stem.replace("_", " "), "kind": p.suffix[1:].upper(), "size": st.st_size, "at": st.st_mtime, "dir": str(p.parent.relative_to(root.parent))}
        _models.update(at=time.time(), rows=rows)
    return _models["rows"]


def read_stl(b: bytes) -> Any:  # noqa: ANN401
    """Triangles as an (n, 3, 3) array."""
    import numpy as np
    n = struct.unpack_from("<I", b, 80)[0] if len(b) >= 84 else 0
    if n and len(b) >= 84 + n * 50 and (len(b) == 84 + n * 50 or not b.lstrip().startswith(b"solid")):
        raw = np.frombuffer(b, dtype=np.dtype([("n", "<3f4"), ("v", "<9f4"), ("a", "<u2")]), count=n, offset=84)
        return raw["v"].reshape(-1, 3, 3).astype(np.float64)
    v = re.findall(rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)", b)
    return np.array(v[:len(v) // 3 * 3], dtype=np.float64).reshape(-1, 3, 3)


def read_3mf(p: Path) -> Any:  # noqa: ANN401
    import numpy as np
    import xml.etree.ElementTree as ET
    out = []
    with zipfile.ZipFile(p) as z:
        for n in z.namelist():
            if not n.endswith(".model") or z.getinfo(n).file_size > 300_000_000:
                continue
            raw = z.read(n)
            if b"<!DOCTYPE" in raw[:2000] or b"<!ENTITY" in raw[:2000]:
                continue
            for m in ET.fromstring(raw).iter("{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}mesh"):
                ns = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
                v = np.array([[float(x.get(k)) for k in "xyz"] for x in m.iter(ns + "vertex")])
                t = np.array([[int(x.get(k)) for k in ("v1", "v2", "v3")] for x in m.iter(ns + "triangle")])
                if len(v) and len(t):
                    out.append(v[t])
    return np.concatenate(out) if out else np.zeros((0, 3, 3))


def measure(t: Any) -> dict[str, Any]:  # noqa: ANN401
    """Size in mm, volume, and what a print of it needs at about 20 % filling."""
    import numpy as np
    if not len(t):
        return {"size": "empty", "fits": True, "g": 0}
    d = t.reshape(-1, 3).max(0) - t.reshape(-1, 3).min(0)
    vol = abs(float(np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])).sum()) / 6)
    area = float(np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1).sum() / 2)
    solid = min(vol, area * 1.0)                                       # walls of about 1 mm
    g = (solid + (vol - solid) * .2) / 1000 * 1.24
    a, b = sorted(d[:2]), sorted(BED[:2])
    return {"size": " x ".join(f"{x:.0f}" for x in d) + " mm", "fits": bool(a[0] <= b[0] and a[1] <= b[1] and d[2] <= BED[2]), "g": round(g)}


def draw(t: Any, side: int = 500) -> bytes:  # noqa: ANN401
    """A shaded picture of the model from above at an angle (a small z-buffer renderer, no graphics card needed)."""
    import numpy as np
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (side, side), (30, 20, 22))
    if len(t):
        if len(t) > 120_000:
            t = t[:: len(t) // 120_000 + 1]
        c = (t.reshape(-1, 3).max(0) + t.reshape(-1, 3).min(0)) / 2
        a, e = math.radians(35), math.radians(28)
        rz = np.array([[math.cos(a), -math.sin(a), 0], [math.sin(a), math.cos(a), 0], [0, 0, 1]])
        p = (t - c) @ rz.T
        x, y, z = p[..., 0], p[..., 1], p[..., 2]
        u, v, depth = x, z * math.cos(e) + y * math.sin(e), y * math.cos(e) - z * math.sin(e)
        s = side * .86 / max(float(np.ptp(u)), float(np.ptp(v)), 1e-6)
        sx, sy = side / 2 + (u - (u.max() + u.min()) / 2) * s, side / 2 - (v - (v.max() + v.min()) / 2) * s
        nr = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
        ln = np.linalg.norm(nr, axis=1)
        nr = nr / np.where(ln > 0, ln, 1)[:, None]
        light = .35 + .65 * np.abs(nr @ (np.array([-.4, -.7, .6]) / np.linalg.norm([-.4, -.7, .6])))
        g = ImageDraw.Draw(img)
        for i in np.argsort(-depth.mean(1)):                          # far triangles first
            k = light[i]
            g.polygon([(sx[i, j], sy[i, j]) for j in range(3)], fill=(int(240 * k), int(128 * k), int(84 * k)))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85)
    return out.getvalue()


def gcode_info(p: Path) -> dict[str, Any]:
    """Picture, time and filament the slicer wrote into the file (start and end only)."""
    with open(p, "rb") as f:
        head = f.read(600_000)
        f.seek(max(0, p.stat().st_size - 200_000))
        text = (head + b"\n" + f.read()).decode("latin-1")
    best: tuple[int, bytes] = (0, b"")
    for m in re.finditer(r"; thumbnail(?:_JPG)? begin (\d+)[x ](\d+) \d+\n(.*?); thumbnail(?:_JPG)? end", text, re.S):
        try:
            b = base64.b64decode(re.sub(r"[;\s]", "", m[3]))
        except ValueError:
            continue
        if int(m[1]) > best[0]:
            best = (int(m[1]), b)
    tm = re.search(r"; estimated printing time[^=]*= *([^\n]+)", text)
    cura = re.search(r";TIME:(\d+)", text)
    g = re.search(r"; (?:total )?filament used \[g\] *= *([\d.]+)", text)
    mm = re.search(r"; filament used \[mm\] *= *([\d.]+)", text) or re.search(r";Filament used: *([\d.]+)m", text)
    t = tm[1].strip() if tm else f"{int(cura[1]) // 3600}h {int(cura[1]) % 3600 // 60}m" if cura else ""
    gr = float(g[1]) if g else grams(float(mm[1]) * (1000 if "Filament used:" in mm[0] else 1)) if mm else 0
    return {"pic": best[1], "time": t, "g": round(gr)}


def _thumb(mid: str, m: dict[str, Any], ext: str) -> Path:
    return THUMBS / f"{mid}-{int(m['at'])}-{m['size']}{ext}"


def preview(mid: str) -> tuple[bytes, dict[str, Any]]:
    """(picture, facts) of a model, made once per version of the file."""
    m = models().get(mid)
    if m is None:
        raise KeyError("no such model")
    THUMBS.mkdir(exist_ok=True)
    pic, info = _thumb(mid, m, ".jpg"), _thumb(mid, m, ".json")
    if not pic.exists() or not info.exists():
        for old in THUMBS.glob(f"{mid}-*"):
            old.unlink(missing_ok=True)
        if m["size"] > 250_000_000:
            raise ValueError("That model is too big for a picture.")
        if m["kind"] == "GCODE":
            g = gcode_info(m["path"])
            body, facts = g.pop("pic") or draw([]), {**g, "size": "", "fits": True}
        else:
            t = read_stl(m["path"].read_bytes()) if m["kind"] == "STL" else read_3mf(m["path"])
            body, facts = draw(t), {**measure(t), "time": ""}
        pic.write_bytes(body)
        jsonfile.save(info, facts, indent=None)           # last: the pair counts as made once this one exists
    return pic.read_bytes(), json.loads(info.read_text())


def model_rows(q: str = "", limit: int = 60) -> list[dict[str, Any]]:
    rows = [{"id": k, **{x: v for x, v in m.items() if x != "path"}} for k, m in models().items() if q.lower() in f"{m['name']} {m['dir']}".lower()]
    rows = sorted(rows, key=lambda r: -r["at"])[:limit]
    for r in rows:
        f = jsonfile.load(_thumb(r["id"], r, ".json"), {})
        r["line"] = " · ".join(x for x in (r["kind"], f.get("size", ""), f"about {f['g']} g" if f.get("g") else "", f.get("time", ""), "" if f.get("fits", True) else "too big for the Vyper", r["dir"]) if x)
    return rows


def send(mid: str) -> dict[str, Any]:
    """Put a sliced file on the printer's computer (it is not started)."""
    d, m = state(), models().get(mid)
    if m is None or m["kind"] != "GCODE":
        raise ValueError("Only sliced files (.gcode) can go to the printer. Slice the model first.")
    if not d["kind"]:
        raise ValueError("No printer is connected yet.")
    b = "----homelab" + hashlib.sha1(str(time.time()).encode()).hexdigest()
    body = f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{re.sub(chr(34), "", m["path"].name)}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode() + m["path"].read_bytes() + f"\r\n--{b}--\r\n".encode()
    r = urllib.request.Request(d["url"].rstrip("/") + ("/server/files/upload" if d["kind"] == "moonraker" else "/api/files/local"), data=body, method="POST",
                               headers={"Content-Type": f"multipart/form-data; boundary={b}", **({"X-Api-Key": d["key"]} if d["key"] else {})})
    try:
        with urllib.request.urlopen(r, timeout=300):
            pass
    except OSError as e:
        raise ValueError(f"The printer's computer did not take it ({e}).") from None
    return {"message": f"{m['path'].name} is on the printer. Start it there when the bed is clear."}


# ------------------------------------------------------------------ for the page
def _t(s: int) -> str:
    return f"{s // 3600} h {s % 3600 // 60} min" if s >= 3600 else f"{s // 60} min" if s else "unknown"


def page() -> dict[str, Any]:
    d = state()
    try:
        n = now()
    except ValueError as e:
        n = {"state": str(e), "busy": False}
    sp = next((s for s in d["spools"] if s["id"] == d["active"]), None)
    return {"state": n["state"], "file": n.get("file") or "nothing", "pct": f"{n.get('pct', 0)} %", "left": _t(n.get("left_s", 0)) if n["busy"] else "", "temps": f"{n.get('nozzle', 0)} °C nozzle, {n.get('bed', 0)} °C bed",
            "spool": f"{sp['name']}: {sp['left']:.0f} g left" if sp else "none chosen", "watch": ("on, " + ("stops" if d["stop"] else "pauses") + " the print") if d["watch"] else "off",
            "spools": [{**s, "line": f"{s['left']:.0f} of {s['full']:.0f} g left, about {s['left'] / (grams(1000, s['kind']) or 1):.0f} m" + (" · on the printer" if s["id"] == d["active"] else "") + (" · almost empty" if s["left"] < 60 else "")} for s in d["spools"]],
            "log": [{"file": x["file"], "line": f"{x['g']} g from {x['spool']}, {time.strftime('%d %b %H:%M', time.localtime(x['t']))}"} for x in d["log"][:15]]}


def alerts() -> list[dict[str, str]]:
    d = state()
    p = d.get("problem") or {}
    out = [{"id": f"print:{p['t']}", "x": f"The camera saw the print {p['file']} going wrong three times in a row: it was {p['did']}."}] if p and time.time() - p["t"] < 86400 else []
    sp = next((s for s in d["spools"] if s["id"] == d["active"]), None)
    if sp and sp["left"] < 60:
        out.append({"id": f"spool:{sp['id']}", "x": f"The filament {sp['name']} is almost empty: {sp['left']:.0f} g left."})
    return out
