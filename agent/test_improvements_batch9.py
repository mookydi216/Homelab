"""Tests for the ninth batch of TestMode-only improvements. Run: python test_improvements_batch9.py"""
from __future__ import annotations

import book_covers
import book_reading_plan as brp
import briefing
import textfmt


def _png(w: int, h: int) -> bytes:
    # 8-byte signature, then IHDR length (4) + type (4), then width / height at bytes 16-24.
    return b"\x89PNG\r\n\x1a\n" + b"\x00" * 8 + w.to_bytes(4, "big") + h.to_bytes(4, "big")


# --------------------------------------------------------------------------- briefing
def test_briefing_disk_health_line():
    assert briefing.disk_health_line([]) == "no disks reported"
    assert briefing.disk_health_line([{"m": "sda", "p": 91}, {"m": "sdb", "p": 62}]) == "sda 91% FULL, sdb 62%"


def test_briefing_backup_worst():
    assert briefing.backup_worst([{"ok": True, "restore_ok": True}]) == "all OK"
    assert briefing.backup_worst([{"ok": True, "restore_ok": None}]) == "never restored"
    assert briefing.backup_worst([{"ok": True, "restore_ok": False}]) == "restore failed"
    assert briefing.backup_worst([{"ok": False, "restore_ok": True}]) == "backup failed"
    assert briefing.backup_worst([]) == "all OK"


def test_briefing_needs_attention_status_word_summary():
    clean = {"health": {"smart_ok": True, "disks": [{"m": "sda", "p": 50}]},
             "backups": [{"name": "Daily", "ok": True, "restore_ok": True}], "alerts": []}
    assert briefing.needs_attention(clean) == []
    assert briefing.status_word(clean) == "all clear"
    bad = {"health": {"smart_ok": False, "smart_bad": ["sdb"], "disks": [{"m": "sda", "p": 93}]},
           "backups": [{"name": "Daily", "ok": False}, {"name": "Weekly", "ok": True, "restore_ok": False}],
           "alerts": ["a", "b"], "weather": {"sky": "rain", "min_c": 10, "max_c": 15}}
    needs = briefing.needs_attention(bad)
    assert any("drive problem" in x for x in needs)
    assert any("almost full" in x for x in needs)
    assert any("Daily" in x and "failed" in x for x in needs)
    assert any("restore test failed" in x for x in needs)
    assert any("2 open alert" in x for x in needs)
    assert briefing.status_word(bad) == "problem"
    attention = {"health": {"smart_ok": True, "disks": []}, "backups": [], "alerts": ["one"]}
    assert briefing.status_word(attention) == "attention"
    s = briefing.brief_summary(bad)
    assert s["status"] == "problem" and s["backups"] == "backup failed"
    assert "rain" in s["weather"] and s["alerts"] == 2 and len(s["attention"]) == 5


# --------------------------------------------------------------------------- book covers
def test_book_covers_header_helpers():
    png = _png(360, 540)
    assert book_covers.is_image(png) is True
    assert book_covers.is_image(b"not a picture") is False
    assert book_covers.is_image(None) is False
    assert book_covers.aspect(png) == round(360 / 540, 2)
    assert book_covers.aspect(b"") == 0.0
    assert book_covers.orientation(png) == "portrait"
    assert book_covers.orientation(_png(800, 600)) == "landscape"
    assert book_covers.orientation(_png(500, 500)) == "square"
    assert book_covers.orientation(b"") == "unknown"
    assert book_covers.cover_size_text(png) == "360x540"
    assert book_covers.cover_size_text(b"") == ""
    info = book_covers.cover_info(png)
    assert info["kind"] == "png" and info["width"] == 360 and info["height"] == 540
    assert info["orientation"] == "portrait" and info["bytes"] == len(png)


# --------------------------------------------------------------------------- textfmt
def test_textfmt_initial_count_bytes_duration_percent():
    assert textfmt.initials("Ada Lovelace") == "AL"
    assert textfmt.initials("grace hopper", 1) == "G"
    assert textfmt.initials("") == ""
    assert textfmt.count_word(1, "file") == "1 file"
    assert textfmt.count_word(3, "file") == "3 files"
    assert textfmt.count_word(2, "person", "people") == "2 people"
    assert textfmt.bytes_text(0) == "0 B"
    assert textfmt.bytes_text(2048) == "2.0 KB"
    assert textfmt.bytes_text(5 * 1024 * 1024) == "5.0 MB"
    assert textfmt.duration(3661) == "1h 1m"
    assert textfmt.duration(90) == "1m 30s"
    assert textfmt.duration(60) == "1m"
    assert textfmt.duration(45) == "45s"
    assert textfmt.percent(3, 4) == "75%"
    assert textfmt.percent(1, 0) == "0%"
    assert textfmt.percent(0, 0) == "0%"


# --------------------------------------------------------------------------- reading plan
def test_reading_plan_counts_line_progress_final_changed():
    plan = {"model": "llama3.2:3b", "skip": [1, 2], "male": [3], "female": []}
    assert brp.plan_counts(plan) == {"skip": 2, "male": 1, "female": 0}
    assert brp.plan_counts(None) == {"skip": 0, "male": 0, "female": 0}
    assert brp.plan_line(plan) == "Skip 2, 1 male, 0 female voices (llama3.2:3b)"
    assert brp.plan_line(None) == "Skip 0, 0 male, 0 female voices"
    prog = brp.job_progress({"status": "running", "pct": 45})
    assert prog["status"] == "running" and prog["pct"] == 45.0 and prog["word"] == "Reading"
    assert brp.job_progress(None)["word"] == "Not started"
    assert brp.job_progress({"status": "error", "error": "no model"})["error"] == "no model"
    assert brp.is_final("done") is True and brp.is_final("error") is True
    assert brp.is_final("running") is False and brp.is_final(None) is False
    assert brp.plan_changed(plan, {**plan, "made": 999, "model": "other"}) is False
    assert brp.plan_changed(plan, {**plan, "skip": [1]}) is True
    assert brp.plan_changed(None, plan) is True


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
