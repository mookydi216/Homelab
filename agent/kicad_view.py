"""KiCad previews (2026-12-20, owner's pick 23): every board on this computer with pictures of both sides, the schematic pages and the parts
list. KiCad's own program draws them; on this laptop that is the Windows one, so files are copied to a work folder first. The projects
themselves are only read."""

from __future__ import annotations

import csv
import hashlib
import io
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import jsonfile
from server_config import CONFIG_PATH

OUT = CONFIG_PATH.parent / "kicad-previews"
NEWEST = 6                                  # boards shown per folder; a folder with 100 routing attempts shows the newest few
_one = threading.Lock()
_list: dict[str, Any] = {"at": 0.0, "rows": {}}


def roots() -> list[Path]:
    return [p for p in (Path.home() / "projects",) if p.is_dir()]


def tool() -> Path | None:
    p = shutil.which("kicad-cli")
    if p:
        return Path(p)
    win = sorted(Path("/mnt/c/Program Files/KiCad").glob("*/bin/kicad-cli.exe")) if Path("/mnt/c/Program Files/KiCad").is_dir() else []
    return win[-1] if win else None


def projects(fresh: bool = False) -> dict[str, dict[str, Any]]:
    if not fresh and time.time() - _list["at"] < 120:
        return _list["rows"]
    per: dict[str, list[tuple[float, Path]]] = {}
    for r in roots():
        for d, subs, files in os.walk(r):
            subs[:] = [s for s in subs if not s.startswith(".") and s not in ("node_modules", "build", "__pycache__") and not s.endswith("-backups")]
            for n in files:
                if n.endswith((".kicad_pcb", ".kicad_sch")) and not n.startswith("_"):
                    p = Path(d) / n
                    stem = p.with_suffix("")
                    if n.endswith(".kicad_sch") and not stem.with_suffix(".kicad_pro").is_file() and not stem.with_suffix(".kicad_pcb").is_file():
                        continue                         # a sub-sheet: it is drawn with its main sheet
                    try:
                        per.setdefault(d, []).append((p.stat().st_mtime, stem))
                    except OSError:                      # a dead link, or saved again just now
                        continue
    rows = {}
    for d, items in per.items():
        when: dict[Path, float] = {}
        for t, s in items:
            when[s] = max(t, when.get(s, 0))
        for s, t in sorted(when.items(), key=lambda x: -x[1])[:NEWEST]:
            k = hashlib.sha256(str(s).encode()).hexdigest()[:12]
            rel = next((s.relative_to(r) for r in roots() if r in s.parents), s)
            rows[k] = {"id": k, "name": s.name, "stem": str(s), "t": t, "line": f"{rel.parent} · {time.strftime('%d %b %Y', time.localtime(t))}"}
    _list.update(at=time.time(), rows=dict(sorted(rows.items(), key=lambda x: -x[1]["t"])))
    return _list["rows"]


def _run(args: list[str], cwd: Path) -> None:
    t = tool()
    if not t:
        raise ValueError("KiCad is not installed on this computer")
    p = subprocess.run([str(t), *args], cwd=cwd, capture_output=True, timeout=180, check=False)
    if p.returncode:
        raise ValueError("KiCad could not draw this: " + (p.stderr or p.stdout).decode("utf-8", "replace").strip()[-200:])


def _work() -> Path:
    if tool() and tool().suffix == ".exe":          # type: ignore[union-attr]
        for b in (Path("/mnt/d"), Path("/mnt/c/Users/Public")):
            if b.is_dir() and os.access(b, os.W_OK):
                return b / "HomelabKicad"
    return OUT / "work"


def _stamp(stem: Path) -> str:
    h = hashlib.sha256()
    for p in sorted([*stem.parent.glob("*.kicad_sch"), Path(f"{stem}.kicad_pcb")]):
        if p.is_file():
            h.update(f"{p.name}{p.stat().st_mtime}{p.stat().st_size}".encode())
    return h.hexdigest()[:16]


def make(pid: str) -> dict[str, Any]:
    """Draws what is missing or out of date: {"pics": [{file, title}], "parts": [...]}. About 20 seconds the first time."""
    row = projects().get(pid) or projects(True).get(pid)
    if not row:
        raise KeyError(pid)
    stem = Path(row["stem"])
    out, mark = OUT / pid, _stamp(stem)
    info = out / "info.json"
    with _one:
        if (d := jsonfile.load(info, {})) and d.get("mark") == mark:
            return d
        work = _work() / pid
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True)
        out.mkdir(parents=True, exist_ok=True)
        pics, parts, errors = [], [], []
        try:
            for p in [*stem.parent.glob("*.kicad_sch"), Path(f"{stem}.kicad_pcb"), Path(f"{stem}.kicad_pro"), *stem.parent.glob("*-lib-table")]:
                if p.is_file():
                    shutil.copyfile(p, work / p.name)
            if (work / f"{stem.name}.kicad_pcb").is_file():
                for side, title in (("top", "Front"), ("bottom", "Back")):
                    try:
                        _run(["pcb", "render", "--side", side, "-w", "1600", "--height", "1200", "-o", f"{side}.png", f"{stem.name}.kicad_pcb"], work)
                        shutil.copyfile(work / f"{side}.png", out / f"{side}.png")
                        pics.append({"file": f"{side}.png", "title": title})
                    except (ValueError, OSError, subprocess.SubprocessError) as e:
                        errors.append(str(e))
            if (work / f"{stem.name}.kicad_sch").is_file():
                try:
                    _run(["sch", "export", "pdf", "-o", "sch.pdf", f"{stem.name}.kicad_sch"], work)
                    import pypdfium2 as pdfium
                    from reader_pages import PDF_LOCK
                    with PDF_LOCK:
                        doc = pdfium.PdfDocument((work / "sch.pdf").read_bytes())
                        sheets = min(len(doc), 30)
                    for i in range(sheets):
                        with PDF_LOCK:   # one sheet at a time: a book page that is waiting gets its turn in between
                            w, h = doc[i].get_size()
                            sheet = doc[i].render(scale=3200 / max(w, h)).to_pil().convert("RGB")
                        sheet.save(out / f"sch{i}.png", optimize=True)
                        pics.append({"file": f"sch{i}.png", "title": f"Schematic {i + 1}" if sheets > 1 else "Schematic"})
                    with PDF_LOCK:
                        doc.close()
                    _run(["sch", "export", "bom", "--fields", "Reference,Value,Footprint,${QUANTITY},${DNP},LCSC", "--group-by", "Value,Footprint,LCSC", "--labels", "Refs,Value,Footprint,Qty,DNP,LCSC", "-o", "bom.csv", f"{stem.name}.kicad_sch"], work)
                    parts = read_bom((work / "bom.csv").read_text("utf-8-sig"))
                except (ValueError, OSError, subprocess.SubprocessError) as e:
                    errors.append(str(e))
        finally:
            shutil.rmtree(work, ignore_errors=True)
        if not pics:
            raise ValueError(errors[0] if errors else "there is nothing to draw in this project")
        d = {"mark": mark, "name": row["name"], "line": row["line"], "pics": pics, "parts": parts, "errors": errors}
        jsonfile.save(info, d, indent=None)
        return d


def read_bom(text: str) -> list[dict[str, Any]]:
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        if (r.get("DNP") or "").strip() or not (r.get("Refs") or "").strip() or r["Refs"].startswith("#"):
            continue
        foot = (r.get("Footprint") or "").split(":")[-1]
        out.append({"refs": r["Refs"], "value": r.get("Value") or "", "foot": foot, "qty": int(float(r.get("Qty") or len(re.split(r"[ ,]+", r["Refs"])))), "lcsc": (r.get("LCSC") or "").strip()})
    return out


def picture(pid: str, name: str, width: int = 0) -> bytes:
    if not re.fullmatch(r"[0-9a-f]{12}", pid) or not re.fullmatch(r"(top|bottom|sch\d{1,2})\.png", name):
        raise KeyError(name)
    p = OUT / pid / name
    if not p.is_file():
        if pid not in projects():
            raise KeyError(pid)
        make(pid)
    if not p.is_file():
        raise KeyError(name)
    if not width:
        return p.read_bytes()
    from PIL import Image
    im = Image.open(p).convert("RGB")
    im.thumbnail((width, width))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=85)
    return b.getvalue()
