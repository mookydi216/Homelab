"""audioDB recorders (2026-12-21, the owner's AudioDB picks 23-26).

A recorder link is a separate secret from a receive link (a receive link can only send files in, and stays that way).
With a recorder link the recorder's phone app can:
  GET  /r/<token>/today    the Today page for the recorder's e-ink screen (today's agenda + weather), plain text
  POST /r/<token>/status   battery, last clip, position, mesh neighbours ... -> the recorder card in the Homelab app
  POST /r/<token>/clip     a recording: transcribed into a voice memo (so the memo search finds it), then summarised
                           with action points by the local AI (feature "memo_summary")
Only the hash of each token is kept. Pure logic here; routes_recorders.py has the routes."""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import time
import unicodedata
from pathlib import Path
from typing import Any

import jsonfile

TODAY_MAX = 360         # the recorder keeps 360 bytes (CMD_TODAY, audioDB ble_xfer.c)


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def ascii_text(s: str, n: int) -> str:
    """The e-ink font has ASCII only: accents dropped, degrees as ' C', anything else left out."""
    s = str(s or "").replace("°C", " C").replace("°", "").replace("\n", " ").replace("|", "/")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s).strip()[:n]


def today_text(events: list[dict[str, Any]], weather: dict[str, Any] | None, day: str) -> str:
    """CMD_TODAY's text: 'W<line>' x2 at most, then 'E<HH:MM or empty>|<title>' for today's events, in order."""
    lines: list[str] = []
    if weather and weather.get("min_c") is not None:
        now = weather.get("now_c")
        first = f"Now {now:.0f} C, {weather.get('now_sky') or weather.get('sky') or ''}".rstrip(", ") if now is not None else ""
        if first:
            lines.append("W" + ascii_text(first, 47))
        second = f"Today {weather['min_c']:.0f}-{weather['max_c']:.0f} C, {weather.get('sky') or ''}".rstrip(", ")
        if weather.get("rain_pct"):
            second += f", rain {weather['rain_pct']} %"
        lines.append("W" + ascii_text(second, 47))
    for e in events:
        if str(e.get("day") or e.get("start", ""))[:10] != day:
            continue
        when = "" if e.get("all_day") else str(e.get("start", ""))[11:16]
        title = e.get("title") or "(no name)"
        if e.get("place"):
            title = f"{title} ({e['place']})"
        lines.append(f"E{when}|{ascii_text(title, 39)}")
    out = ""
    for ln in lines:
        if len(out) + len(ln) + 1 > TODAY_MAX:
            break
        out += ln + "\n"
    return out


def _num(v: Any, lo: float, hi: float) -> float | None:  # noqa: ANN401
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if lo <= f <= hi else None


def clean_status(b: dict[str, Any], now: float) -> dict[str, Any]:
    """What the phone reports, checked and trimmed: nothing else is stored."""
    out: dict[str, Any] = {"at": now}
    for k, lo, hi in (("battery", 0, 100), ("lat", -90, 90), ("lon", -180, 180), ("noise_dba", 0, 160), ("dose_pct", 0, 10000),
                      ("sd_free_mb", 0, 10_000_000), ("clips", 0, 10_000_000), ("last_clip", 0, 4e10)):
        v = _num(b.get(k), lo, hi)
        if v is not None:
            out[k] = v
    for k in ("charging", "lost"):
        if k in b:
            out[k] = bool(b[k])
    if b.get("fw"):
        out["fw"] = ascii_text(str(b["fw"]), 20)
    nb = []
    for n in (b.get("neighbours") or [])[:16]:
        if isinstance(n, dict) and n.get("name"):
            nb.append({"name": ascii_text(str(n["name"]), 16), "rssi": _num(n.get("rssi"), -200, 20), "ago_s": _num(n.get("ago_s"), 0, 1e8)})
    out["neighbours"] = nb
    return out


class Recorders:
    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.items: dict[str, dict[str, Any]] = jsonfile.load(self.path, {}) or {}

    def _save(self) -> None:
        jsonfile.save(self.path, self.items, private=True)

    def create(self, name: str, who: str) -> tuple[str, str]:
        token = secrets.token_urlsafe(32)
        rid = secrets.token_hex(4)
        self.items[rid] = {"id": rid, "name": ascii_text(name, 24) or "Recorder", "who": who, "token": _h(token),
                           "made": time.time(), "status": {}}
        self._save()
        return rid, token

    def remove(self, rid: str) -> bool:
        if self.items.pop(rid, None) is None:
            return False
        self._save()
        return True

    def by_token(self, token: str) -> dict[str, Any] | None:
        h = _h(str(token or ""))
        return next((r for r in self.items.values() if secrets.compare_digest(r["token"], h)), None)

    def set_status(self, rid: str, body: dict[str, Any], now: float | None = None) -> dict[str, Any]:
        st = clean_status(body, now or time.time())
        self.items[rid]["status"] = st
        self._save()
        return st

    def view(self, who: str | None = None, now: float | None = None) -> list[dict[str, Any]]:
        return [{**{k: v for k, v in r.items() if k not in ("token", "who")}, "line": card_line(r.get("status") or {}, now or time.time())}
                for r in self.items.values() if who is None or r["who"] == who]


def _ago(s: float) -> str:
    s = max(0, int(s))
    return f"{s // 60} min ago" if s < 3600 else f"{s // 3600} h ago" if s < 86400 else f"{s // 86400} days ago"


def card_line(st: dict[str, Any], now: float) -> str:
    """The recorder card's text (25): battery, last sync, last clip, position, mesh neighbours."""
    if not st.get("at"):
        return "Not heard from yet. Paste the link into the recorder app: Settings > Homelab."
    bits = []
    if st.get("lost"):
        bits.append("LOST MODE: it has not seen its phone for a while")
    if "battery" in st:
        bits.append(f"battery {st['battery']:.0f} %" + (", charging" if st.get("charging") else ""))
    bits.append("synced " + _ago(now - st["at"]))
    if st.get("last_clip"):
        bits.append("last clip " + _ago(now - st["last_clip"]))
    if "lat" in st and "lon" in st:
        bits.append(f"at {st['lat']:.4f}, {st['lon']:.4f}")
    nb = st.get("neighbours") or []
    if nb:
        bits.append(f"{len(nb)} on the mesh: " + ", ".join(n["name"] for n in nb[:4]) + ("..." if len(nb) > 4 else ""))
    if st.get("noise_dba") is not None:
        bits.append(f"{st['noise_dba']:.0f} dB(A), noise dose {st.get('dose_pct', 0):.0f} %")
    return "\n".join(bits)


# ---- summaries (23) -------------------------------------------------------------------------------------------------

SUMMARY_MIN_WORDS = 60


def summary_messages(text: str) -> list[dict[str, str]]:
    return [{"role": "system", "content": "You summarise a recording's transcript for its owner. Answer exactly in this form:\n"
             "SUMMARY: <two or three plain sentences>\nACTIONS:\n- <one thing someone said they or the owner will do, with who and when if said>\n"
             "Write 'ACTIONS: none' when nobody promised or asked for anything. Use the transcript's language. Never invent."},
            {"role": "user", "content": text[:12000]}]


def parse_summary(answer: str) -> dict[str, Any]:
    a = str(answer or "")
    m = re.search(r"SUMMARY:\s*(.+?)(?:\n\s*ACTIONS:|$)", a, re.S | re.I)
    summary = re.sub(r"\s+", " ", m.group(1)).strip() if m else re.sub(r"\s+", " ", a).strip()[:600]
    actions: list[str] = []
    m2 = re.search(r"ACTIONS:\s*(.*)$", a, re.S | re.I)
    if m2 and not re.match(r"\s*none\b", m2.group(1), re.I):
        actions = [re.sub(r"^[-*\d.)\s]+", "", ln).strip() for ln in m2.group(1).splitlines() if ln.strip()]
        actions = [x for x in actions if x and x.lower() != "none"][:12]
    return {"summary": summary[:800], "actions": actions}
