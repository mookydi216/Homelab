"""I2 typing and coding trainer: a short exercise (3-5 lines) from the owner's OWN code/notes, and a score.

`pick(files, seed)` chooses a snippet from the given text files (never secrets: lines that look like keys/passwords are
dropped); `score(expected, typed, seconds)` -> {wpm, accuracy, errors}. The route supplies the file list (the repo + notes).
"""

from __future__ import annotations

import random
import re
from pathlib import Path
from typing import Any

import assistant_lifestyle as life

_SKIP = re.compile(r"^\s*(#|//|\*|/\*|import |from )")


def pick(files: list[Path], seed: int | None = None, lines: int = 4) -> dict[str, str]:
    rng = random.Random(seed)
    for _ in range(30):
        if not files:
            break
        f = rng.choice(files)
        try:
            rows = [r.rstrip() for r in f.read_text(encoding="utf-8", errors="ignore").splitlines()[:600]]
        except OSError:
            continue
        good = [i for i in range(len(rows) - lines) if all(8 <= len(r) <= 90 and not _SKIP.match(r) for r in rows[i:i + lines])]
        if not good:
            continue
        i = rng.choice(good)
        text = "\n".join(rows[i:i + lines])
        if life.strip_secrets(text) != text:
            continue                                   # never show anything that looks like a key or password
        return {"file": f.name, "text": text}
    return {"file": "", "text": "def hello():\n    return 'type me'\n"}


def score(expected: str, typed: str, seconds: float) -> dict[str, Any]:
    n = max(len(expected), 1)
    ok = sum(1 for a, b in zip(expected, typed) if a == b)
    errors = n - ok + max(0, len(typed) - n)
    minutes = max(seconds, 1.0) / 60
    return {"wpm": round((len(typed) / 5) / minutes, 1), "accuracy": round(100 * ok / n, 1), "errors": errors}
