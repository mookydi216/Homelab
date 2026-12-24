"""2026-12-06 (owner): photos or a video -> a 3D Gaussian splat, trained on the gaming PC, viewed in the app.

"Send the server a video or a set of photos; it processes them, sends them to the gaming PC, which turns them into a
Gaussian splat; the splat comes back to the server and can be seen and moved around through the app."

Flow of one job (folder ~/Splats/<id>/):
  1. upload   - the phone sends the files in pieces into input/ (photos and/or videos).
  2. frames   - videos become sharp still frames (ffmpeg, 2 per second, 1600 px, blurry ones skipped by size), photos
                are copied; at most MAX_FRAMES, spread evenly. Zipped into frames.zip.
  3. pc       - the gaming PC helper (tools/gaming-pc/helper.ps1 1.4, POST /splat) downloads frames.zip from a one-time
                media link, runs COLMAP (camera poses) and Brush (splat training on the RTX) from a FIXED template, and
                uploads splat.ply to a one-time upload link. The server never sends a command line.
  4. done     - ~/Splats/<id>/splat.ply + a small viewer page; GET /v1/splat/{id}/view gives the link the app opens.
Nothing is deleted except this job's own temp files (frames/ after zipping).
"""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Callable

import jsonfile

VIDEO = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".3gp"}
PHOTO = {".jpg", ".jpeg", ".png", ".heic", ".webp"}
MAX_FRAMES = 220
STATES = ("uploading", "queued", "frames", "pc", "done", "failed", "cancelled")


class SplatJobs:
    def __init__(self, root: Path, run: Callable[..., Any] = subprocess.run) -> None:
        self.root = Path(root)
        self.run = run
        self._lock = threading.RLock()
        self.worker: Callable[[str], None] | None = None   # set by routes_splat (talks to the gaming PC)

    # ------------------------------------------------------------------ jobs
    def _dir(self, jid: str) -> Path:
        if not jid.isalnum() or len(jid) > 32:
            raise KeyError(jid)
        return self.root / jid

    def _meta_path(self, jid: str) -> Path:
        return self._dir(jid) / "job.json"

    def get(self, jid: str) -> dict[str, Any]:
        p = self._meta_path(jid)
        if not p.is_file():
            raise KeyError(jid)
        return json.loads(p.read_text())

    def save(self, job: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            p = self._meta_path(job["id"])
            p.parent.mkdir(parents=True, exist_ok=True)
            job["updated"] = int(time.time())
            jsonfile.save(p, job, indent=1, private=False)
        return job

    def update(self, jid: str, **kw: Any) -> dict[str, Any]:
        with self._lock:
            j = self.get(jid)
            j.update(kw)
            return self.save(j)

    def cancel(self, jid: str) -> dict[str, Any]:
        with self._lock:
            j = self.get(jid)
            return j if j["state"] in ("done", "failed") else self.update(jid, state="cancelled", step="")

    def _next(self, jid: str, state: str, step: str) -> bool:
        """On to the next step, unless the owner cancelled meanwhile."""
        with self._lock:
            if self.get(jid)["state"] == "cancelled":
                return False
            self.update(jid, state=state, step=step)
            return True

    def create(self, name: str, quality: str = "normal") -> dict[str, Any]:
        jid = uuid.uuid4().hex[:12]
        (self.root / jid / "input").mkdir(parents=True, exist_ok=True)
        q = quality if quality in ("fast", "normal", "high") else "normal"
        return self.save({"id": jid, "name": (name or "Splat").strip()[:80], "state": "uploading", "quality": q,
                          "created": int(time.time()), "files": [], "frames": 0, "error": "", "step": ""})

    def list(self) -> list[dict[str, Any]]:
        out = []
        if self.root.is_dir():
            for p in self.root.glob("*/job.json"):
                try:
                    out.append(json.loads(p.read_text()))
                except (OSError, ValueError):
                    continue
        return sorted(out, key=lambda j: -int(j.get("created") or 0))

    def add_piece(self, jid: str, name: str, part: int, data: bytes, last: bool) -> dict[str, Any]:
        """Pieces of one file, in order. A finished file joins the job's list."""
        j = self.get(jid)
        if j["state"] != "uploading":
            raise ValueError("this job is already being made")
        safe = Path(str(name or "file")).name[:120] or "file"
        if Path(safe).suffix.lower() not in VIDEO | PHOTO:
            raise ValueError("only photos (jpg, png, heic, webp) and videos (mp4, mov, mkv, webm)")
        dest = self._dir(jid) / "input" / safe
        part_file = dest.with_name(dest.name + ".part")
        with open(part_file, "wb" if part == 0 else "ab") as f:
            f.write(data)
        if last:
            part_file.replace(dest)
            with self._lock:
                j = self.get(jid)
                if safe not in j["files"]:
                    j["files"].append(safe)
                self.save(j)
        return {"ok": True, "next": part + 1}

    def remove(self, jid: str) -> None:
        d = self._dir(jid)
        trash = self.root / ".trash"
        trash.mkdir(parents=True, exist_ok=True)
        shutil.move(str(d), str(trash / f"{jid}-{int(time.time())}"))

    # ------------------------------------------------------------------ frames
    def make_frames(self, jid: str) -> Path:
        """Stills from every video + every photo -> frames.zip (at most MAX_FRAMES, evenly spread)."""
        d = self._dir(jid)
        inp, frames = d / "input", d / "frames"
        if frames.exists():
            shutil.rmtree(frames)
        frames.mkdir()
        for f in sorted(inp.iterdir()):
            ext = f.suffix.lower()
            if ext in VIDEO:
                out = frames / (f.stem.replace("%", "_") + "_%05d.jpg")
                cp = self.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(f),
                               "-vf", "fps=2,scale='min(1600,iw)':-2", "-q:v", "2", str(out)],
                              capture_output=True, text=True, timeout=3600, check=False)
                if cp.returncode != 0:
                    raise RuntimeError(f"could not read the video {f.name}: {(cp.stderr or '')[-200:]}")
            elif ext in PHOTO:
                if ext == ".heic":
                    cp = self.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(f), "-q:v", "2",
                                   str(frames / f"{f.stem}.jpg")], capture_output=True, text=True, timeout=300, check=False)
                    if cp.returncode != 0:
                        raise RuntimeError(f"could not read the photo {f.name}")
                else:
                    shutil.copy2(f, frames / f"{f.stem}{ext}")
        stills = sorted(p for p in frames.iterdir() if p.suffix.lower() in PHOTO | {".jpg"})
        # drop the blurriest video frames: a sharp JPEG at the same size is bigger (cheap, no extra libraries)
        if len(stills) > MAX_FRAMES:
            step = len(stills) / MAX_FRAMES
            keep = set()
            for k in range(MAX_FRAMES):
                window = stills[int(k * step):max(int(k * step) + 1, int((k + 1) * step))]
                keep.add(max(window, key=lambda p: p.stat().st_size))
            for p in stills:
                if p not in keep:
                    p.unlink()
            stills = sorted(keep)
        n = len(stills)
        if n < 12:
            raise RuntimeError(f"only {n} pictures - a splat needs at least 12 (walk around the thing slowly, or add photos)")
        z = d / "frames.zip"
        with zipfile.ZipFile(z, "w", zipfile.ZIP_STORED) as zf:
            for p in stills:
                zf.write(p, f"images/{p.name}")
        shutil.rmtree(frames)
        self.update(jid, frames=n)
        return z

    def start(self, jid: str) -> dict[str, Any]:
        j = self.get(jid)
        if not j["files"]:
            raise ValueError("send at least one video or a few photos first")
        if j["state"] not in ("uploading", "failed", "cancelled"):
            raise ValueError("already being made")
        j = self.update(jid, state="queued", error="", step="waiting for its turn")
        threading.Thread(target=self._go, args=(jid,), name=f"splat-{jid}", daemon=True).start()
        return j

    _turn = threading.Lock()   # one splat at a time (the GPU and the USB disk)

    def _go(self, jid: str) -> None:
        with self._turn:
            try:
                if not self._next(jid, "frames", "taking still frames from the videos"):
                    return
                self.make_frames(jid)
                if not self._next(jid, "pc", "sending to the gaming PC"):
                    return
                if self.worker is None:
                    raise RuntimeError("no gaming PC is set up")
                self.worker(jid)
                ply = self._dir(jid) / "splat.ply"
                if not ply.is_file() or ply.stat().st_size < 1000:
                    raise RuntimeError("the gaming PC finished but no splat arrived")
                self.update(jid, state="done", step="", size=ply.stat().st_size, finished=int(time.time()))
            except Exception as e:  # noqa: BLE001 - a job failing never stops the agent
                if self.get(jid)["state"] != "cancelled":
                    self.update(jid, state="failed", error=str(e)[:300], step="")


VIEWER = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,user-scalable=no">
<title>{name}</title><style>html,body{{margin:0;height:100%;background:#07060a;color:#eee;font-family:system-ui;overflow:hidden}}
#bar{{position:fixed;left:8px;right:8px;bottom:10px;display:flex;gap:8px;justify-content:center;flex-wrap:wrap;z-index:5}}
#bar button{{background:rgba(30,20,30,.75);color:#fff;border:1px solid rgba(255,255,255,.2);border-radius:20px;padding:8px 14px;font-size:14px;backdrop-filter:blur(6px)}}
#msg{{position:fixed;top:10px;left:0;right:0;text-align:center;font-size:13px;opacity:.8;z-index:5}}</style>
<script type="importmap">{{"imports":{{"three":"https://unpkg.com/three@0.160.0/build/three.module.js",
"@mkkellogg/gaussian-splats-3d":"https://unpkg.com/@mkkellogg/gaussian-splats-3d@0.4.6/build/gaussian-splats-3d.module.js"}}}}</script>
</head><body><div id="msg">Loading the splat…</div><div id="bar"><button id="spin">Spin</button><button id="flip">Flip</button><button id="reset">Reset view</button></div>
<script type="module">
import * as GS from '@mkkellogg/gaussian-splats-3d';
const msg=document.getElementById('msg');
let up=[0,-1,0];
const make=()=>new GS.Viewer({{cameraUp:up,initialCameraPosition:[0,-1,-4],initialCameraLookAt:[0,0,0],
  sharedMemoryForWorkers:false,dynamicScene:false,selfDrivenMode:true,useBuiltInControls:true}});
let viewer=make();
async function load(){{try{{await viewer.addSplatScene('{src}',{{format:GS.SceneFormat.Ply,progressiveLoad:true,showLoadingUI:false}});
  viewer.start();msg.textContent='Drag to turn · two fingers to move and zoom';setTimeout(()=>msg.textContent='',4000)}}
  catch(e){{msg.textContent='Could not open the splat: '+e}}}}
load();
let spin=false;document.getElementById('spin').onclick=()=>{{spin=!spin;if(viewer.controls){{viewer.controls.autoRotate=spin;viewer.controls.autoRotateSpeed=1.2}}}};
document.getElementById('reset').onclick=()=>{{if(viewer.controls)viewer.controls.reset()}};
document.getElementById('flip').onclick=async()=>{{up=[0,-up[1],0];try{{viewer.dispose()}}catch(e){{}};document.querySelectorAll('canvas').forEach(c=>c.remove());viewer=make();load()}};
</script></body></html>"""
