"""M2 #20 skill library: each learned automation is a NAMED skill = a list of safe queue tasks, tested before it is saved.

A skill is {name, steps: [task names from assistant_routines.QUEUE_SAFE], note}. `validate()` is the test: unknown steps, empty
or oversized lists, and bad names are refused, so a saved skill can only ever do harmless things; `run()` executes the steps
through the caller's runner and returns per-step results (a failing step is a result, not a crash).
"""

from __future__ import annotations

import re
from typing import Any, Callable

NAME = re.compile(r"^[a-z0-9][a-z0-9 _-]{1,39}$")


def validate(skill: dict[str, Any], allowed: tuple[str, ...]) -> dict[str, Any]:
    name = str(skill.get("name") or "").strip().lower()
    steps = [str(s) for s in (skill.get("steps") or [])]
    if not NAME.match(name):
        raise ValueError("name: 2-40 letters, digits, spaces, - or _")
    if not 1 <= len(steps) <= 8:
        raise ValueError("a skill has 1 to 8 steps")
    bad = [s for s in steps if s not in allowed]
    if bad:
        raise ValueError("not allowed: " + ", ".join(bad) + " (allowed: " + ", ".join(allowed) + ")")
    return {"name": name, "steps": steps, "note": str(skill.get("note") or "")[:120]}


def run(skill: dict[str, Any], runner: Callable[[str], str]) -> list[dict[str, Any]]:
    out = []
    for step in skill["steps"]:
        try:
            out.append({"step": step, "ok": True, "result": str(runner(step))[:120]})
        except Exception as e:  # noqa: BLE001
            out.append({"step": step, "ok": False, "result": str(e)[:120]})
    return out
