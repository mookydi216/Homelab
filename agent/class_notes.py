"""H6 class recorder, text side: turn a lesson transcript into a note (paragraphs, key terms, opening summary). Pure logic."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

_STOP = set("the a an and or of to in is are was were be been it this that these those for on with as at by from not but if so we you i he she they "
            "um uh like just okay ok yeah then there their what which when where how can will would should could have has had do does did "
            "de a o e que do da em um uma para com não os as por mais mas se foi ao ele ela eu nós você são é isso isto como também".split())


def paragraphs(segments: list[dict[str, Any]], gap: float = 4.0, span: float = 75.0) -> list[tuple[int, str]]:
    """[(start second, text)] - a new paragraph after a pause of `gap` s or `span` s of speech."""
    out: list[tuple[int, str]] = []
    cur, start, last_end = [], 0.0, 0.0
    for s in segments:
        a, b, t = float(s.get("start") or 0), float(s.get("end") or 0), str(s.get("text") or "").strip()
        if not t:
            continue
        if cur and (a - last_end > gap or a - start > span):
            out.append((int(start), " ".join(cur)))
            cur = []
        if not cur:
            start = a
        cur.append(t)
        last_end = b
    if cur:
        out.append((int(start), " ".join(cur)))
    return out


def key_terms(text: str, n: int = 10) -> list[str]:
    words = [w for w in re.findall(r"[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ'-]{3,}", text.lower()) if w not in _STOP]
    return [w for w, c in Counter(words).most_common(n) if c >= 2]


def note_markdown(title: str, subject: str, day: str, language: str, segments: list[dict[str, Any]]) -> str:
    paras = paragraphs(segments)
    full = " ".join(t for _, t in paras)
    sentences = re.split(r"(?<=[.!?])\s+", full)
    summary = " ".join(sentences[:4])[:500]
    terms = key_terms(full)
    lines = [f"# {title or subject or 'Class'}", "", f"{day} · {subject or 'no subject'} · language: {language or '?'}", ""]
    if summary:
        lines += ["## Summary (opening of the lesson)", summary, ""]
    if terms:
        lines += ["## Key terms", ", ".join(terms), ""]
    lines += ["## Transcript"]
    lines += [f"**{m // 60:02d}:{m % 60:02d}** {t}" for m, t in paras]
    return "\n".join(lines) + "\n"
