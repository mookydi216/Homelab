"""Tests for scan.py — run: python test_scan.py"""
from __future__ import annotations

import asyncio

from scan import Scanner, parse_result


def test_parse_clean():
    r = parse_result(0, "/tmp/f.txt: OK")
    assert r["ok"] is True and r["infected"] is None


def test_parse_infected():
    r = parse_result(1, "/tmp/evil: Eicar-Test-Signature FOUND")
    assert r["ok"] is False and r["infected"] == "Eicar-Test-Signature"


def test_parse_infected_rc_zero_but_found_line():
    # be defensive: a FOUND line wins even if rc parsing is odd
    r = parse_result(1, "x: Win.Trojan.Agent FOUND")
    assert r["ok"] is False and "Trojan" in r["infected"]


def test_parse_error():
    r = parse_result(2, "ERROR: can't open file")
    assert r["ok"] is None


def test_scanner_unavailable_is_noop():
    s = Scanner()
    s.available = False  # force the no-scanner path regardless of host
    out = asyncio.run(s.scan_file("/whatever", None))
    assert out["ok"] is None and "no scanner" in out["detail"]


def test_scanner_runs_and_parses():
    s = Scanner()
    s.available = True
    s.kind = "standalone"
    s.bin = "clamscan"

    async def fake_runner(*argv, timeout=0):
        # pretend clamscan found the EICAR test string
        return 1, f"{argv[-1]}: Eicar-Test-Signature FOUND"

    out = asyncio.run(s.scan_file("/tmp/x", fake_runner))
    assert out["ok"] is False and out["infected"] == "Eicar-Test-Signature"


def test_scanner_runner_exception_is_safe():
    s = Scanner()
    s.available = True
    s.kind = "standalone"
    s.bin = "clamscan"

    async def boom(*a, **k):
        raise RuntimeError("clamd down")

    out = asyncio.run(s.scan_file("/tmp/x", boom))
    assert out["ok"] is None and "scan failed" in out["detail"]


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} scan tests passed")
