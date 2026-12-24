"""Words that are always translated the same way (2026-12-19, owner's pick): names of people, places and techniques in
subtitles. {"Anya": {"": "Anya"}, "Grand Line": {"pt": "Grand Line"}}; "" = every language."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any

import jsonfile
from server_config import CONFIG_PATH

FILE = CONFIG_PATH.parent / "word-list.json"


def load() -> dict[str, dict[str, str]]:
    return jsonfile.load(FILE, {}) or {}


def put(word: str, to: str = "", lang: str = "") -> dict[str, Any]:
    word, to, lang = " ".join(word.split())[:60], " ".join(to.split())[:60], lang.strip().lower()[:2]
    if len(word) < 2:
        raise ValueError("Type the word or name first.")
    d = load()
    d.setdefault(word, {})[lang] = to or word
    jsonfile.save(FILE, d)
    return {"message": f"{word} is now always {to or word}" + (f" in {lang}." if lang else ".")}


def drop(word: str) -> dict[str, Any]:
    d = load()
    d.pop(word, None)
    jsonfile.save(FILE, d)
    return {"message": "Removed."}


def wanted(lines: list[str], lang: str, words: dict[str, dict[str, str]] | None = None) -> dict[str, str]:
    """The listed words that occur in these lines, with how they must be written in `lang`."""
    text, out = "\n".join(lines), {}
    for w, by in (load() if words is None else words).items():
        t = by.get(lang) or by.get("")
        if t and re.search(rf"(?<!\w){re.escape(w)}(?!\w)", text, re.I):
            out[w] = t
    return out


def rule(need: dict[str, str]) -> str:
    return "" if not need else "Always write these names exactly like this: " + "; ".join(f"{a} = {b}" for a, b in list(need.items())[:40]) + ".\n"


def fix(src: str, out: str, need: dict[str, str]) -> str:
    """If the model left the original word in the line, or only changed its capitals, put the listed form there."""
    for w, t in need.items():
        if re.search(rf"(?<!\w){re.escape(w)}(?!\w)", src, re.I) and t not in out:
            out = re.sub(rf"(?<!\w)(?:{re.escape(w)}|{re.escape(t)})(?!\w)", lambda _m, t=t: t, out, flags=re.I)
    return out


def names_in(srt: Path, most: int = 25) -> list[str]:
    """Words with a capital in the middle of a sentence, seen at least three times: likely names."""
    t = re.sub(r"<[^>]+>|^\d+$|^.*-->.*$", "", srt.read_text("utf-8", "replace"), flags=re.M)
    c = Counter(m[1] for m in re.finditer(r"(?<=[a-z,] )([A-Z][a-z]{2,}(?: [A-Z][a-z]{2,})?)", t))
    return [w for w, n in c.most_common(most) if n >= 3]


def rows() -> list[dict[str, str]]:
    return [{"word": w, "line": ", ".join(f"{t}" + (f" ({lg})" if lg else "") for lg, t in by.items())} for w, by in sorted(load().items(), key=lambda x: x[0].lower())]
