"""Screen recall (assistant plan 9.1, owner 2026-11-30: "record and take screenshots of the screen to see what I am
doing, so I can go back and see what I was doing, and give better suggestions").

The server's own screen (`pc`) and the gaming PC (`gaming`) through the existing screen bridge. A shot is kept when
the picture changed visibly (or at least every 5 minutes while it keeps changing a little), never more often than
every `interval` seconds. Shots are WebP files under ~/homelab-recall/<day>/; an SQLite index holds time, screen,
size and a one-line caption from the local vision model (moondream via Ollama), made slowly in the background only
while the machine is idle. Search looks in the captions.

Privacy: the owner's own machines only, everything stays on the server; pause for N minutes; "forget the last hour /
day"; pictures are kept `keep_days` (30), captions a year; a size cap removes the oldest pictures first.
"""

from __future__ import annotations

import base64
import io
import json
import os
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

SCHEMA = """
CREATE TABLE IF NOT EXISTS shots(id INTEGER PRIMARY KEY, ts REAL, target TEXT, path TEXT, bytes INTEGER,
                                 caption TEXT DEFAULT '', w INTEGER, h INTEGER);
CREATE INDEX IF NOT EXISTS shots_ts ON shots(ts);
"""
CHANGE = 6.0            # mean difference (0-255) of a 64x36 grey thumbnail that counts as "the screen changed"
SMALL_CHANGE = 1.0      # below this nothing happened at all
FORCE_S = 300           # a little change keeps one shot per 5 minutes


def thumb(img: Any) -> list[int]:  # noqa: ANN401 - a PIL image
    small = img.convert("L").resize((64, 36))
    return list(small.get_flattened_data() if hasattr(small, "get_flattened_data") else small.getdata())


def machine_busy() -> bool:
    try:  # A1: captioning is heavy work - it also waits while the owner is using the server / streaming
        import assistant_presence
        if assistant_presence.heavy_wait():
            return True
    except Exception:  # noqa: BLE001 - presence is optional
        pass
    load = os.getloadavg()[0] if hasattr(os, "getloadavg") else 0.0
    return load > (os.cpu_count() or 4) * 0.6


def diff(a: list[int] | None, b: list[int]) -> float:
    if not a or len(a) != len(b):
        return 255.0
    return sum(abs(x - y) for x, y in zip(a, b)) / len(b)


class Recall:
    def __init__(self, root: Path, grab: Callable[[str, int], tuple[int, bytes] | None],
                 alive: Callable[[str], bool], caption: Callable[[bytes], str] | None = None,
                 settings_path: Path | None = None, log: Callable[[str], None] = print,
                 clock: Callable[[], float] = time.time, used: Callable[[str], bool] | None = None) -> None:
        self.used = used          # 2026-12-02: is someone actually using this screen right now?
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "recall.db"
        self.grab, self.alive, self.caption, self.log, self.clock = grab, alive, caption, log, clock
        self.settings_path = settings_path or (self.root / "settings.json")
        self._lock = threading.RLock()
        self._last: dict[str, dict[str, Any]] = {}       # target -> {version, thumb, ts}
        self.busy: Callable[[], bool] = machine_busy     # captions wait while the machine works (builds, encodes)
        self.last_error = ""
        with self._db() as c:
            c.executescript(SCHEMA)
            cols = {r[1] for r in c.execute("PRAGMA table_info(shots)")}
            if "app" not in cols:   # 2026-12-01: phone shots carry the app that was open
                c.execute("ALTER TABLE shots ADD COLUMN app TEXT DEFAULT ''")

    # ------------------------------------------------------------------ settings
    DEFAULTS: dict[str, Any] = {"enabled": True, "targets": ["pc", "gaming"], "interval": 10, "keep_days": 30,
                                "keep_text_days": 365, "max_gb": 50, "paused_until": 0, "captions": True,
                                "only_when_used": True}

    def settings(self) -> dict[str, Any]:
        try:
            d = json.loads(self.settings_path.read_text())
        except (OSError, ValueError):
            d = {}
        return {**self.DEFAULTS, **{k: v for k, v in d.items() if k in self.DEFAULTS}}

    def save_settings(self, upd: dict[str, Any]) -> dict[str, Any]:
        cur = self.settings()
        for k, v in (upd or {}).items():
            if k not in self.DEFAULTS:
                continue
            if k == "targets":
                v = [str(t) for t in v if str(t) in ("pc", "gaming")]
            elif k in ("interval", "keep_days", "keep_text_days", "max_gb"):
                v = max(1, int(v))
            elif k in ("enabled", "captions", "only_when_used"):
                v = bool(v)
            elif k == "paused_until":
                v = float(v)
            cur[k] = v
        tmp = self.settings_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur))
        tmp.replace(self.settings_path)
        return cur

    def pause(self, minutes: float) -> dict[str, Any]:
        return self.save_settings({"paused_until": self.clock() + max(0.0, float(minutes)) * 60})

    def _db(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    # ------------------------------------------------------------------ capture
    def capture_once(self) -> int:
        st = self.settings()
        now = self.clock()
        if not st["enabled"] or now < float(st["paused_until"] or 0):
            return 0
        kept = 0
        for target in st["targets"]:
            last = self._last.setdefault(target, {})
            if now - float(last.get("ts") or 0) < float(st["interval"]) or now < float(last.get("off_until") or 0):
                continue
            try:
                if not self.alive(target):
                    last["off_until"] = now + 60     # a screen that is off is looked at again in a minute
                    continue
                kept += self._capture(target, now, st)
            except Exception as e:  # noqa: BLE001 - one screen failing never stops the other
                self.last_error = f"{target}: {str(e)[:200]}"
        return kept

    def _capture(self, target: str, now: float, st: dict[str, Any]) -> int:
        from PIL import Image
        last = self._last.get(target) or {}
        if now - float(last.get("ts") or 0) < float(st["interval"]):
            return 0
        only_used = bool(st.get("only_when_used", True))
        # 2026-12-02 (owner: "only look at the gaming PC and server screens when they are being used"): an idle screen
        # is not photographed at all, and a nearly unchanged one (a clock ticking) no longer gets a 5-minute heartbeat.
        if only_used and self.used is not None and not self.used(target):
            return 0
        got = self.grab(target, int(last.get("version", -1)))
        if got is None:            # unchanged since the last picture
            return 0
        version, jpeg = got
        img = Image.open(io.BytesIO(jpeg))
        t = thumb(img)
        d = diff(last.get("thumb"), t)
        if only_used and last.get("thumb") is not None and d < CHANGE:
            self._last[target] = {**last, "version": version, "ts": now}
            return 0
        if d < SMALL_CHANGE or (d < CHANGE and now - float(last.get("saved") or 0) < FORCE_S):
            self._last[target] = {**last, "version": version, "ts": now}
            return 0
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        folder = self.root / day
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{target}-{int(now * 1000)}.webp"
        img.convert("RGB").save(path, "WEBP", quality=60, method=4)
        with self._lock, self._db() as c:
            c.execute("INSERT INTO shots(ts, target, path, bytes, w, h) VALUES(?,?,?,?,?,?)",
                      (now, target, str(path), path.stat().st_size, img.width, img.height))
        self._last[target] = {"version": version, "thumb": t, "ts": now, "saved": now}
        return 1

    # ------------------------------------------------------------------ the phone (2026-12-01)
    MAX_UPLOAD = 4 * 1024 * 1024

    def add_external(self, target: str, ts: float, data: bytes, app: str = "") -> int:
        """A screenshot the phone took itself (its accessibility service). Re-encoded here, so only a real picture is
        ever stored. Returns the new id (0 = skipped: paused, or the same moment twice)."""
        from PIL import Image
        if not 0 < len(data) <= self.MAX_UPLOAD:
            raise ValueError("picture missing or too big")
        st = self.settings()
        if not st["enabled"]:
            return 0
        img = Image.open(io.BytesIO(data))
        img.load()
        ts = float(ts) if 0 < float(ts) <= self.clock() + 300 else self.clock()
        day = time.strftime("%Y-%m-%d", time.localtime(ts))
        folder = self.root / day
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{target}-{int(ts * 1000)}.webp"
        if path.exists():
            return 0
        img.convert("RGB").save(path, "WEBP", quality=60, method=4)
        with self._lock, self._db() as c:
            cur = c.execute("INSERT INTO shots(ts, target, path, bytes, w, h, app) VALUES(?,?,?,?,?,?,?)",
                            (ts, target, str(path), path.stat().st_size, img.width, img.height, str(app)[:120]))
            return int(cur.lastrowid)

    # ------------------------------------------------------------------ captions (slow, idle only)
    def caption_some(self, limit: int = 1) -> int:
        if self.caption is None or not self.settings()["captions"]:
            return 0
        if self.busy():
            return 0
        with self._db() as c:
            rows = c.execute("SELECT id, path FROM shots WHERE caption='' ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
        n = 0
        for r in rows:
            try:
                text = (self.caption(Path(r["path"]).read_bytes()) or "").strip().replace("\n", " ")[:300] or "-"
            except FileNotFoundError:
                text = "-"
            except Exception as e:  # noqa: BLE001 - model down: try later
                self.last_error = f"caption: {str(e)[:150]}"
                break
            with self._lock, self._db() as c:
                c.execute("UPDATE shots SET caption=? WHERE id=?", (text, r["id"]))
            n += 1
        return n

    # ------------------------------------------------------------------ reading
    def timeline(self, day: str = "", target: str = "", limit: int = 500) -> list[dict[str, Any]]:
        day = day or time.strftime("%Y-%m-%d", time.localtime(self.clock()))
        t0 = time.mktime(time.strptime(day, "%Y-%m-%d"))
        q = "SELECT id, ts, target, bytes, caption, w, h, path, app FROM shots WHERE ts>=? AND ts<?"
        args: list[Any] = [t0, t0 + 86400]
        if target:
            q += " AND target=?"
            args.append(target)
        with self._db() as c:
            rows = c.execute(q + " ORDER BY ts LIMIT ?", (*args, limit)).fetchall()
        return [{**dict(r), "has_image": Path(r["path"]).is_file(), "path": None} for r in rows]

    def search(self, q: str, limit: int = 50) -> list[dict[str, Any]]:
        words = [w for w in str(q or "").lower().split() if w]
        if not words:
            return []
        where = " AND ".join("lower(caption || ' ' || coalesce(app, '')) LIKE ?" for _ in words)
        with self._db() as c:
            rows = c.execute(f"SELECT id, ts, target, caption, path, app FROM shots WHERE {where} ORDER BY ts DESC LIMIT ?",  # noqa: S608
                             (*[f"%{w}%" for w in words], limit)).fetchall()
        return [{**dict(r), "has_image": Path(r["path"]).is_file(), "path": None} for r in rows]

    def image(self, sid: int) -> Path | None:
        with self._db() as c:
            r = c.execute("SELECT path FROM shots WHERE id=?", (int(sid),)).fetchone()
        p = Path(r["path"]) if r else None
        return p if p and p.is_file() else None

    def status(self) -> dict[str, Any]:
        with self._db() as c:
            n, size = c.execute("SELECT count(*), coalesce(sum(bytes),0) FROM shots").fetchone()
            uncaptioned = c.execute("SELECT count(*) FROM shots WHERE caption=''").fetchone()[0]
            last = c.execute("SELECT max(ts) FROM shots").fetchone()[0]
        st = self.settings()
        return {"settings": st, "shots": n, "bytes": size, "uncaptioned": uncaptioned, "last_shot": last,
                "paused": self.clock() < float(st["paused_until"] or 0), "last_error": self.last_error}

    # ------------------------------------------------------------------ forgetting
    def forget(self, hours: float) -> int:
        """Delete everything from the last `hours` (pictures and captions)."""
        since = self.clock() - float(hours) * 3600
        with self._lock, self._db() as c:
            rows = c.execute("SELECT id, path FROM shots WHERE ts>=?", (since,)).fetchall()
            for r in rows:
                Path(r["path"]).unlink(missing_ok=True)
            c.execute("DELETE FROM shots WHERE ts>=?", (since,))
        for t in self._last.values():
            t.pop("thumb", None)
        return len(rows)

    def prune(self) -> dict[str, int]:
        st = self.settings()
        now = self.clock()
        pics = rows = 0
        with self._lock, self._db() as c:
            for r in c.execute("SELECT id, path FROM shots WHERE ts<? AND path!=''", (now - st["keep_days"] * 86400,)).fetchall():
                Path(r["path"]).unlink(missing_ok=True)
                c.execute("UPDATE shots SET path='' WHERE id=?", (r["id"],))
                pics += 1
            rows = c.execute("DELETE FROM shots WHERE ts<?", (now - st["keep_text_days"] * 86400,)).rowcount
            cap = int(st["max_gb"]) * 1024**3
            total = c.execute("SELECT coalesce(sum(bytes),0) FROM shots WHERE path!=''").fetchone()[0]
            if total > cap:
                for r in c.execute("SELECT id, path, bytes FROM shots WHERE path!='' ORDER BY ts").fetchall():
                    if total <= cap:
                        break
                    Path(r["path"]).unlink(missing_ok=True)
                    c.execute("UPDATE shots SET path='' WHERE id=?", (r["id"],))
                    total -= int(r["bytes"] or 0)
                    pics += 1
        for d in self.root.iterdir():
            if d.is_dir() and not any(d.iterdir()):
                shutil.rmtree(d, ignore_errors=True)
        return {"pictures": pics, "rows": rows}

    # ------------------------------------------------------------------ loop
    def run_forever(self) -> None:
        last_caption = last_prune = 0.0
        while True:
            try:
                self.capture_once()
                now = self.clock()
                if now - last_caption > 120:
                    last_caption = now
                    self.caption_some(1)
                if now - last_prune > 3600:
                    last_prune = now
                    self.prune()
            except Exception as e:  # noqa: BLE001
                self.last_error = str(e)[:200]
            time.sleep(2)


def ollama_caption(url: str = "http://127.0.0.1:11434", model: str = "moondream") -> Callable[[bytes], str]:
    def run(image: bytes) -> str:
        import urllib.request
        from PIL import Image
        img = Image.open(io.BytesIO(image)).convert("RGB")
        img.thumbnail((768, 768))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=80)
        body = json.dumps({"model": model, "stream": False, "prompt": "Describe this screen in one short "
                           "sentence: which app or website is open and what the person is doing.",
                           "images": [base64.b64encode(buf.getvalue()).decode()], "keep_alive": "2m"}).encode()
        req = urllib.request.Request(url.rstrip("/") + "/api/generate", data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=180) as r:
            return str(json.load(r).get("response") or "")
    return run
