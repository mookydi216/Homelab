#!/usr/bin/env python3
"""words.txt -> app/src/main/assets/lang/<code>.json. A new language: add its code and name to LANGS and a column to words.txt,
or simply put a finished <code>.json into assets/lang. --check: exit 1 when the files are out of date."""
import json, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "app/src/main/assets/lang"
LANGS = [("pt", "Português"), ("es", "Español"), ("fr", "Français"), ("de", "Deutsch")]
rows = [ln.split("|") for ln in (HERE / "words.txt").read_text("utf-8").splitlines() if ln and not ln.startswith("#")]
bad = [r for r in rows if len(r) != len(LANGS) + 1 or not all(r)] + [r for r in rows for c in r[1:] if c.count("{") != r[0].count("{")]
if bad or len({r[0] for r in rows}) != len(rows): sys.exit(f"fix these rows: {bad or [r[0] for r in rows if [x[0] for x in rows].count(r[0]) > 1]}")
for i, (code, name) in enumerate(LANGS, 1):
    t = json.dumps({"_name": name, **{r[0]: r[i] for r in rows}}, ensure_ascii=False, indent=0) + "\n"
    f = OUT / f"{code}.json"
    if "--check" in sys.argv:
        if not f.exists() or f.read_text("utf-8") != t: sys.exit(f"{f.name} is out of date: python3 phone/lang-src/make.py")
    else: OUT.mkdir(parents=True, exist_ok=True); f.write_text(t, "utf-8")
print(len(rows), "texts in", len(LANGS), "languages")
