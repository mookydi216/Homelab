"""Custom programs (2026-11-22): small apps that live on the server and show up in the phone under
Server > Machines > Custom programs. Each one can be downloaded ("installed") from the app, and draws its screen
as a server-driven panel (see panels.py), so a new program never needs a new phone app.

Files live in ~/Downloads/Programs/<id>/ - the phone plays them with its normal file player (root "downloads").

Programs
  voyager   The Voyager Golden Record: the 31 tracks, the greetings, the book's pictures, and a decoder that turns the
            record's image-encoded audio back into pictures.
  numbers   Numbers stations: The Conet Project (archive.org ird059), a 4-CD archive of shortwave numbers stations.
  iss       ISS: where it is now, the next passes over the house, and an SSTV decoder (ISS ARISS events send
            PD120 / PD180 pictures; Martin M1, Scottie S1 and Robot 36 work too).
  noaa      Weather-satellite APT decoder: turns a NOAA APT recording (WAV) into the picture.
  morse     Morse trainer (makes practice audio at any speed) and decoder (WAV -> text).
  apod      NASA Astronomy Picture of the Day, kept offline (fetched daily once installed).
  sky       Tonight's sky over the house: sun, moon phase, planets and bright stars, with a sky chart.
  quakes    Earthquakes (USGS) and space weather (NOAA SWPC: Kp index, aurora chance).
"""

from __future__ import annotations

import io
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable

ROOT = Path.home() / "Downloads" / "Programs"
TORRENTS = Path.home() / "Downloads" / "torrents"
UA = {"User-Agent": "Mozilla/5.0 (Homelab custom programs)"}
FILE_ROOT = "downloads"      # the phone's file root that holds ROOT
AUDIO = {".mp3", ".flac", ".ogg", ".wav", ".m4a", ".opus"}
IMAGES = {".jpg", ".jpeg", ".png", ".gif", ".webp"}

CATALOG: list[dict[str, Any]] = [
    {"id": "voyager", "title": "Voyager Golden Record", "icon": "music",
     "sub": "The 31 tracks and greetings, the book's pictures, and an image decoder for the record's picture audio",
     "sources": [{"archive": "voyager-golden-record-cd-ozma", "ext": [".mp3"], "into": "tracks"},
                 {"archive": "voyager-golden-record-book-ozma", "ext": [".epub"], "into": "book"},
                 {"archive": "Voyager1", "ext": [".mp3", ".ogg"], "into": "nasa"}], "mb": 900},
    {"id": "numbers", "title": "Numbers stations", "icon": "radio",
     "sub": "The Conet Project: shortwave numbers stations from 1960s-1990s (4 CDs, archive.org)",
     "sources": [{"archive": "ird059", "ext": [".mp3"], "into": "tracks"}], "mb": 190},
    {"id": "iss", "title": "ISS tracker + SSTV", "icon": "satellite",
     "sub": "Where the space station is, its next passes over the house, and an SSTV picture decoder", "sources": [], "mb": 0},
    {"id": "noaa", "title": "Weather satellite (APT)", "icon": "satellite",
     "sub": "Decode a NOAA APT recording (WAV) into the satellite picture", "sources": [], "mb": 0},
    {"id": "morse", "title": "Morse trainer", "icon": "radio",
     "sub": "Practice audio at any speed, and a decoder that reads Morse from a recording", "sources": [], "mb": 0},
    {"id": "apod", "title": "NASA picture of the day", "icon": "photo",
     "sub": "NASA's Image of the Day with its story, kept offline (a new one each morning)", "sources": [], "mb": 0},
    {"id": "sky", "title": "Tonight's sky", "icon": "star",
     "sub": "Moon phase, planets and bright stars over the house tonight, with a sky chart", "sources": [], "mb": 0},
    {"id": "quakes", "title": "Earthquakes + space weather", "icon": "pulse",
     "sub": "Recent earthquakes (USGS), the Kp index and aurora chance (NOAA)", "sources": [], "mb": 0},
]
BY_ID = {p["id"]: p for p in CATALOG}
_jobs: dict[str, dict[str, Any]] = {}
_lock = threading.Lock()


def home(pid: str) -> Path:
    if pid not in BY_ID:
        raise KeyError(pid)
    return ROOT / pid


def installed(pid: str) -> bool:
    return (home(pid) / ".installed").exists()


def listing() -> list[dict[str, Any]]:
    out = []
    for p in CATALOG:
        job = _jobs.get(p["id"]) or {}
        size = sum(f.stat().st_size for f in home(p["id"]).rglob("*") if f.is_file()) if home(p["id"]).exists() else 0
        out.append({k: p[k] for k in ("id", "title", "sub", "icon", "mb")} |
                   {"installed": installed(p["id"]), "bytes": size, "job": {k: v for k, v in job.items() if k != "thread"}})
    return out


# --------------------------------------------------------------------------- install (archive.org, or the torrent you have)
def _get(url: str, timeout: float = 60) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read()


def _download(url: str, dest: Path, progress: Callable[[int], None]) -> None:
    tmp = dest.with_suffix(dest.suffix + ".part")
    have = tmp.stat().st_size if tmp.exists() else 0
    req = urllib.request.Request(url, headers={**UA, **({"Range": f"bytes={have}-"} if have else {})})
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "ab" if have and r.status == 206 else "wb") as f:   # not 206 = the whole file again
        while chunk := r.read(1 << 20):
            f.write(chunk)
            progress(len(chunk))
    tmp.rename(dest)


def install(pid: str) -> dict[str, Any]:
    """Start installing in the background; poll listing() for progress."""
    p = BY_ID[pid]
    with _lock:
        if (_jobs.get(pid) or {}).get("running"):
            return {"started": False, "running": True}
        job = {"running": True, "done_bytes": 0, "total_bytes": 0, "file": "", "error": "", "started": time.time()}
        _jobs[pid] = job

    def run() -> None:
        try:
            d = home(pid)
            d.mkdir(parents=True, exist_ok=True)
            for src in p["sources"]:
                into = d / src["into"]
                into.mkdir(exist_ok=True)
                ident = src["archive"]
                local = TORRENTS / ident
                if local.is_dir():   # already downloaded by torrent: hard links, no second copy
                    for f in local.rglob("*"):
                        if f.is_file() and f.suffix.lower() in src["ext"] and not (into / f.name).exists():
                            job["file"] = f.name
                            try:
                                os.link(f, into / f.name)
                            except OSError:
                                shutil.copy2(f, into / f.name)
                    continue
                meta = json.loads(_get(f"https://archive.org/metadata/{urllib.parse.quote(ident)}"))
                files = [f for f in meta.get("files", []) if Path(f.get("name", "")).suffix.lower() in src["ext"]
                         and f.get("source") == "original"] or \
                        [f for f in meta.get("files", []) if Path(f.get("name", "")).suffix.lower() in src["ext"]]
                job["total_bytes"] += sum(int(f.get("size") or 0) for f in files)
                for f in files:
                    name = Path(f["name"]).name
                    if (into / name).exists():
                        job["done_bytes"] += int(f.get("size") or 0)
                        continue
                    job["file"] = name
                    url = f"https://archive.org/download/{urllib.parse.quote(ident)}/{urllib.parse.quote(f['name'])}"
                    _download(url, into / name, lambda n: job.__setitem__("done_bytes", job["done_bytes"] + n))
            (d / ".installed").write_text(time.strftime("%Y-%m-%d %H:%M"))
            if pid == "apod":
                apod_fetch(days=7)
        except Exception as e:  # noqa: BLE001 - shown on the phone
            job["error"] = str(e)[:200]
        finally:
            job["running"] = False
            job["file"] = ""

    threading.Thread(target=run, name=f"program-{pid}", daemon=True).start()
    return {"started": True}


def remove(pid: str) -> None:
    d = home(pid)
    if d.exists():
        shutil.rmtree(d)


# --------------------------------------------------------------------------- shared helpers
def tracks(pid: str) -> list[dict[str, Any]]:
    d = home(pid)
    out = []
    for f in sorted(d.rglob("*")) if d.exists() else []:
        if f.is_file() and f.suffix.lower() in AUDIO:
            rel = f.relative_to(Path.home() / "Downloads").as_posix()
            out.append({"name": re.sub(r"^\d+\s*-\s*", "", f.stem), "group": f.parent.name, "root": FILE_ROOT, "path": rel,
                        "size": f.stat().st_size})
    return out


def images_dir(pid: str) -> Path:
    d = home(pid) / "images"
    d.mkdir(parents=True, exist_ok=True)
    return d


def images(pid: str) -> list[dict[str, Any]]:
    d = images_dir(pid)
    rows = []
    for f in sorted(d.rglob("*"), key=lambda x: x.stat().st_mtime, reverse=True):
        if f.is_file() and f.suffix.lower() in IMAGES:
            rel = f.relative_to(d).as_posix()
            cap = f.with_suffix(".txt")
            rows.append({"name": f.stem.replace("_", " "), "file": rel, "image": f"/v1/programs/{pid}/img/{urllib.parse.quote(rel)}",
                         "caption": cap.read_text()[:600] if cap.exists() else "", "group": f.parent.name if f.parent != d else ""})
    return rows


def image_bytes(pid: str, rel: str, w: int = 900) -> bytes:
    d = images_dir(pid).resolve()
    f = (d / rel).resolve()
    if d not in f.parents or not f.is_file():
        raise FileNotFoundError(rel)
    from PIL import Image
    im = Image.open(f)
    im.thumbnail((w, w * 2))
    buf = io.BytesIO()
    im.convert("RGB").save(buf, "JPEG", quality=82)
    return buf.getvalue()


def downloads_path(rel: str) -> Path:
    """A file the owner picked in the app (path relative to ~/Downloads); never outside it."""
    base = (Path.home() / "Downloads").resolve()
    f = (base / rel.lstrip("/")).resolve()
    if base not in f.parents or not f.is_file():
        raise FileNotFoundError(rel)
    return f


def recordings(pid: str) -> list[dict[str, Any]]:
    """Audio files the decoders can read: this program's folder, then the Downloads folder's own WAVs."""
    rows = []
    d = home(pid)
    for f in sorted(d.rglob("*")) if d.exists() else []:
        if f.is_file() and f.suffix.lower() in AUDIO:
            rows.append({"name": f.name, "path": f.relative_to(Path.home() / "Downloads").as_posix()})
    for f in sorted((Path.home() / "Downloads").glob("*.wav")):
        rows.append({"name": f.name, "path": f.name})
    return rows[:200]


def load_audio(path: Path, rate: int) -> Any:
    """Mono float32 samples at `rate` (ffmpeg reads anything)."""
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(rate), "-f", "f32le", "-"],
                         capture_output=True, check=True, timeout=900).stdout
    return np.frombuffer(raw, dtype=np.float32).copy()


def load_audio_stereo(path: Path, rate: int) -> Any:
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "2", "-ar", str(rate), "-f", "f32le", "-"],
                         capture_output=True, check=True, timeout=900).stdout
    return np.frombuffer(raw, dtype=np.float32).reshape(-1, 2).copy()


def _save_png(pid: str, name: str, arr: Any, caption: str = "", sub: str = "decoded") -> str:
    from PIL import Image
    d = images_dir(pid) / sub
    d.mkdir(exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name)[:80] or "image"
    out = d / f"{safe}.png"
    Image.fromarray(arr).save(out)
    if caption:
        out.with_suffix(".txt").write_text(caption)
    return out.relative_to(images_dir(pid)).as_posix()


# --------------------------------------------------------------------------- Voyager
def voyager_book_pictures(limit: int = 400) -> int:
    """The book's page scans (from its EPUB) into images/book, scaled to 1400 px - the record's pictures are in it."""
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    out = images_dir("voyager") / "book"
    out.mkdir(exist_ok=True)
    n = 0
    for ep in (home("voyager") / "book").glob("*.epub"):
        with zipfile.ZipFile(ep) as z:
            names = [x for x in z.namelist() if Path(x).suffix.lower() in IMAGES]
            for i, name in enumerate(sorted(names)[:limit]):
                dest = out / f"page_{i + 1:03d}.jpg"
                if dest.exists():
                    n += 1
                    continue
                with z.open(name) as fh:
                    im = Image.open(fh)
                    im.draft("RGB", (1400, 1400))
                    im = im.convert("RGB")
                    im.thumbnail((1400, 1400))
                    im.save(dest, "JPEG", quality=85)
                n += 1
    return n


def voyager_decode(path: Path, rate: int = 48000) -> list[str]:
    """Decode the Golden Record's picture audio.

    How the record stores pictures: each picture is ~512 vertical scan lines; every line starts with a sharp
    negative sync spike and carries the line's brightness as the (inverted) waveform for ~8 ms. The two stereo
    channels hold different pictures. We find the sync spikes, cut the signal into lines, stack them as columns,
    and start a new picture whenever the gap between syncs jumps (the pause between pictures)."""
    import numpy as np
    from scipy.signal import find_peaks
    data = load_audio_stereo(path, rate)
    made: list[str] = []
    line_len = int(rate * 0.0083)

    def picture(cols: list[Any], ch: int, n: int) -> str:
        img = np.stack(cols, axis=1)
        img = (255 * (1 - (img - img.min()) / ((img.max() - img.min()) or 1))).astype(np.uint8)
        return _save_png("voyager", f"{path.stem}_ch{ch + 1}_{n:03d}", img, f"Decoded from {path.name}, channel {ch + 1}, picture {n}")

    for ch in range(2):
        x = data[:, ch]
        x = x / (np.max(np.abs(x)) or 1.0)
        peaks, _ = find_peaks(-x, height=0.5, distance=int(line_len * 0.8))
        if len(peaks) < 50:
            continue
        gaps = np.diff(peaks)
        typical = np.median(gaps)
        cols: list[Any] = []
        n_img = 0
        for a, g in zip(peaks[:-1], gaps):
            if g > typical * 3:          # pause between pictures
                if len(cols) >= 64:
                    n_img += 1
                    made.append(picture(cols, ch, n_img))
                cols = []
                continue
            seg = x[a + 3: a + int(typical) - 2]
            if len(seg) < 8:
                continue
            cols.append(np.interp(np.linspace(0, len(seg) - 1, 384), np.arange(len(seg)), seg))
        if len(cols) >= 64:
            made.append(picture(cols, ch, n_img + 1))
    return made


# --------------------------------------------------------------------------- SSTV (ISS)
# mode: (vis code, lines, width, sync ms, porch ms, [(channel, ms)], separator ms, line layout)
SSTV_MODES = {
    0x5F: ("PD120", 496, 640, 20.0, 2.08, 121.6),
    0x60: ("PD180", 496, 640, 20.0, 2.08, 183.04),
    0x5D: ("PD90", 496, 320, 20.0, 2.08, 170.24),
    0x2C: ("Martin M1", 256, 320, 4.862, 0.572, 146.432),
    0x3C: ("Scottie S1", 256, 320, 9.0, 1.5, 138.24),
    0x08: ("Robot 36", 240, 320, 9.0, 3.0, 88.0),
}


def _inst_freq(x: Any, rate: int) -> Any:
    import numpy as np
    from scipy.signal import hilbert
    a = hilbert(x)
    ph = np.unwrap(np.angle(a))
    f = np.diff(ph) * rate / (2 * np.pi)
    k = max(1, int(rate * 0.0004))
    return np.convolve(f, np.ones(k) / k, mode="same")


def _lum(f: Any) -> Any:
    import numpy as np
    return np.clip((f - 1500.0) / 800.0 * 255.0, 0, 255)


def sstv_decode(path: Path, rate: int = 11025) -> list[str]:
    """Find every SSTV picture in a recording (VIS header -> mode) and decode it."""
    import numpy as np
    x = load_audio(path, rate)
    freq = _inst_freq(x, rate)
    ms = rate / 1000.0
    made = []
    i = 0
    n_found = 0
    while i < len(freq) - int(900 * ms):
        # VIS: 300 ms leader 1900 Hz, 10 ms break 1200, 300 ms leader 1900, then 30 ms start bit 1200 + 8 bits (30 ms)
        w = freq[i:i + int(300 * ms)]
        if len(w) and abs(np.median(w) - 1900) < 60:
            j = i + int(300 * ms)
            # find the start bit after the second leader
            k = j
            limit = j + int(700 * ms)
            while k < limit and not (abs(np.median(freq[k:k + int(30 * ms)]) - 1200) < 80 and
                                     abs(np.median(freq[k - int(20 * ms):k]) - 1900) < 80):
                k += int(1 * ms)
            if k >= limit:
                i += int(50 * ms)
                continue
            while k < limit and abs(freq[k] - 1200) > 150:   # the median test can fire up to ~15 ms early
                k += 1
            bits = []
            for b in range(8):
                seg = freq[k + int((30 + 30 * b) * ms): k + int((60 + 30 * b) * ms)]
                bits.append(1 if np.median(seg) < 1200 else 0)
            code = sum(bit << n for n, bit in enumerate(bits[:7]))
            start = k + int(30 * 9 * ms + 30 * ms)
            mode = SSTV_MODES.get(code)
            if not mode:
                i = start
                continue
            img, end = _sstv_image(freq, start, rate, code)
            n_found += 1
            made.append(_save_png("iss", f"{path.stem}_{n_found:02d}_{mode[0].replace(' ', '')}", img,
                                  f"{mode[0]} picture from {path.name}"))
            i = end
            continue
        i += int(20 * ms)
    return made


def _sync_after(freq: Any, at: int, rate: int, sync_ms: float, window_ms: float) -> int:
    """Re-lock on the next line's 1200 Hz sync pulse near `at` (keeps the picture straight despite clock drift):
    the first spot in the window where a full sync length is (mostly) 1200 Hz, i.e. where the pulse begins."""
    import numpy as np
    ms = rate / 1000.0
    n = max(2, int(sync_ms * ms))
    lo, hi = max(1, at - int(2 * ms)), min(len(freq) - n, at + int(window_ms * ms))
    if hi <= lo:
        return at
    near = (np.abs(freq[lo:hi + n] - 1200) < 150).astype(float)
    frac = np.convolve(near, np.ones(n) / n, mode="valid")[: hi - lo]
    good = np.flatnonzero(frac > 0.8)
    return lo + int(good[0]) if good.size else at


def _sstv_image(freq: Any, start: int, rate: int, code: int) -> tuple[Any, int]:
    import numpy as np
    name, lines, width, sync, porch, chan = SSTV_MODES[code]
    ms = rate / 1000.0

    def scan(at: float, dur: float) -> Any:
        at = int(round(at))
        seg = freq[at: at + int(round(dur * ms))]
        if len(seg) < 4:
            return np.zeros(width)
        return np.interp(np.linspace(0, len(seg) - 1, width), np.arange(len(seg)), _lum(seg))

    out = np.zeros((lines, width, 3), dtype=np.uint8)
    pos = start
    if name.startswith("PD"):
        for pair in range(lines // 2):
            pos = _sync_after(freq, int(round(pos)), rate, sync, 6)
            p = pos + (sync + porch) * ms
            y1 = scan(p, chan); p += chan * ms
            ry = scan(p, chan); p += chan * ms
            by = scan(p, chan); p += chan * ms
            y2 = scan(p, chan); p += chan * ms
            for row, y in ((2 * pair, y1), (2 * pair + 1, y2)):
                r = y + 1.402 * (ry - 128)
                g = y - 0.344 * (by - 128) - 0.714 * (ry - 128)
                b = y + 1.772 * (by - 128)
                out[row] = np.clip(np.stack([r, g, b], axis=1), 0, 255)
            pos = p
    elif name == "Robot 36":
        prev_c = np.full(width, 128.0)
        for row in range(lines):
            pos = _sync_after(freq, int(round(pos)), rate, sync, 4)
            p = pos + (sync + porch) * ms
            y = scan(p, chan); p += chan * ms
            p += 6.0 * ms                  # separator + porch
            c = scan(p, chan / 2); p += chan / 2 * ms
            ry, by = (c, prev_c) if row % 2 == 0 else (prev_c, c)
            prev_c = c
            r = y + 1.402 * (ry - 128)
            g = y - 0.344 * (by - 128) - 0.714 * (ry - 128)
            b = y + 1.772 * (by - 128)
            out[row] = np.clip(np.stack([r, g, b], axis=1), 0, 255)
            pos = p
    else:   # Martin M1 (G, B, R with sync first) / Scottie S1 (sync in the middle)
        for row in range(lines):
            if name.startswith("Martin"):
                pos = _sync_after(freq, int(round(pos)), rate, sync, 8)
                p = pos + (sync + porch) * ms
                g = scan(p, chan); p += (chan + porch) * ms
                b = scan(p, chan); p += (chan + porch) * ms
                r = scan(p, chan); p += (chan + porch) * ms
            else:
                p = pos + porch * ms
                g = scan(p, chan); p += (chan + porch) * ms
                b = scan(p, chan); p += chan * ms
                p = _sync_after(freq, int(round(p)), rate, sync, 3) + (sync + porch) * ms
                r = scan(p, chan); p += chan * ms
            out[row] = np.clip(np.stack([r, g, b], axis=1), 0, 255)
            pos = p
    return out, int(pos)


def sstv_encode_test(path: Path, code: int = 0x2C, rate: int = 11025) -> None:
    """A synthetic SSTV transmission of a test pattern (used by the self-test and to try the decoder)."""
    import numpy as np
    name, lines, width, sync, porch, chan = SSTV_MODES[code]
    freqs: list[tuple[float, float]] = [(1900, 300), (1200, 10), (1900, 300), (1200, 30)]
    bits = [(code >> n) & 1 for n in range(7)]
    bits.append(sum(bits) % 2)
    freqs += [(1100 if b else 1300, 30) for b in bits] + [(1200, 30)]
    pattern = np.zeros((lines, width, 3))
    for x in range(width):
        pattern[:, x] = [(x * 255 // width), 255 - (x * 255 // width), 128]
    for row in range(lines):
        if name.startswith("Martin"):
            freqs += [(1200, sync), (1500, porch)]
            for c in (1, 2, 0):
                freqs += [(1500 + v / 255 * 800, chan / width) for v in pattern[row, :, c]] + [(1500, porch)]
    # exact timing: each tone ends at its true time (rounding every pixel to whole samples drifts whole lines)
    edges = np.round(np.cumsum([0.0] + [d for _, d in freqs]) * rate / 1000).astype(int)
    inst = np.zeros(edges[-1])
    for (f, _), a, b in zip(freqs, edges[:-1], edges[1:]):
        inst[a:b] = f
    wav = np.sin(2 * np.pi * np.cumsum(inst) / rate).astype(np.float32)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(rate), "-ac", "1", "-i", "-", str(path)],
                   input=wav.tobytes(), check=True)


# --------------------------------------------------------------------------- NOAA APT
def apt_decode(path: Path) -> str:
    """APT: 2400 Hz AM subcarrier, 2 lines per second, 2080 pixels per line (two 909-px pictures + telemetry)."""
    import numpy as np
    from scipy.signal import hilbert, resample_poly
    rate = 20800
    x = load_audio(path, rate)
    amp = np.abs(hilbert(x))
    # sync A: 7 cycles of 1040 Hz at the start of each line; correlate to find line starts
    sync = np.tile(np.r_[np.zeros(2), np.ones(2)], 7)[:40] * 2 - 1
    lines = []
    i = 0
    per = rate // 2
    while i + per < len(amp):
        win = amp[i:i + per]
        corr = np.correlate(win[:per // 2] - win[:per // 2].mean(), sync, mode="valid")
        s = int(np.argmax(corr)) if i == 0 else 0
        line = amp[i + s:i + s + per]
        if len(line) < per:
            break
        lines.append(resample_poly(line, 2080, per)[:2080])
        i += s + per
    if len(lines) < 10:
        raise ValueError("no APT picture found (is it a NOAA APT recording?)")
    img = np.array(lines)
    lo, hi = np.percentile(img, [1, 99])
    img = (np.clip((img - lo) / ((hi - lo) or 1), 0, 1) * 255).astype(np.uint8)
    return _save_png("noaa", path.stem, img, f"APT picture from {path.name} ({len(lines)} lines)")


# --------------------------------------------------------------------------- Morse
MORSE = {"A": ".-", "B": "-...", "C": "-.-.", "D": "-..", "E": ".", "F": "..-.", "G": "--.", "H": "....", "I": "..",
         "J": ".---", "K": "-.-", "L": ".-..", "M": "--", "N": "-.", "O": "---", "P": ".--.", "Q": "--.-", "R": ".-.",
         "S": "...", "T": "-", "U": "..-", "V": "...-", "W": ".--", "X": "-..-", "Y": "-.--", "Z": "--..",
         "0": "-----", "1": ".----", "2": "..---", "3": "...--", "4": "....-", "5": ".....", "6": "-....",
         "7": "--...", "8": "---..", "9": "----.", ".": ".-.-.-", ",": "--..--", "?": "..--..", "/": "-..-.",
         "=": "-...-", "+": ".-.-.", "@": ".--.-."}
BACK = {v: k for k, v in MORSE.items()}
WORDS = ("THE QUICK BROWN FOX JUMPS OVER THE LAZY DOG CQ CQ DE HOMELAB K RADIO VOYAGER SIGNAL STATION ORBIT "
         "SATELLITE WEATHER ANTENNA ROGER OVER OUT HELLO WORLD").split()


def morse_make(text: str, wpm: int = 18, tone: int = 650, farnsworth: int = 0) -> dict[str, Any]:
    import numpy as np
    import random
    text = (text or " ".join(random.sample(WORDS, 6))).upper()[:300]
    rate = 22050
    dot = 1.2 / max(5, min(int(wpm), 40))
    gap = 1.2 / max(5, min(int(farnsworth or wpm), 40))
    parts = []

    def tone_s(d: float) -> Any:
        t = np.arange(int(d * rate)) / rate
        env = np.minimum(1, np.minimum(t, d - t) / 0.004)
        return 0.6 * np.sin(2 * np.pi * tone * t) * env

    def sil(d: float) -> Any:
        return np.zeros(int(d * rate))
    for w, word in enumerate(text.split()):
        if w:
            parts.append(sil(7 * gap - 3 * gap))
        for c, ch in enumerate(word):
            code = MORSE.get(ch)
            if not code:
                continue
            if c:
                parts.append(sil(3 * gap - dot))
            for s in code:
                parts.append(tone_s(dot if s == "." else 3 * dot))
                parts.append(sil(dot))
    wav = np.concatenate(parts or [sil(0.5)]).astype(np.float32)
    d = home("morse") / "practice"
    d.mkdir(parents=True, exist_ok=True)
    name = time.strftime("%Y%m%d-%H%M%S") + f"_{wpm}wpm.mp3"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(rate), "-ac", "1", "-i", "-", str(d / name)],
                   input=wav.tobytes(), check=True)
    (d / name).with_suffix(".txt").write_text(text)
    return {"file": name, "text": text, "path": (d / name).relative_to(Path.home() / "Downloads").as_posix(), "root": FILE_ROOT}


def morse_decode(path: Path) -> dict[str, Any]:
    """Envelope -> on/off runs -> dot length from the shortest common 'on' run -> letters and word gaps."""
    import numpy as np
    rate = 8000
    x = load_audio(path, rate)
    k = int(rate * 0.004)
    env = np.convolve(np.abs(x), np.ones(k) / k, mode="same")
    thr = (np.percentile(env, 95) + np.percentile(env, 20)) / 2
    on = env > thr
    edges = np.flatnonzero(np.diff(on.astype(int))) + 1
    runs = np.diff(np.r_[0, edges, len(on)])
    states = [bool(on[0])]
    for _ in runs[1:]:
        states.append(not states[-1])
    ons = [r for r, s in zip(runs, states) if s and r > rate * 0.01]
    if not ons:
        return {"text": "", "wpm": 0}
    dot = float(np.percentile(ons, 25))
    out, cur = [], ""
    for r, s in zip(runs, states):
        if s:
            if r > rate * 0.01:
                cur += "." if r < 2 * dot else "-"
        else:
            if r > 5 * dot:
                if cur:
                    out.append(BACK.get(cur, "?"))
                out.append(" ")
                cur = ""
            elif r > 2 * dot:
                if cur:
                    out.append(BACK.get(cur, "?"))
                cur = ""
    if cur:
        out.append(BACK.get(cur, "?"))
    return {"text": re.sub(r"\s+", " ", "".join(out)).strip(), "wpm": round(1.2 / (dot / rate), 1)}


# --------------------------------------------------------------------------- NASA APOD
def apod_fetch(days: int = 1) -> int:
    """NASA's Image of the Day feed (APOD's free API now returns a placeholder), newest `days` items, kept offline."""
    import html
    import xml.etree.ElementTree as ET
    from PIL import Image
    root = ET.fromstring(_get("https://www.nasa.gov/feeds/iotd-feed/", 60))
    d = images_dir("apod")
    n = 0
    for item in root.iter("item"):
        if n >= max(1, days) * 2:
            break
        enc = item.find("enclosure")
        url = enc.get("url") if enc is not None else ""
        if not url:
            continue
        title = html.unescape(item.findtext("title") or "NASA image")
        when = time.strftime("%Y-%m-%d", time.strptime((item.findtext("pubDate") or "")[5:16], "%d %b %Y")) \
            if item.findtext("pubDate") else time.strftime("%Y-%m-%d")
        name = f"{when}_{re.sub(r'[^A-Za-z0-9]+', '_', title)[:50]}"
        dest = d / (name + ".jpg")
        if dest.exists():
            continue
        Image.MAX_IMAGE_PIXELS = None
        im = Image.open(io.BytesIO(_get(url, 180)))
        im.thumbnail((2000, 2000))
        im.convert("RGB").save(dest, "JPEG", quality=88)
        text = re.sub(r"<[^>]+>", "", html.unescape(item.findtext("description") or "")).strip()
        dest.with_suffix(".txt").write_text(f"{title} ({when})\n\n{text}\n\n{item.findtext('link') or ''}")
        n += 1
    return n


# --------------------------------------------------------------------------- tonight's sky + ISS
def _observer(lat: float, lon: float, when: float | None = None) -> Any:
    import ephem
    o = ephem.Observer()
    o.lat, o.lon = str(lat), str(lon)
    o.date = ephem.Date(time.strftime("%Y/%m/%d %H:%M:%S", time.gmtime(when or time.time())))
    return o


BRIGHT = ["Sirius", "Canopus", "Arcturus", "Vega", "Capella", "Rigel", "Procyon", "Betelgeuse", "Altair", "Aldebaran",
          "Antares", "Spica", "Pollux", "Fomalhaut", "Deneb", "Regulus", "Castor", "Bellatrix", "Polaris", "Mizar"]


def sky(lat: float, lon: float) -> dict[str, Any]:
    import ephem
    now = time.time()
    o = _observer(lat, lon, now)
    sun = ephem.Sun(o)
    o2 = _observer(lat, lon, now)
    o2.horizon = "-12"
    try:
        dark = ephem.localtime(o2.next_setting(ephem.Sun(), use_center=True))
        dawn = ephem.localtime(o2.next_rising(ephem.Sun(), use_center=True))
    except (ephem.AlwaysUpError, ephem.NeverUpError):
        dark = dawn = None
    # look at the sky one hour after it gets dark (or now, if it is already dark)
    t = now if sun.alt < math.radians(-12) else (time.mktime(dark.timetuple()) + 3600 if dark else now)
    o = _observer(lat, lon, t)
    moon = ephem.Moon(o)
    objs = []
    for name, body in (("Moon", ephem.Moon), ("Mercury", ephem.Mercury), ("Venus", ephem.Venus), ("Mars", ephem.Mars),
                       ("Jupiter", ephem.Jupiter), ("Saturn", ephem.Saturn), ("Uranus", ephem.Uranus), ("Neptune", ephem.Neptune)):
        b = body(o)
        objs.append({"name": name, "kind": "planet" if name != "Moon" else "moon", "alt": round(math.degrees(b.alt), 1),
                     "az": round(math.degrees(b.az), 1), "mag": round(float(b.mag), 1)})
    for star in BRIGHT:
        try:
            b = ephem.star(star)
            b.compute(o)
            objs.append({"name": star, "kind": "star", "alt": round(math.degrees(b.alt), 1), "az": round(math.degrees(b.az), 1),
                         "mag": round(float(b.mag), 1)})
        except KeyError:
            continue
    up = sorted([x for x in objs if x["alt"] > 5], key=lambda x: x["mag"])

    def compass(az: float) -> str:
        return ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][int((az + 22.5) % 360 // 45)]
    for x in up:
        x["where"] = f"{compass(x['az'])}, {int(x['alt'])}° up"
    return {"at": time.strftime("%a %d %b %H:%M", time.localtime(t)), "dark": dark.strftime("%H:%M") if dark else "",
            "dawn": dawn.strftime("%H:%M") if dawn else "", "moon_phase": round(float(moon.phase)),
            "moon_name": _moon_name(float(moon.phase), o), "up": up}


def _moon_name(phase: float, o: Any) -> str:
    import ephem
    waxing = ephem.next_full_moon(o.date) < ephem.next_new_moon(o.date)
    if phase < 3:
        return "New moon"
    if phase > 97:
        return "Full moon"
    word = "crescent" if phase < 45 else "quarter" if phase < 55 else "gibbous"
    return ("Waxing " if waxing else "Waning ") + word


def sky_chart(lat: float, lon: float) -> bytes:
    """A round chart: horizon at the edge, overhead in the middle, N at the top, E to the left (as seen looking up)."""
    from PIL import Image, ImageDraw
    s = sky(lat, lon)
    W = 900
    im = Image.new("RGB", (W, W), (12, 16, 28))
    d = ImageDraw.Draw(im)
    c, R = W / 2, W / 2 - 40
    for alt in (0, 30, 60):
        r = R * (90 - alt) / 90
        d.ellipse([c - r, c - r, c + r, c + r], outline=(50, 60, 90), width=2 if alt == 0 else 1)
    for lbl, az in (("N", 0), ("E", 90), ("S", 180), ("W", 270)):
        x = c - (R + 22) * math.sin(math.radians(az))
        y = c - (R + 22) * math.cos(math.radians(az))
        d.text((x - 5, y - 7), lbl, fill=(150, 160, 190))
    for o in s["up"]:
        r = R * (90 - o["alt"]) / 90
        x = c - r * math.sin(math.radians(o["az"]))
        y = c - r * math.cos(math.radians(o["az"]))
        size = max(2, 9 - o["mag"] * 1.5) if o["kind"] == "star" else 9
        col = {"moon": (240, 236, 210), "planet": (255, 190, 110)}.get(o["kind"], (210, 220, 255))
        d.ellipse([x - size, y - size, x + size, y + size], fill=col)
        d.text((x + size + 4, y - 7), o["name"], fill=col)
    d.text((20, 18), f"Sky {s['at']} - moon {s['moon_phase']}% ({s['moon_name']})", fill=(200, 205, 225))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


_tle: dict[str, Any] = {"t": 0, "lines": None}


def _iss_tle() -> tuple[str, str, str]:
    if not _tle["lines"] or time.time() - _tle["t"] > 6 * 3600:
        try:
            txt = _get("https://celestrak.org/NORAD/elements/gp.php?CATNR=25544&FORMAT=TLE", 30).decode().strip().splitlines()
            _tle["lines"] = (txt[0].strip(), txt[1].strip(), txt[2].strip())
            _tle["t"] = time.time()
        except (OSError, IndexError):
            if not _tle["lines"]:      # an orbit from yesterday is still good to a few seconds
                raise
    return _tle["lines"]


def iss(lat: float, lon: float) -> dict[str, Any]:
    import ephem
    sat = ephem.readtle(*_iss_tle())
    o = _observer(lat, lon)
    sat.compute(o)
    here = {"lat": round(math.degrees(sat.sublat), 2), "lon": round(math.degrees(sat.sublong), 2),
            "height_km": round(sat.elevation / 1000), "above_you": math.degrees(sat.alt) > 0,
            "alt": round(math.degrees(sat.alt), 1)}
    passes = []
    o = _observer(lat, lon)
    for _ in range(12):
        try:
            rise, _raz, top_t, top_alt, set_t, _saz = o.next_pass(sat)
        except ValueError:
            break
        if rise is None or set_t is None:
            break
        o.date = top_t
        sat.compute(o)
        sun = ephem.Sun(o)
        visible = (not sat.eclipsed) and sun.alt < math.radians(-6)
        passes.append({"start": ephem.localtime(rise).strftime("%a %d %b %H:%M"),
                       "minutes": round((set_t - rise) * 24 * 60, 1), "max_alt": round(math.degrees(top_alt)),
                       "visible": visible, "line": ("👁 visible" if visible else "radio only") +
                       f" · {round(math.degrees(top_alt))}° high · {round((set_t - rise) * 24 * 60)} min"})
        o.date = set_t + ephem.minute * 10
    return {"now": here, "passes": passes,
            "note": "ISS SSTV events use 145.800 MHz FM. Record with any scanner/SDR, put the WAV in Downloads, then decode."}


# --------------------------------------------------------------------------- earthquakes + space weather
def quakes(lat: float, lon: float) -> dict[str, Any]:
    feed = json.loads(_get("https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/2.5_week.geojson", 60))
    rows = []
    for f in feed.get("features", []):
        p, g = f.get("properties", {}), f.get("geometry", {}).get("coordinates", [0, 0, 0])
        dist = _km(lat, lon, g[1], g[0])
        rows.append({"title": p.get("title"), "mag": p.get("mag"), "km": round(dist), "depth": round(g[2] or 0),
                     "when": time.strftime("%a %d %b %H:%M", time.localtime((p.get("time") or 0) / 1000)),
                     "sub": f"M{p.get('mag')} · {round(dist)} km away · {time.strftime('%d %b %H:%M', time.localtime((p.get('time') or 0) / 1000))}"})
    near = sorted([r for r in rows if r["km"] < 1500], key=lambda r: r["km"])[:15]
    big = sorted(rows, key=lambda r: -(r["mag"] or 0))[:15]
    kp_rows = json.loads(_get("https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json", 30))
    def kp_of(r: Any) -> float:   # NOAA sends dicts now ({"Kp": ...}); older feeds sent [time, kp, ...] rows
        if isinstance(r, dict):
            return float(r.get("Kp", r.get("kp_index", 0)) or 0)
        try:
            return float(r[1])
        except (ValueError, TypeError, IndexError):
            return 0.0
    kps = [kp_of(r) for r in kp_rows if not (isinstance(r, list) and r and r[0] == "time_tag")]
    kp = kps[-1] if kps else 0.0
    storm = "none" if kp < 5 else f"G{min(5, int(kp) - 4)} geomagnetic storm"
    aurora = "very unlikely here" if kp < 7 else "possible low on the northern horizon" if kp < 8 else "possible - look north"
    return {"near": near, "biggest": big, "kp": kp, "kp_history": kps[-24:],
            "storm": storm, "aurora": aurora}


def _km(a: float, b: float, c: float, d: float) -> float:
    p = math.radians
    h = math.sin(p(c - a) / 2) ** 2 + math.cos(p(a)) * math.cos(p(c)) * math.sin(p(d - b) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


# --------------------------------------------------------------------------- the panels the phone draws
def _a(label: str, path: str, body: dict[str, Any] | None = None, method: str = "POST", **kw: Any) -> dict[str, Any]:
    return {"label": label, "method": method, "path": path, **({"body": body} if body is not None else {}), **kw}


def panel(pid: str) -> dict[str, Any]:
    p = BY_ID[pid]
    base = f"/v1/programs/{pid}"
    head: list[dict[str, Any]] = [{"t": "text", "text": p["sub"]}]
    if p["sources"] and not installed(pid):
        head.append({"t": "button", "label": f"Download the program (about {p['mb']} MB)", "action": _a("Download", f"{base}/install")})
    blocks: list[dict[str, Any]] = []
    rec_form = lambda title, path: {"t": "list", "src": f"{base}/recordings", "path": "items", "title": "{name}",  # noqa: E731
                                    "empty": "No recordings yet: put a WAV/MP3 in Downloads (or this program's folder).",
                                    "row_actions": [_a(title, path + "?path={path}")]}
    if pid == "voyager":
        blocks = [{"t": "list", "src": f"{base}/tracks", "path": "items", "title": "{name}", "sub": "{group}", "play": "1",
                   "empty": "Download the program first."},
                  {"t": "button", "label": "Make the book's pictures", "action": _a("Make", f"{base}/book")},
                  {"t": "gallery", "src": f"{base}/images", "path": "items", "title": "{name}", "image": "{image}", "caption": "{caption}"},
                  {"t": "text", "text": "Decode pictures from the record's image audio (the 'pictures' side, as a WAV/FLAC/MP3):"},
                  rec_form("Decode pictures", f"{base}/decode")]
    elif pid == "numbers":
        blocks = [{"t": "list", "src": f"{base}/tracks", "path": "items", "title": "{name}", "sub": "{group}", "play": "1",
                   "empty": "Download the program first."}]
    elif pid == "iss":
        blocks = [{"t": "kv", "src": f"{base}/now", "path": "now", "rows": [["Over", "{lat}, {lon}"], ["Height", "{height_km} km"],
                                                                         ["Above your horizon", "{above_you}"]]},
                  {"t": "list", "src": f"{base}/now", "path": "passes", "title": "{start}", "sub": "{line}", "empty": "No passes found"},
                  {"t": "text", "text": "ISS SSTV events: 145.800 MHz FM. Put the recording in Downloads, then:"},
                  rec_form("Decode SSTV", f"{base}/sstv"),
                  {"t": "button", "label": "Make a test transmission (to try the decoder)", "action": _a("Make", f"{base}/sstvtest")},
                  {"t": "gallery", "src": f"{base}/images", "path": "items", "title": "{name}", "image": "{image}", "caption": "{caption}"}]
    elif pid == "noaa":
        blocks = [{"t": "text", "text": "NOAA 15/18/19 stopped sending APT in 2025; this decodes recordings you have."},
                  rec_form("Decode APT", f"{base}/apt"),
                  {"t": "gallery", "src": f"{base}/images", "path": "items", "title": "{name}", "image": "{image}", "caption": "{caption}"}]
    elif pid == "morse":
        blocks = [{"t": "form", "title": "Practice audio", "fields": [
                      {"k": "text", "label": "Text (empty = random words)"}, {"k": "wpm", "label": "Speed (words per minute)", "kind": "number", "value": "18"},
                      {"k": "farnsworth", "label": "Spacing speed (Farnsworth, 0 = same)", "kind": "number", "value": "0"}],
                   "submit": _a("Make practice audio", f"{base}/make")},
                  {"t": "list", "src": f"{base}/tracks", "path": "items", "title": "{name}", "sub": "tap to listen, then check below", "play": "1",
                   "empty": "Make your first practice audio above."},
                  {"t": "list", "src": f"{base}/answers", "path": "items", "title": "{name}", "sub": "{text}", "empty": ""},
                  {"t": "text", "text": "Read Morse from a recording:"},
                  rec_form("Decode Morse", f"{base}/decode")]
    elif pid == "apod":
        blocks = [{"t": "button", "label": "Get the last 7 days now", "action": _a("Fetch", f"{base}/fetch")},
                  {"t": "gallery", "src": f"{base}/images", "path": "items", "title": "{name}", "image": "{image}", "caption": "{caption}"}]
    elif pid == "sky":
        blocks = [{"t": "kv", "src": f"{base}/tonight", "rows": [["Looking at", "{at}"], ["Dark from", "{dark}"], ["Dawn", "{dawn}"],
                                                               ["Moon", "{moon_phase}% · {moon_name}"]]},
                  {"t": "image", "src": f"{base}/chart.png"},
                  {"t": "list", "src": f"{base}/tonight", "path": "up", "title": "{name}", "sub": "{where} · magnitude {mag}", "empty": "Nothing bright is up."}]
    elif pid == "quakes":
        blocks = [{"t": "kv", "src": f"{base}/now", "rows": [["Kp index", "{kp}"], ["Storm", "{storm}"], ["Aurora", "{aurora}"]]},
                  {"t": "chart", "src": f"{base}/now", "y": "kp_history", "label": "Kp, last 3 days"},
                  {"t": "list", "src": f"{base}/now", "path": "near", "title": "{title}", "sub": "{sub}", "empty": "No quakes within 1500 km this week"},
                  {"t": "text", "text": "Biggest this week, worldwide:"},
                  {"t": "list", "src": f"{base}/now", "path": "biggest", "title": "{title}", "sub": "{sub}", "empty": ""}]
    tail = [{"t": "button", "label": "Remove this program's files", "action": _a("Remove", base, method="DELETE", confirm="Delete this program's files?")}] \
        if home(pid).exists() else []
    return {"id": f"prog-{pid}", "title": p["title"], "sub": p["sub"], "blocks": head + blocks + tail}
