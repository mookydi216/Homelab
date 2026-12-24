"""English dictionary (2026-12-20, owner's pick 2): WordNet 3.1 turned into one small database. The phone fetches that file once, so
a tap on a word works without a connection. `lookup` here is the same search, for the web page and older phones."""

from __future__ import annotations

import io
import re
import sqlite3
import tarfile
import threading
import urllib.request
from pathlib import Path
from typing import Any

from server_config import CONFIG_PATH

DB = CONFIG_PATH.parent / "dictionary-en.db"
SOURCE = "https://wordnetcode.princeton.edu/wn3.1.dict.tar.gz"
KINDS = {"n": "noun", "v": "verb", "a": "adjective", "s": "adjective", "r": "adverb"}
ENDINGS = (("ies", "y"), ("ves", "f"), ("es", ""), ("es", "e"), ("s", ""), ("ied", "y"), ("ed", ""), ("ed", "e"), ("ing", ""), ("ing", "e"),
           ("er", ""), ("er", "e"), ("ier", "y"), ("est", ""), ("est", "e"), ("iest", "y"), ("'s", ""), ("ly", ""))
_lock = threading.Lock()


def build(files: dict[str, str], out: Path) -> int:
    """files: name -> text of WordNet's data.*, index.sense (how common each sense is) and *.exc (irregular forms)."""
    common: dict[tuple[str, str], int] = {}
    for ln in files.get("index.sense", "").splitlines():
        p = ln.split()
        if len(p) == 4:
            common[(p[0].split("%")[0], p[1])] = int(p[3]) * 100 - int(p[2])
    tmp = out.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    db.executescript("PRAGMA journal_mode=OFF; CREATE TABLE mean(id INTEGER PRIMARY KEY, kind TEXT, text TEXT, same TEXT);"
                     "CREATE TABLE word(w TEXT, id INTEGER, rank INTEGER); CREATE TABLE form(f TEXT, w TEXT);")
    n = 0
    for part in ("noun", "verb", "adj", "adv"):
        for ln in files.get("data." + part, "").splitlines():
            if not ln[:1].isdigit():
                continue
            head, _, gloss = ln.partition(" | ")
            p = head.split()
            count = int(p[3], 16)
            words = [re.sub(r"\(\w+\)$", "", p[4 + 2 * i]) for i in range(count)]
            n += 1
            db.execute("INSERT INTO mean VALUES(?,?,?,?)", (n, KINDS[p[2]], gloss.strip(), ", ".join(w.replace("_", " ") for w in words)))
            db.executemany("INSERT INTO word VALUES(?,?,?)", [(w.lower().replace("_", " "), n, common.get((w.lower(), p[0]), -50)) for w in words])
        for ln in files.get(part + ".exc", "").splitlines():
            p = ln.replace("_", " ").split()
            if len(p) == 2:
                db.execute("INSERT INTO form VALUES(?,?)", (p[0], p[1]))
    db.executescript("CREATE INDEX w ON word(w); CREATE INDEX f ON form(f);")
    db.commit()
    db.execute("VACUUM")
    db.close()
    tmp.replace(out)
    return n


def ensure() -> Path:
    with _lock:
        if not DB.is_file():
            rq = urllib.request.Request(SOURCE, headers={"User-Agent": "homelab-agent"})
            with urllib.request.urlopen(rq, timeout=180) as r:  # noqa: S310 - fixed https address
                raw = r.read(64 << 20)
            files = {}
            with tarfile.open(fileobj=io.BytesIO(raw)) as t:
                for m in t:
                    name = m.name.rsplit("/", 1)[-1]
                    if m.isfile() and (name.startswith("data.") or name.endswith(".exc") or name == "index.sense"):
                        files[name] = t.extractfile(m).read().decode("utf-8", "replace")      # type: ignore[union-attr]
            if build(files, DB) < 1000:
                DB.unlink(missing_ok=True)
                raise ValueError("the dictionary download was not complete - try again")
    return DB


def candidates(word: str, irregular: list[str]) -> list[str]:
    w = re.sub(r"^[^\w]+|[^\w]+$", "", word.lower().replace("’", "'"))
    out = [w, *irregular]
    for end, put in ENDINGS:
        if w.endswith(end) and len(w) - len(end) >= 2:
            stem = w[:-len(end)] + put
            out.append(stem)
            if end in ("ed", "ing", "er", "est") and not put and len(stem) > 3 and stem[-1] == stem[-2]:
                out.append(stem[:-1])
    return list(dict.fromkeys(x for x in out if x))


def lookup(word: str, limit: int = 8) -> dict[str, Any]:
    db = sqlite3.connect(f"file:{ensure()}?mode=ro", uri=True)
    try:
        w = re.sub(r"^[^\w]+|[^\w]+$", "", word.lower().replace("’", "'"))
        irregular = [r[0] for r in db.execute("SELECT w FROM form WHERE f=?", (w,))]
        out, base = [], w
        for c in candidates(word, irregular):          # "stopped": its own meaning and those of "stop"
            rows = db.execute("SELECT m.kind, m.text, m.same FROM word w JOIN mean m ON m.id=w.id WHERE w.w=? ORDER BY w.rank DESC LIMIT ?", (c, limit)).fetchall()
            if rows and not out:
                base = c
            out += [{"of": "" if c == w else c, "kind": k, "text": t.split('; "')[0], "example": (re.search(r'"([^"]+)"', t) or [None, ""])[1],
                     "same": ", ".join(x for x in s.split(", ") if x.lower() != c)} for k, t, s in rows]
            if rows and c != w:
                break
        if out:
            return {"word": base, "rows": out[:limit + 4]}
        return {"word": w, "rows": []}
    finally:
        db.close()
