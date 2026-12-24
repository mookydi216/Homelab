"""Tests for the twelfth batch of TestMode-only improvements. Run: python test_improvements_batch12.py"""
from __future__ import annotations

import tempfile
import time
from pathlib import Path

import sentinel
import smart_forecast
import storage
import sync_dest


# --------------------------------------------------------------------------- storage
def test_storage_size_label():
    assert storage.size_label(0) == "0 B"
    assert storage.size_label(512) == "512 B"
    assert storage.size_label(2048) == "2.0 KB"
    assert storage.size_label(5 * 1024 * 1024) == "5.0 MB"


def test_storage_mirror_summary_and_run_line():
    d = Path(tempfile.mkdtemp())
    f = d / "a.bin"
    f.write_bytes(b"x" * 2048)
    s = storage.mirror_summary([(f, d / "b.bin")])
    assert s["files"] == 1 and s["bytes"] == 2048 and "1 file to copy" in s["text"]
    empty = storage.mirror_summary([])
    assert empty["files"] == 0 and "0 files to copy" in empty["text"]
    line = storage.mirror_run_line({"copied": 3, "bytes": 2 * 1024 * 1024, "removed": 1, "errors": ["x", "y"]})
    assert "3 copied" in line and "2.0 MB" in line and "1 removed" in line and "2 errors" in line
    assert "1 error" in storage.mirror_run_line({"copied": 1, "errors": ["x"]})
    assert storage.mirror_run_line(None) == "0 copied · 0 B"


def test_storage_guard_helpers():
    g = storage.DriveGuard()
    assert storage.drive_issue({"ok": 0}, g) == "failed its SMART self-assessment"
    assert "reallocated sectors" in storage.drive_issue({"ok": 1, "rs": 4}, g)
    assert storage.drive_issue({"ok": 1, "rs": 0}, g) == ""
    empty = storage.guard_summary(g)
    assert empty["count"] == 0 and empty["text"] == "no drives frozen" and empty["lines"] == []
    g.frozen = {"sda", "sdb"}
    g.reasons = {"sda": "failed its SMART self-assessment", "sdb": "mirror partner sda is failing"}
    full = storage.guard_summary(g)
    assert full["count"] == 2 and full["frozen"] == ["sda", "sdb"] and "2 drives frozen" == full["text"]
    assert any("mirror partner" in ln for ln in full["lines"])


# --------------------------------------------------------------------------- sync_dest
def test_sync_dest_layout_helpers():
    assert sync_dest.layout_label("device") == "By device"
    assert sync_dest.layout_label("device-year") == "By device, then year"
    assert sync_dest.layout_label("weird") == "weird"
    choices = sync_dest.layout_choices()
    assert [c["id"] for c in choices] == ["device", "device-year", "device-year-month"]
    assert all(c["text"] for c in choices)


def test_sync_dest_volume_dest_move_lines():
    gb = 1024 ** 3
    v = {"label": "D:", "kind": "fixed", "free": 420 * gb, "total": 931 * gb}
    line = sync_dest.volume_line(v)
    assert line.startswith("D: (fixed)") and "420.0 GB free of 931.0 GB" in line
    assert sync_dest.dest_line({"root": "D:\\Photos", "layout": "device", "custom": True}) == "D:\\Photos (By device)"
    default = sync_dest.dest_line({"layout": "device"})
    assert "default folder" in default and "default" in default
    ml = sync_dest.move_line({"moved": 3, "skipped": 2, "failed": 1})
    assert "3 moved" in ml and "2 already there" in ml and "1 failed" in ml
    assert sync_dest.move_line({}) == "0 moved · 0 already there"


# --------------------------------------------------------------------------- smart_forecast
def test_smart_forecast_status_helpers():
    findings = [
        {"dev": "sda", "drive": "DriveA", "level": "high", "x": "DriveA: bad thing"},
        {"dev": "sdb", "drive": "DriveA", "level": "medium", "x": "DriveA: rising"},
        {"dev": "sdc", "drive": "DriveB", "level": "medium", "x": "DriveB: warm"},
    ]
    assert smart_forecast.level_counts(findings) == {"high": 1, "medium": 2, "low": 0}
    assert smart_forecast.level_counts([]) == {"high": 0, "medium": 0, "low": 0}
    assert smart_forecast.worst_level(findings) == "high"
    assert smart_forecast.worst_level([{"level": "low"}]) == "low"
    assert smart_forecast.worst_level([]) == "none"
    assert smart_forecast.finding_line(findings[0]) == "DriveA: bad thing"
    assert smart_forecast.forecast_line([]) == "SMART: no concerns"
    fl = smart_forecast.forecast_line(findings)
    assert "1 high" in fl and "2 medium" in fl and "bad thing" in fl
    grouped = smart_forecast.by_drive(findings)
    assert set(grouped) == {"DriveA", "DriveB"} and len(grouped["DriveA"]) == 2


# --------------------------------------------------------------------------- sentinel
def test_sentinel_kind_issue_summary():
    assert sentinel.kind_label("corrupt") == "Possible bit rot"
    assert sentinel.kind_label("missing") == "File missing"
    assert sentinel.kind_label("unknown") == "unknown"
    issue = {"path": "C:\\photos\\holiday\\a.jpg", "kind": "corrupt"}
    assert sentinel.issue_line(issue) == "Possible bit rot: a.jpg"
    summ = sentinel.issues_summary([issue, {"path": "b.jpg", "kind": "missing"}])
    assert summ["total"] == 2 and summ["corrupt"] == 1 and summ["missing"] == 1
    assert summ["text"] == "1 bit rot, 1 missing"
    assert sentinel.issues_summary([])["text"] == "no issues"


def test_sentinel_audit_status_lines():
    al = sentinel.audit_line({"checked": 5, "new": 2, "corrupt": 1, "missing": 0})
    assert "5 checked" in al and "2 new" in al and "1 problem" in al
    assert "2 problems" in sentinel.audit_line({"corrupt": 1, "missing": 1})
    assert "problem" not in sentinel.audit_line({"checked": 3, "new": 0})
    now = time.time()
    status = {"files": 100, "last_audit": now - 2 * 86400}
    issues = [{"path": "a.jpg", "kind": "corrupt"}]
    sl = sentinel.status_line(status, issues, now)
    assert "100 files guarded" in sl and "1 bit rot" in sl and "2 days ago" in sl
    assert "audited today" in sentinel.status_line({"files": 5, "last_audit": now}, [], now)
    assert sentinel.status_line({}, [], None).startswith("Sentinel: 0 files guarded")


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            print(f"  FAIL {fn.__name__}: {type(e).__name__}: {e}")
            raise
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} improvement tests passed")
