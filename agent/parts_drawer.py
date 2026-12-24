"""Parts drawer (2026-12-20, owner's pick 24): which components are there, in which box, and what a board still needs (parts list from
kicad_view.py). A part fits when the LCSC number is the same, or the value and the size (0402, SOT-23, ...) are."""

from __future__ import annotations

import csv
import io
import re
import threading
import uuid
from typing import Any

import jsonfile
from server_config import CONFIG_PATH

STATE = CONFIG_PATH.parent / "parts.json"
_lock = threading.Lock()
_MUL = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3, "": 1.0, "r": 1.0, "k": 1e3, "M": 1e6, "G": 1e9}


def rows() -> list[dict[str, Any]]:
    """Parts written by the first version of the drawer (location, package, value) are read too."""
    d = jsonfile.load(STATE, [])
    return [{"id": str(r["id"]), "name": str(r.get("name") or ""), "qty": int(r.get("qty") or 0), "place": str(r.get("place") or r.get("location") or ""), "foot": str(r.get("foot") or r.get("package") or ""), "lcsc": str(r.get("lcsc") or ""),
             "note": str(r.get("note") or " ".join(x for x in (r.get("value"), r.get("tags")) if x))} for r in d if isinstance(r, dict) and r.get("id")] if isinstance(d, list) else []


def norm(value: str) -> str:
    """4k7 = 4.7k = 4700, 100nF = 0.1uF; anything that is not a plain value is compared by its letters and digits."""
    v = value.strip().replace("µ", "u").replace("μ", "u").replace("Ω", "").replace(",", ".")
    v = re.sub(r"\s*(ohms?|[FH])\b", "", v, flags=re.I)
    v = re.sub(r"^([\d.]+)\s+([pnumkKMGrR])(?=\s|/|$)", r"\1\2", v)
    v = re.split(r"[\s/]", v)[0] if re.match(r"^[\d.]+\s*[pnumkMGrR]?\d*([\s/]|$)", v) else v
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([pnumkKMGrR]?)(\d*)", v)
    if m:
        num, unit, tail = m.groups()
        if tail and "." not in num:
            num = f"{num}.{tail}"
        unit = {"K": "k", "R": "r"}.get(unit, unit)
        return f"{float(num) * _MUL[unit]:.6g}"
    return re.sub(r"[\W_]+", "", value.lower())


def size(foot: str) -> str:
    f = foot.split(":")[-1]
    m = re.search(r"(?<!\d)(01005|0201|0402|0603|0805|1206|1210|1812|2010|2512)(?!\d)", f)
    if m:
        return m.group(1)
    m = re.search(r"(SOT-?\d+(?:-\d+)?|SOIC-?\d+|TSSOP-?\d+|SSOP-?\d+|MSOP-?\d+|QFN-?\d+|DFN-?\d+|LQFP-?\d+|TQFP-?\d+|SOD-?\d+F?L?|SM[ABC]|DIP-?\d+|TO-?\d+)", f, re.I)
    return re.sub(r"-", "", m.group(1)).lower() if m else ""


def add(name: str, qty: Any, place: str = "", foot: str = "", lcsc: str = "", note: str = "") -> dict[str, Any]:  # noqa: ANN401
    with _lock:
        d = rows()
        out = _put(d, name, qty, place, foot, lcsc, note)
        jsonfile.save(STATE, d)
    return out


def _put(d: list[dict[str, Any]], name: str, qty: Any, place: str, foot: str, lcsc: str, note: str) -> dict[str, Any]:  # noqa: ANN401
    """Add one part to the list `d`, or to the same part already in it."""
    name = str(name or "").strip()[:120]
    if not name:
        raise ValueError("Give the part a name or value.")
    n = _int(qty)
    lcsc = str(lcsc or "").strip().upper()[:20]
    value, case = norm(name), size(str(foot or ""))
    old = next((r for r in d if (lcsc and r["lcsc"] == lcsc) or (not (lcsc and r["lcsc"]) and norm(r["name"]) == value and size(r["foot"]) == case)), None)
    if old:
        old["qty"] += n
        old["place"] = str(place or old["place"])[:80]
        old["lcsc"] = old["lcsc"] or lcsc
        return {"message": f"{old['name']}: now {old['qty']}.", "id": old["id"]}
    r = {"id": uuid.uuid4().hex[:10], "name": name, "qty": n, "place": str(place or "").strip()[:80], "foot": str(foot or "").strip()[:80], "lcsc": lcsc, "note": str(note or "").strip()[:200]}
    d.append(r)
    return {"message": f"{name} added.", "id": r["id"]}


def _int(x: Any) -> int:  # noqa: ANN401
    try:
        n = int(float(str(x or 0).replace(",", ".")))
    except ValueError:
        raise ValueError("The number is not right.") from None
    if not 0 <= n <= 10**7:
        raise ValueError("The number is not right.")
    return n


def change(pid: str, what: str, value: str) -> dict[str, Any]:
    with _lock:
        d = rows()
        r = next((r for r in d if r["id"] == pid), None)
        if r is None:
            raise KeyError(pid)
        if what == "qty":                        # "12" sets it, "+5" and "-3" change it
            v = value.strip()
            r["qty"] = max(0, r["qty"] + (1 if v[0] == "+" else -1) * _int(v[1:])) if v[:1] in ("+", "-") else _int(v)
        elif what == "place":
            r["place"] = value.strip()[:80]
        elif what == "remove":
            d.remove(r)
        else:
            raise ValueError("unknown change")
        jsonfile.save(STATE, d)
    return {"message": "Removed." if what == "remove" else f"{r['name']}: {r['qty']} in {r['place'] or 'no box'}."}


def line(r: dict[str, Any]) -> str:
    return " · ".join(x for x in (f"{r['qty']} pieces", r["place"], r["foot"], r["lcsc"], r["note"]) if x)


def listing(q: str = "") -> list[dict[str, Any]]:
    w = q.lower().split()
    out = [r for r in rows() if all(x in f"{r['name']} {r['place']} {r['foot']} {r['lcsc']} {r['note']}".lower() for x in w) or (len(w) == 1 and norm(q) == norm(r["name"]))]
    return [{**r, "line": line(r)} for r in sorted(out, key=lambda r: (r["place"].lower(), r["name"].lower()))]


def read_list(text: str) -> dict[str, Any]:
    """An order list (LCSC, Mouser, ...) or any table with a header row."""
    text = text.lstrip("\ufeff")
    try:
        table = list(csv.DictReader(io.StringIO(text), dialect=csv.Sniffer().sniff(text[:4000], ",;\t")))
    except csv.Error:
        raise ValueError("That is not a table. The list needs a row with names such as Value and Quantity.") from None
    parts = []
    for r in table:
        low = {str(k or "").strip().lower(): str(v or "").strip() for k, v in r.items()}
        pick = lambda *names: next((low[k] for n in names for k in low if n in k and low[k]), "")  # noqa: E731
        name, qty = pick("mfr. part", "manufacture part", "mfr part", "value", "comment", "name", "part number", "description"), pick("order qty", "quantity", "qty", "amount")
        if name and re.match(r"^\d", qty):
            parts.append((name, re.sub(r"[^\d.].*$", "", qty.replace(",", "")), pick("place", "box", "location"), pick("package", "footprint"), pick("lcsc"), pick("description")[:100]))
    if not parts:
        raise ValueError("No parts found. The list needs a row with names such as Value and Quantity.")
    with _lock:                          # all or nothing: a bad number half way leaves the drawer as it was
        d = rows()
        for p in parts:
            _put(d, *p)
        jsonfile.save(STATE, d)
    return {"message": f"{len(parts)} parts read."}


def missing(bom: list[dict[str, Any]], boards: int = 1, have: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    have = rows() if have is None else have
    left = {r["id"]: r["qty"] for r in have}
    out = []
    for b in bom:
        need = b["qty"] * boards
        fits = [r for r in have if (b["lcsc"] and r["lcsc"] == b["lcsc"]) or (norm(r["name"]) == norm(b["value"]) and (size(r["foot"]) == size(b["foot"]) or not r["foot"]))]
        got, boxes = 0, []
        for r in fits:
            take = min(need - got, left[r["id"]])
            if take > 0:
                left[r["id"]] -= take
                got += take
                boxes.append(r["place"] or "no box")
        out.append({"value": b["value"], "foot": b["foot"], "refs": b["refs"], "need": need, "have": got, "ok": got >= need,
                    "title": ("✓ " if got >= need else f"{need - got} missing: ") + b["value"],
                    "line": " · ".join(x for x in (f"{need} needed, {got} here" + (f" ({', '.join(dict.fromkeys(boxes))})" if boxes else ""), size(b["foot"]).upper() or b["foot"], b["lcsc"], b["refs"][:60]) if x)})
    return sorted(out, key=lambda r: (r["ok"], r["value"].lower()))


def use(bom: list[dict[str, Any]], boards: int = 1) -> dict[str, Any]:
    """The board is built: take its parts out of the drawer."""
    took = 0
    with _lock:
        d = rows()
        for b in bom:
            need = b["qty"] * boards
            for r in d:
                if need and ((b["lcsc"] and r["lcsc"] == b["lcsc"]) or (norm(r["name"]) == norm(b["value"]) and (size(r["foot"]) == size(b["foot"]) or not r["foot"]))):
                    n = min(need, r["qty"])
                    r["qty"] -= n
                    need -= n
                    took += n
        jsonfile.save(STATE, d)
    return {"message": f"{took} parts taken out of the drawer."}
