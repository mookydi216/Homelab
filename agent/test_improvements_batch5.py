"""Tests for the fifth batch of TestMode-only improvements. Run: python test_improvements_batch5.py"""
from __future__ import annotations

import tempfile
import time
from pathlib import Path

import backup
import compute
import dnsfilter
import photo_index
import summary


def test_bar_and_progress():
    assert summary.bar(0, 4) == "░░░░"
    assert summary.bar(100, 4) == "████"
    assert summary.bar(50, 4) == "██░░"
    assert summary.bar("x", 4) == "░░░░"
    p = summary.progress(1, 4, 4)
    assert p["pct"] == 25.0 and p["bar"] == "█░░░" and p["text"] == "25%"
    assert summary.progress(1, 0)["pct"] == 0.0


def test_trend():
    assert summary.trend(110, 100) == "up 10%"
    assert summary.trend(90, 100) == "down 10%"
    assert summary.trend(100, 100) == "flat"
    assert summary.trend(5, 0) == "new"
    assert summary.trend("x", 1) == "flat"


def test_per_hour_label_count_word_unique():
    assert summary.per_hour(90, 1800) == 180.0
    assert summary.per_hour(1, 0) == 3600.0
    assert summary.per_hour("x", 10) == 0.0
    assert summary.label(True) == "on" and summary.label(False) == "off"
    assert summary.label(True, "yes", "no") == "yes"
    assert summary.count_word(1, "photo") == "1 photo"
    assert summary.count_word(3, "photo") == "3 photos"
    assert summary.count_word(1234, "file", "files") == "1,234 files"
    assert summary.unique([1, 2, 1, 3, 2]) == [1, 2, 3]


def test_eta():
    assert summary.eta(1, 2, 60) == "1 min left"
    assert summary.eta(2, 2, 60) == "done"
    assert summary.eta(1, 4, 40) == "2 min left"
    assert "h left" in summary.eta(1, 100, 3600)
    assert summary.eta("x", 2, 5) == ""


def test_backup_due_text():
    now = time.time()
    assert backup.due_text({"schedule": "manual"}, 0, now) == "manual"
    assert backup.due_text({"schedule": "hours", "hours": 2}, now - 3 * 3600, now) == "overdue"
    assert "h" in backup.due_text({"schedule": "hours", "hours": 1}, now, now)


def test_backup_plans_overview_attention():
    d = Path(tempfile.mkdtemp())
    plans = backup.Plans(d / "plans.json")
    base = {"name": "Docs", "sources": [str(d)], "repo": "/tmp/repo", "password": "secret"}
    p = plans.save_plan({**base, "schedule": "manual"})
    plans.save_plan({**base, "name": "Pics", "schedule": "manual"})
    now = time.time()
    assert plans.overview(now)["plans"] == 2
    assert plans.overview()["never"] == 2
    plans.record(p["id"], {"ok": False, "error": "disk gone", "t": now})
    assert plans.failing()[0]["name"] == "Docs"
    att = {a["name"]: a["reason"] for a in plans.needs_attention()}
    assert att["Docs"] == "last run failed" and att["Pics"] == "never run"


def test_compute_summary_can_do():
    c = compute.Compute(Path(tempfile.mkdtemp()) / "compute.json")
    assert c.summary()["nodes"] == 0 and c.summary()["features_total"] == len(compute.FEATURES)
    c.save({"name": "PC", "url": "http://192.168.1.50:11434", "role": "heavy"})
    s = c.summary()
    assert s["nodes"] == 1 and s["enabled"] == 1 and s["by_role"]["heavy"] == 1
    assert c.can_do("ai_chat") is False  # off until switched on
    c.set_feature("ai_chat", True)
    assert c.can_do("ai_chat") is True
    c.set_feature("docs_chat", True, "server")
    assert c.can_do("docs_chat") is True


def test_dnsfilter_rate_check_percent():
    d = Path(tempfile.mkdtemp())
    dns = dnsfilter.DnsFilter(d, lists=[])
    now = time.time()
    assert dns.percent_blocked() == 0.0
    dns.stats = {"queries": 100, "blocked": 30, "since": int(now - 3600)}
    assert dns.percent_blocked() == 30.0
    assert 90 <= dns.rate(now) <= 100
    dns.allow.add("good.example")
    dns.deny.add("bad.example")
    assert dns.check("good.example")["blocked"] is False
    assert dns.check("bad.example")["blocked"] is True
    assert dns.check("other.example")["blocked"] is False
    try:
        dns.check("not a domain")
        raise AssertionError("expected ValueError")
    except ValueError:
        pass


def test_photo_index_timeline_tags_recent():
    idx = photo_index.Index(Path(tempfile.mkdtemp()) / "photos.db")
    now = time.time()
    for i, (taken, tags) in enumerate(((now - 100, "dog, park"), (now - 200, "dog"), (now - 40 * 86400, "beach"))):
        pid = photo_index.photo_id(f"/p/{i}.jpg")
        idx.db.execute("INSERT OR REPLACE INTO p (id,path,owner,taken,lat,lon,w,h,size,mtime,tags,tagged) VALUES (?,?,?,?,?,?,?,?,?,?,?,1)",
                       (pid, f"/p/{i}.jpg", "_owner", taken, None, None, 100, 100, 10, taken, tags))
    idx.db.commit()
    assert sum(m["count"] for m in idx.timeline()) == 3
    tags = {t["tag"]: t["count"] for t in idx.top_tags()}
    assert tags["dog"] == 2 and tags["beach"] == 1
    assert len(idx.recent(days=1)) == 2
    assert len(idx.recent(days=90)) == 3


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
