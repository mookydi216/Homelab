"""python test_memory_guard.py - what is stopped when memory runs low, and started again later (no Docker)."""
import tempfile
from pathlib import Path

import memory_guard as mg


def test_stop_and_start_again():
    up, calls, free = set(mg.PARK_ORDER[:2]), [], [100]

    def docker(*a):
        calls.append(a)
        if a[0] == "ps":
            return 0, "\n".join(up)
        (up.discard if a[0] == "stop" else up.add)(a[-1])
        return 0, ""

    with tempfile.TemporaryDirectory() as d:
        g = mg.MemoryGuard(Path(d) / "g.json", log=lambda s: None, mem=lambda: free[0], docker=docker)
        first = mg.PARK_ORDER[0]
        assert first in g.tick() and g.status()["parked"] == [first]
        up.add(first)  # its owner starts it by hand while memory is still low
        assert first in g.tick() and g.status()["parked"] == [first]  # listed once
        free[0] = mg.HIGH_MB + 1
        assert g.tick() == ""  # not at once
        g.calm_since -= mg.CALM_S + 1
        assert "started" in g.tick() and g.status()["parked"] == [] and first in up


if __name__ == "__main__":
    test_stop_and_start_again()
    print("ok - 1 test")
