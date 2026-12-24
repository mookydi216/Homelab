"""Audiobook page-follow: where in the e-book the narrator is at each moment, from a speech-to-text transcript.

The book's paragraphs (reader_pages' own epub/txt extraction, the same ones the reading plan uses) are matched to the
transcript in order: each paragraph's first words become word-triples that are looked up in the transcript's words; the
place most triples agree on (and after the previous paragraph) is where it starts. Speech recognition gets words wrong,
so a paragraph needs only a couple of matching triples; paragraphs with none get a time in between their neighbours
(marked "interp"). Word times inside a segment are spread evenly over it.

alignment = {"version": 2, "duration", "language", "paragraphs": n, "matched": n, "points": [{"p", "t", "lead", "interp"?}]}
p = the paragraph's number in the book, t = seconds into the audio, lead = its first words (the reading plan's anchor).
"""

from __future__ import annotations

import bisect
import re
import unicodedata
from typing import Any

WORD = re.compile(r"[\w']+", re.U)
LEAD_WORDS = 14
WINDOW = 0.06    # a paragraph is looked for within +-6 % of the narration around where its share of the book puts it


def norm_words(text: str) -> list[str]:
    t = text.lower()
    if not t.isascii():
        t = "".join(c for c in unicodedata.normalize("NFKD", t) if not unicodedata.combining(c))
    return WORD.findall(t)


def transcript_words(segments: list[dict[str, Any]]) -> tuple[list[str], list[float]]:
    words: list[str] = []
    times: list[float] = []
    for s in segments:
        w = norm_words(s.get("text", ""))
        if not w:
            continue
        span = max(0.0, float(s["end"]) - float(s["start"]))
        for i, x in enumerate(w):
            words.append(x)
            times.append(float(s["start"]) + span * i / len(w))
    return words, times


def lead(text: str, n: int = 8) -> str:
    return " ".join(text.split()[:n])


def align(paragraphs: list[str], segments: list[dict[str, Any]], duration: float = 0.0, language: str = "") -> dict[str, Any]:
    """Each paragraph is looked for only near where it should be (its share of the book's text ~ its share of the
    narration, +- WINDOW), all its word-triples vote (rare triples count more), and at the end only the longest run of
    matches that go forward in both book and audio is kept. Searching the whole audio instead does not work: a few false
    matches on common phrases drag every later paragraph to the end."""
    words, times = transcript_words(segments)
    n = len(words)
    tri: dict[tuple[str, str, str], list[int]] = {}
    for i in range(n - 2):
        tri.setdefault((words[i], words[i + 1], words[i + 2]), []).append(i)
    para_words = [norm_words(t) for t in paragraphs]
    total = max(1, sum(map(len, para_words)))
    window = max(3000, int(n * WINDOW))
    cands: list[tuple[int, int, float]] = []   # (paragraph, word position, score)
    acc = 0
    for p, all_words in enumerate(para_words):
        w = all_words[:LEAD_WORDS * 3]
        expected = int(n * acc / total)
        acc += len(all_words)
        if len(w) < 3:
            continue
        votes: dict[int, float] = {}
        for k in range(len(w) - 2):
            hits = tri.get((w[k], w[k + 1], w[k + 2]), ())
            if not hits or len(hits) > 40:
                continue      # unknown, or so common it says nothing ("i don't know")
            for pos in hits:
                start = pos - k
                if abs(start - expected) <= window:
                    votes[start] = votes.get(start, 0) + 1.0 / len(hits)
        if not votes:
            continue
        best = max(votes, key=lambda st: votes[st])
        if votes[best] >= (1.5 if len(w) >= 8 else 0.9):
            cands.append((p, best, votes[best]))
    # keep the longest chain that moves forward in both the book and the audio (drops the stray matches)
    keep = _longest_forward(cands)
    points: list[dict[str, Any]] = [{"p": p, "t": round(times[max(0, min(pos, n - 1))], 2), "lead": lead(paragraphs[p])} for p, pos, _ in keep]
    matched = len(points)
    # fill the paragraphs in between with a time spread by their length
    full: list[dict[str, Any]] = []
    known = {pt["p"]: pt for pt in points}
    anchors = [(-1, 0.0)] + [(pt["p"], pt["t"]) for pt in points] + [(len(paragraphs), duration or (times[-1] if times else 0.0))]
    for (pa, ta), (pb, tb) in zip(anchors, anchors[1:]):
        if pa >= 0:
            full.append(known[pa])
        gap = [q for q in range(pa + 1, pb) if q < len(paragraphs) and paragraphs[q].strip()]
        if not gap or not points:
            continue
        lens = [max(1, len(paragraphs[q])) for q in gap]
        acc = max(1, len(paragraphs[pa])) if pa >= 0 else 1
        total = sum(lens) + acc
        for q, ln in zip(gap, lens):
            full.append({"p": q, "t": round(ta + (tb - ta) * acc / total, 2), "lead": lead(paragraphs[q]), "interp": True})
            acc += ln
    return {"version": 2, "duration": duration, "language": language, "paragraphs": len(paragraphs), "matched": matched,
            "points": sorted(full, key=lambda x: x["p"])}


def _longest_forward(c: list[tuple[int, int, float]]) -> list[tuple[int, int, float]]:
    """Longest subsequence with increasing word position (paragraphs are already in order) - O(n log n)."""
    tails: list[int] = []
    tail_idx: list[int] = []
    prev = [-1] * len(c)
    for i, (_, pos, _) in enumerate(c):
        j = bisect.bisect_left(tails, pos)
        if j == len(tails):
            tails.append(pos); tail_idx.append(i)
        else:
            tails[j] = pos; tail_idx[j] = i
        prev[i] = tail_idx[j - 1] if j > 0 else -1
    out, k = [], tail_idx[-1] if tail_idx else -1
    while k >= 0:
        out.append(c[k]); k = prev[k]
    return out[::-1]


def time_to_paragraph(alignment: dict[str, Any], t: float) -> int:
    """The paragraph being read at `t` seconds (for a reader app following the audio)."""
    best = 0
    for pt in alignment.get("points", []):
        if pt["t"] <= t:
            best = pt["p"]
        else:
            break
    return best


def paragraph_time(alignment: dict[str, Any], p: int) -> float | None:
    """When paragraph `p` starts being read, or None when it is not in the alignment."""
    for pt in alignment.get("points", []):
        if pt["p"] == p:
            return float(pt["t"])
    return None


def position(alignment: dict[str, Any], t: float) -> dict[str, Any]:
    """A reader's place in the book at `t` seconds: paragraph, percent read, time left and quality."""
    points = alignment.get("points", [])
    p = time_to_paragraph(alignment, t)
    first = points[0].get("p", 0) if points else 0
    last = points[-1].get("p", first) if points else 0
    span = max(1, last - first)
    pct = round(100 * max(0.0, min(1.0, (p - first) / span)), 1)
    duration = float(alignment.get("duration") or (points[-1]["t"] if points else 0))
    return {"paragraph": p, "percent": pct, "left_s": round(max(0.0, duration - t), 1),
            "interpolated": any(pt.get("interp") for pt in points if pt["p"] == p)}


def at_percent(alignment: dict[str, Any], pct: float) -> float:
    """Seek: the audio time at a percentage through the book (the inverse of `position`)."""
    pts = alignment.get("points", [])
    if not pts:
        return 0.0
    first, last = pts[0].get("p", 0), pts[-1].get("p", pts[0].get("p", 0))
    target = first + (last - first) * (max(0.0, min(100.0, float(pct))) / 100)
    for a, b in zip(pts, pts[1:]):
        if a["p"] <= target <= b["p"]:
            span = max(1, b["p"] - a["p"])
            return round(a["t"] + (b["t"] - a["t"]) * (target - a["p"]) / span, 2)
    return float(pts[-1]["t"])


def quality(alignment: dict[str, Any]) -> dict[str, Any]:
    """How good an alignment is, for a 'follow along' status card: matched share and interpolated count."""
    pts = alignment.get("points", [])
    total = int(alignment.get("paragraphs") or len(pts))
    interp = sum(1 for pt in pts if pt.get("interp"))
    matched = int(alignment.get("matched") or (len(pts) - interp))
    return {"paragraphs": total, "matched": matched, "interpolated": interp,
            "pct": round(100 * matched / total, 1) if total else 0.0}
