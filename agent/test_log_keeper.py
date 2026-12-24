import gzip
import os
import time

import log_keeper as lk

DAY = 86400


def test_fold_keeps_every_distinct_line():
    t = "a\na\na\nb\na\n"
    assert lk.fold(t) == "a  (x3)\nb\na\n"


def test_settings_validation():
    assert lk.clean_settings({"compact_after_days": 400})["compact_after_days"] == 400
    import pytest
    with pytest.raises(ValueError):
        lk.clean_settings({"compact_after_days": 5})
    assert lk.clean_settings(None) == lk.DEFAULTS


def mk(p, text, age_days, now):
    p.write_text(text)
    t = now - age_days * DAY
    os.utime(p, (t, t))


def test_move_then_compact_round_trip(tmp_path):
    now = time.time()
    src, dst = tmp_path / "fast", tmp_path / "logs"
    src.mkdir()
    mk(src / "build-3.1.log", "x\nx\nerr one\n", 400, now)
    mk(src / "build-3.2.log", "recent\n", 2, now)
    r = lk.run(src, dst, lk.clean_settings({}), now)
    assert r["moved"] == 1 and (src / "build-3.2.log").exists() and not (src / "build-3.1.log").exists()
    assert len(r["bundles"]) == 1
    text = gzip.open(r["bundles"][0], "rb").read().decode()
    assert "=== build-3.1.log ===" in text and "x  (x2)" in text and "err one" in text
    assert not list(dst.rglob("build-3.1.log"))                    # original replaced by the bundle
    r2 = lk.run(src, dst, {"compact_after_days": 365, "keep_forever": True}, now)
    assert r2["bundles"] == []


def test_young_month_is_not_compacted(tmp_path):
    now = time.time()
    src, dst = tmp_path / "fast", tmp_path / "logs"
    src.mkdir()
    mk(src / "build-9.log", "old\n", 30, now)
    r = lk.run(src, dst, lk.clean_settings({}), now)
    assert r["moved"] == 1 and r["bundles"] == [] and list(dst.rglob("build-9.log"))


def test_lines_that_look_folded_and_a_failed_check(tmp_path, monkeypatch):
    now = time.time()
    month = tmp_path / "logs" / "builds" / "2020-01"
    month.mkdir(parents=True)
    mk(month / "build-1.log", "retry  (x3)\nodd (a  (x)\nodd (a  (x)\n", 900, now)
    made = lk.compact(tmp_path / "logs", 365, now)
    before = open(made[0], "rb").read()
    mk(month / "build-2.log", "later\n", 900, now)
    monkeypatch.setattr(lk, "fold", lambda text: "")
    for _ in range(2):
        try:
            lk.compact(tmp_path / "logs", 365, now)
            raise AssertionError("a bundle without the lines was accepted")
        except RuntimeError:
            pass
    assert open(made[0], "rb").read() == before and sorted(p.name for p in month.iterdir()) == ["2020-01.log.gz", "build-2.log"]
    monkeypatch.undo()
    lk.compact(tmp_path / "logs", 365, now)
    text = gzip.open(made[0], "rb").read().decode()
    assert "retry  (x3)" in text and "later" in text
