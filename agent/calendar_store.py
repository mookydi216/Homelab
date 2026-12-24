"""The owner's calendar (2026-12-20, owner's pick 16): one calendar for phone, watch and computer, plus the week timetable of the watch app
"Week calendar".

Every device sends what it changed and gets what others changed (`sync`). The newer change of an event wins; a removed event is kept as
"removed" so it does not come back from a device that was off. Dates the server finds in notes and messages (calendar.json) are shown
too, and can be turned into an event."""

from __future__ import annotations

import datetime as dt
import re
import threading
import time
import uuid
from typing import Any

import jsonfile
from server_config import CONFIG_PATH

STATE = CONFIG_PATH.parent / "calendar-events.json"
FOUND = CONFIG_PATH.parent / "calendar.json"
REPEATS = ("", "day", "week", "month", "year")
SYNC_MAX = 2000         # changes taken in one call
_lock = threading.RLock()


def _load() -> dict[str, Any]:
    return {"events": {}, "week": None, "week_at": 0, "week_rem": {}, "rev": 0, **(jsonfile.load(STATE, {}) or {})}


def _when(s: Any) -> dt.datetime:  # noqa: ANN401
    m = re.fullmatch(r"(\d{4}-\d\d-\d\d)(?:[T ](\d\d:\d\d))?", str(s or "").strip())
    if not m:
        raise ValueError("Write the date as 2027-03-12 and the time as 14:30.")
    return dt.datetime.fromisoformat(f"{m.group(1)}T{m.group(2) or '00:00'}")


def clean(e: dict[str, Any], now: int | None = None) -> dict[str, Any]:
    """start/end are local times, 2027-03-12T14:30. All day: start and end are dates, the end day included."""
    out: dict[str, Any] = {"id": str(e.get("id") or uuid.uuid4().hex[:16])[:64], "at": min(int(e.get("at") or 0) or 1 << 60, now or int(time.time() * 1000))}
    if e.get("gone"):
        return {**out, "gone": True}
    title = re.sub(r"\s+", " ", str(e.get("title") or "")).strip()[:200]
    if not title:
        raise ValueError("Give the event a name.")
    a = _when(e.get("start"))
    b = _when(e.get("end") or e.get("start"))
    all_day = bool(e.get("all_day"))
    if b < a:
        raise ValueError("The end is before the start.")
    rep = str(e.get("repeat") or "")
    if rep not in REPEATS:
        raise ValueError("unknown repeat")
    until = str(e.get("until") or "")
    if until:
        until = _when(until).date().isoformat()
    f = "%Y-%m-%d" if all_day else "%Y-%m-%dT%H:%M"
    rem = e.get("remind")
    return {**out, "title": title, "start": a.strftime(f), "end": b.strftime(f), "all_day": all_day, "place": str(e.get("place") or "").strip()[:200], "note": str(e.get("note") or "").strip()[:4000],
            "repeat": rep, "until": until, "remind": None if rem in (None, "", -1) else max(0, min(int(rem), 40320)), "color": str(e.get("color") or "")[:9],
            "skip": sorted({str(x)[:10] for x in e.get("skip") or []})[:500]}


def sync(changes: list[dict[str, Any]], since: int = 0) -> dict[str, Any]:
    bad = []
    with _lock:
        d = _load()
        dirty = False
        for c in changes[:SYNC_MAX]:
            try:
                e = clean(c)
            except (ValueError, TypeError) as err:
                bad.append({"id": c.get("id"), "error": str(err)})
                continue
            old = d["events"].get(e["id"])
            if old and old["at"] >= e["at"]:
                continue
            d["rev"] += 1
            d["events"][e["id"]] = {**e, "rev": d["rev"]}
            dirty = True
        if dirty:
            jsonfile.save(STATE, d)
        return {"rev": d["rev"], "events": [e for e in d["events"].values() if e["rev"] > since], "refused": bad}


def put(e: dict[str, Any]) -> dict[str, Any]:
    c = clean({**e, "at": 0})
    sync([c])
    return c


def remove(eid: str) -> dict[str, Any]:
    if eid not in _load()["events"]:
        raise KeyError(eid)
    sync([{"id": eid, "gone": True}])
    return {"message": "Removed."}


def _step(a: dt.datetime, rep: str, n: int) -> dt.datetime | None:
    if rep == "day":
        return a + dt.timedelta(days=n)
    if rep == "week":
        return a + dt.timedelta(weeks=n)
    y, m = divmod(a.month - 1 + n * (12 if rep == "year" else 1), 12)
    try:
        return a.replace(year=a.year + y, month=m + 1)
    except ValueError:                           # the 31st in a short month, 29 February: that time is left out
        return None


def between(a: dt.date, b: dt.date, events: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Every time an event happens from day a to day b (both included), in order."""
    out = []
    for e in events if events is not None else [x for x in _load()["events"].values() if not x.get("gone")]:
        s, t = _when(e["start"]), _when(e["end"])
        last = _when(e["until"]).date() if e["until"] else b
        n = 0
        if e["repeat"] and s.date() < a:         # jump close to the window
            days = (a - s.date()).days - (t - s).days - 1
            n = max(0, days // {"day": 1, "week": 7, "month": 31, "year": 366}[e["repeat"]])
        while True:
            x = _step(s, e["repeat"], n) if e["repeat"] else s
            if x is not None:
                if x.date() > min(b, last):
                    break
                if (x + (t - s)).date() >= a and x.date().isoformat() not in e["skip"]:
                    out.append({**e, "day": x.date().isoformat(), "start": e["start"] if not n else x.strftime("%Y-%m-%d" if e["all_day"] else "%Y-%m-%dT%H:%M"),
                                "end": (x + (t - s)).strftime("%Y-%m-%d" if e["all_day"] else "%Y-%m-%dT%H:%M")})
            if not e["repeat"]:
                break
            n += 1
    return sorted(out, key=lambda e: (e["start"][:10], not e["all_day"], e["start"], e["title"]))


def found(today: dt.date | None = None) -> list[dict[str, Any]]:
    t = (today or dt.date.today()).isoformat()
    return [{"id": f["id"], "date": f["date"], "title": re.sub(r"\s+", " ", str(f.get("text") or f.get("why") or ""))[:90], "source": f.get("source", "")} for f in jsonfile.load(FOUND, []) or [] if str(f.get("date")) >= t]


def take(fid: str) -> dict[str, Any]:
    f = next((x for x in found() if x["id"] == fid), None)
    if not f:
        raise KeyError(fid)
    put({"title": f["title"], "start": f["date"], "all_day": True, "remind": 1440})
    return drop_found(fid)


def drop_found(fid: str) -> dict[str, Any]:
    with _lock:
        rows = jsonfile.load(FOUND, []) or []
        jsonfile.save(FOUND, [r for r in rows if r.get("id") != fid])
    return {"message": "Done."}


# ------------------------------------------------------------------ the watch's week timetable
def week_sync(doc: Any, reminders: Any, at: int) -> dict[str, Any]:  # noqa: ANN401
    """The whole timetable goes as one: the newer side wins. The one it replaces is kept once."""
    with _lock:
        d = _load()
        if doc and int(at) > int(d["week_at"]):
            if not isinstance(doc, dict) or not isinstance(doc.get("calendars"), list) or len(str(doc)) > 2_000_000:
                raise ValueError("that is not a timetable")
            if d["week"]:
                d["week_before"] = {"doc": d["week"], "rem": d["week_rem"], "at": d["week_at"]}
            d.update(week=doc, week_rem=reminders if isinstance(reminders, dict) else {}, week_at=min(int(at), int(time.time() * 1000) + 60000))
            jsonfile.save(STATE, d)
        return {"doc": d["week"], "reminders": d["week_rem"], "at": d["week_at"]}


def lessons(day: int) -> list[dict[str, Any]]:
    """The timetable of a weekday (0 = Monday), the same lesson in two slots joined."""
    w = _load()["week"] or {}
    cal = next((c for c in w.get("calendars", []) if c.get("id") == w.get("activeId")), (w.get("calendars") or [None])[0])
    out: list[dict[str, Any]] = []
    if not cal or day >= len(cal.get("days") or []):
        return out
    for slot, cell in zip(cal.get("slots") or [], cal["days"][day]):
        if not cell:
            continue
        if out and out[-1]["name"] == cell.get("n") and out[-1]["end"] == slot.get("s"):
            out[-1]["end"] = slot.get("e")
        else:
            out.append({"name": cell.get("n", ""), "start": slot.get("s"), "end": slot.get("e"), "place": cell.get("loc") or "", "color": cell.get("c") or ""})
    return out


# ------------------------------------------------------------------ .ics files
def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def ics() -> str:
    out = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Homelab//Calendar//EN"]
    for e in _load()["events"].values():
        if e.get("gone"):
            continue
        s, t = _when(e["start"]), _when(e["end"])
        out += ["BEGIN:VEVENT", f"UID:{e['id']}@homelab", "DTSTAMP:" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(e["at"] / 1000))]
        out += [f"DTSTART;VALUE=DATE:{s:%Y%m%d}", f"DTEND;VALUE=DATE:{t + dt.timedelta(days=1):%Y%m%d}"] if e["all_day"] else [f"DTSTART:{s:%Y%m%dT%H%M%S}", f"DTEND:{t:%Y%m%dT%H%M%S}"]
        out.append("SUMMARY:" + _esc(e["title"]))
        if e["place"]:
            out.append("LOCATION:" + _esc(e["place"]))
        if e["note"]:
            out.append("DESCRIPTION:" + _esc(e["note"]))
        if e["repeat"]:
            out.append("RRULE:FREQ=" + {"day": "DAILY", "week": "WEEKLY", "month": "MONTHLY", "year": "YEARLY"}[e["repeat"]] + (";UNTIL=" + e["until"].replace("-", "") + ("" if e["all_day"] else "T235959") if e["until"] else ""))
        out += [f"EXDATE;VALUE=DATE:{x.replace('-', '')}" if e["all_day"] else f"EXDATE:{x.replace('-', '')}T{s:%H%M%S}" for x in e["skip"]]
        if e["remind"] is not None:
            out += ["BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:" + _esc(e["title"]), f"TRIGGER:-PT{e['remind']}M", "END:VALARM"]
        out.append("END:VEVENT")
    lines = []
    for x in [*out, "END:VCALENDAR"]:
        b = x.encode()
        while len(b) > 74:
            n = 74
            while b[n] & 0xC0 == 0x80:
                n -= 1
            lines.append(b[:n].decode())
            b = b" " + b[n:]
        lines.append(b.decode())
    return "\r\n".join(lines) + "\r\n"


def read_ics(text: str) -> dict[str, Any]:
    """Events of an .ics file (Google, Outlook, a school). Read again, the same event is replaced, not doubled. Repeats this calendar
    cannot express (every second Tuesday) come in as one event, and the answer says how many."""
    got, plain = [], 0
    text = re.sub(r"\r?\n[ \t]", "", text)
    un = lambda s: re.sub(r"\\([\\;,nN])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), s)  # noqa: E731
    for block in re.findall(r"BEGIN:VEVENT\r?\n(.*?)END:VEVENT", text, re.S):
        alarm = re.search(r"TRIGGER[^:\r\n]*:-P(?:(\d+)W)?(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?", block)
        block = re.sub(r"BEGIN:VALARM.*?END:VALARM", "", block, flags=re.S)
        f: dict[str, tuple[str, str]] = {}
        for ln in block.splitlines():
            k, _, v = ln.partition(":")
            n, _, par = k.partition(";")
            f.setdefault(n.upper(), (par, v))
        if "DTSTART" not in f or f.get("STATUS", ("", ""))[1] == "CANCELLED" or "RECURRENCE-ID" in f:
            continue

        def moment(name: str) -> tuple[dt.datetime, bool]:
            v = f[name][1].strip()                                             # noqa: B023
            if re.fullmatch(r"\d{8}", v):
                return dt.datetime.strptime(v, "%Y%m%d"), True
            t = dt.datetime.strptime(v.rstrip("Z")[:15], "%Y%m%dT%H%M%S")
            return (t.replace(tzinfo=dt.timezone.utc).astimezone().replace(tzinfo=None) if v.endswith("Z") else t), False
        try:
            a, day = moment("DTSTART")
            b = moment("DTEND")[0] if "DTEND" in f else a
        except ValueError:
            continue
        if day and b > a:
            b -= dt.timedelta(days=1)
        rule = dict(x.split("=", 1) for x in f["RRULE"][1].split(";") if "=" in x) if "RRULE" in f else {}
        rep = {"DAILY": "day", "WEEKLY": "week", "MONTHLY": "month", "YEARLY": "year"}.get(rule.get("FREQ", ""), "")
        if rule and (rule.get("INTERVAL", "1") != "1" or "COUNT" in rule or "," in rule.get("BYDAY", "") or "BYSETPOS" in rule or (rule.get("FREQ") == "MONTHLY" and "BYDAY" in rule)):
            rep, plain = "", plain + 1
        fm = "%Y-%m-%d" if day else "%Y-%m-%dT%H:%M"
        uid = f.get("UID", ("", ""))[1].removesuffix("@homelab") or uuid.uuid4().hex
        got.append({"id": uid[:64], "title": un(f.get("SUMMARY", ("", ""))[1]) or "No title", "start": a.strftime(fm), "end": max(a, b).strftime(fm), "all_day": day, "place": un(f.get("LOCATION", ("", ""))[1]),
                    "note": un(f.get("DESCRIPTION", ("", ""))[1]), "repeat": rep, "until": f"{rule['UNTIL'][:4]}-{rule['UNTIL'][4:6]}-{rule['UNTIL'][6:8]}" if rep and "UNTIL" in rule else "",
                    "remind": sum(int(x or 0) * n for x, n in zip(alarm.groups(), (10080, 1440, 60, 1))) if alarm else None,
                    "skip": [f"{x[:4]}-{x[4:6]}-{x[6:8]}" for x in re.findall(r"^EXDATE[^:]*:(\d{8})", block, re.M)]})
    if not got:
        raise ValueError("There are no events in this file.")
    refused = sum(len(sync(got[i:i + SYNC_MAX])["refused"]) for i in range(0, len(got), SYNC_MAX))
    return {"message": f"{len(got) - refused} events read." + (f" {plain} repeat in a way this calendar does not know; they are in as single events." if plain else "")}


def page(today: dt.date | None = None) -> dict[str, Any]:
    t = today or dt.date.today()
    rows = [{"id": e["id"], "title": e["title"], "line": " · ".join(x for x in (_day(e["start"][:10], t), "" if e["all_day"] else f"{e['start'][11:]} to {e['end'][11:]}", e["place"], {"": "", "day": "every day", "week": "every week", "month": "every month", "year": "every year"}[e["repeat"]]) if x)}
            for e in between(t, t + dt.timedelta(days=60))][:80]
    return {"rows": rows, "found": [{**f, "line": f"{_day(f['date'], t)} · found in a {f['source'] or 'text'}"} for f in found(t)],
            "lessons": [{"title": x["name"], "line": " · ".join(y for y in (f"{x['start']} to {x['end']}", x["place"]) if y)} for x in lessons(t.weekday())]}


def _day(s: str, t: dt.date) -> str:
    d = dt.date.fromisoformat(s)
    return {0: "Today", 1: "Tomorrow"}.get((d - t).days) or d.strftime("%a %d %b" if d.year == t.year else "%a %d %b %Y")
