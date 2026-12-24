"""Smoke test for fleet export/import (L): round-trip, wrong password, and tampering are all
rejected the same way (AES-GCM's own tag). Run with the agent's venv python: python test_fleet_export.py"""
from __future__ import annotations

import tempfile
from pathlib import Path

import fleet_export


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise SystemExit(f"FAIL: {msg}")
    print(f"  ok  {msg}")


tmp = Path(tempfile.mkdtemp())
(tmp / "a.txt").write_text("hello")
(tmp / "b.txt").write_text("world")
paths = {"a.txt": tmp / "a.txt", "b.txt": tmp / "b.txt", "missing.txt": tmp / "missing.txt"}
out = tmp / "export.hlfe"

included = fleet_export.export_bundle(paths, out, "sekret")
check(included == ["a.txt", "b.txt"], "a missing source file is skipped, not an error")
check(out.is_file() and out.stat().st_size > 0, "the export file is written")

files = fleet_export.import_bundle(out, "sekret")
check(files == {"a.txt": b"hello", "b.txt": b"world"}, "round-trip returns exactly what was exported")

try:
    fleet_export.import_bundle(out, "wrong")
    check(False, "a wrong password should have raised")
except ValueError as e:
    check("wrong password" in str(e), "a wrong password is rejected")

tampered = bytearray(out.read_bytes())
tampered[-1] ^= 0xFF
(tmp / "tampered.hlfe").write_bytes(bytes(tampered))
try:
    fleet_export.import_bundle(tmp / "tampered.hlfe", "sekret")
    check(False, "a tampered file should have raised even with the right password")
except ValueError:
    check(True, "tampering is caught even with the correct password")

not_a_bundle = tmp / "notabundle.hlfe"
not_a_bundle.write_bytes(b"not a real export file at all")
try:
    fleet_export.import_bundle(not_a_bundle, "sekret")
    check(False, "a file with no magic header should have raised")
except ValueError as e:
    check("not a Homelab fleet export file" in str(e), "a non-export file is rejected before touching the password")

print("ALL OK")
