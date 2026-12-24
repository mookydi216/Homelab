"""Tests for locator.py — run: python test_locator.py"""
from __future__ import annotations

import tempfile
from pathlib import Path

from locator import DEFAULT_INTERVAL_S, DEFAULT_MIN_MOVE_M, Locator, haversine_m


def _new() -> Locator:
    return Locator(Path(tempfile.mkdtemp()) / "locator.json")


def test_haversine_known_distance():
    # ~111.2 m per 0.001 deg of latitude near the equator
    d = haversine_m(0.0, 0.0, 0.001, 0.0)
    assert 110 < d < 112, d


def test_report_stores_fix_and_defaults():
    loc = _new()
    d = loc.report("w1", {"lat": 38.72, "lon": -9.14, "acc": 8, "batt": 84, "chg": False}, name="My Watch", now=1000)
    assert d["interval"] == DEFAULT_INTERVAL_S
    assert d["min_move"] == DEFAULT_MIN_MOVE_M
    assert d["silenced"] is False and d["watched"] is False
    v = loc.view(now=1001)
    assert v["watch"]["lat"] == 38.72 and v["watch"]["batt"] == 84
    assert v["watch"]["name"] == "My Watch"
    assert v["watch"]["stale"] is False


def test_report_requires_device_and_validates_coords():
    loc = _new()
    try:
        loc.report("", {"lat": 1, "lon": 2}); assert False
    except ValueError:
        pass
    try:
        loc.report("w1", {"lat": 999, "lon": 2}); assert False
    except ValueError:
        pass


def test_heartbeat_keeps_last_position():
    loc = _new()
    loc.report("w1", {"lat": 10.0, "lon": 20.0, "batt": 90}, now=1000)
    loc.report("w1", {"batt": 88}, now=1300)  # battery-only heartbeat, no GPS spent
    v = loc.view(now=1301)
    assert v["watch"]["lat"] == 10.0 and v["watch"]["lon"] == 20.0  # position retained
    assert v["watch"]["batt"] == 88  # battery updated
    assert v["watch"]["fix_age"] >= 300  # but the fix itself is older than the heartbeat


def test_moved_distance_computed():
    loc = _new()
    loc.report("w1", {"lat": 0.0, "lon": 0.0}, now=1000)
    loc.report("w1", {"lat": 0.001, "lon": 0.0}, now=1060)
    # internal moved_m on the stored entry
    assert 110 < loc.state["reporters"]["w1"]["moved_m"] < 112


def test_watched_flag_when_other_device_views():
    loc = _new()
    loc.view(viewer_id="phoneA", viewer_name="Finder", now=1000)
    # watch reports at 1030: a viewer looked 30 s ago -> watched
    d = loc.report("w1", {"lat": 1, "lon": 1}, now=1030)
    assert d["watched"] is True
    # at 1100, the viewer is stale (>45 s) -> not watched
    d2 = loc.report("w1", {"lat": 1, "lon": 1}, now=1100)
    assert d2["watched"] is False


def test_watch_viewing_itself_does_not_trip_warning():
    loc = _new()
    # a device that both reports and (somehow) views should not warn about itself
    loc.view(viewer_id="w1", now=1000)
    d = loc.report("w1", {"lat": 1, "lon": 1}, now=1010)
    assert d["watched"] is False


def test_boost_shortens_interval_and_drops_distance_filter():
    loc = _new()
    loc.boost(120, now=1000)
    d = loc.report("w1", {"lat": 1, "lon": 1}, now=1005)
    assert d["boost"] > 0
    assert d["interval"] == loc.settings["boost_interval_s"]
    assert d["min_move"] == 0  # boosted => always take a fresh fix
    # after it lapses, back to normal
    d2 = loc.report("w1", {"lat": 1, "lon": 1}, now=2000)
    assert d2["boost"] == 0 and d2["interval"] == DEFAULT_INTERVAL_S and d2["min_move"] == DEFAULT_MIN_MOVE_M


def test_silence_from_settings_and_from_watch():
    loc = _new()
    loc.set_settings(silenced=True)
    d = loc.report("w1", {"batt": 50}, now=1000)
    assert d["silenced"] is True
    # watch un-silences itself via the report
    d2 = loc.report("w1", {"batt": 50, "silenced": False}, now=1010)
    assert d2["silenced"] is False
    assert loc.public_settings()["silenced"] is False


def test_set_settings_clamps():
    loc = _new()
    s = loc.set_settings(interval_s=1, min_move_m=99999)
    assert s["interval_s"] >= 10
    assert s["min_move_m"] <= 5000


def test_persistence_roundtrip():
    p = Path(tempfile.mkdtemp()) / "locator.json"
    a = Locator(p)
    a.report("w1", {"lat": 5, "lon": 6, "batt": 70}, name="W", now=1000)
    a.set_settings(interval_s=60, min_move_m=30)
    b = Locator(p)
    assert b.view(now=1001)["watch"]["lat"] == 5
    assert b.public_settings()["interval_s"] == 60 and b.public_settings()["min_move_m"] == 30


def test_directives_name_who_is_looking():
    with tempfile.TemporaryDirectory() as d:
        loc = Locator(Path(d) / "l.json")
        loc.view(viewer_id="phoneA", viewer_name="Dad's phone", now=1000)
        loc.view(viewer_id="webB", viewer_name="Browser", now=1000)
        assert sorted(loc.directives(exclude_viewer="webB", now=1001)["viewers"]) == ["Dad's phone"]
        assert loc.directives(now=1001)["viewers"] and loc.directives(now=9000)["viewers"] == []


def test_locate_now_request():
    loc = _new()
    loc.report("w1", {"lat": 1, "lon": 2, "batt": 80}, now=1000)
    assert loc.directives(now=1001)["locate"] is False
    loc.request_locate(now=1002)
    assert loc.directives(now=1003)["locate"] is True
    assert loc.view(now=1003)["locate_pending"] is True
    # a heartbeat without a fix does not answer it
    loc.report("w1", {"batt": 80}, now=1004)
    assert loc.directives(now=1005)["locate"] is True
    # a fix answers it
    d = loc.report("w1", {"lat": 1.0001, "lon": 2, "batt": 80}, now=1006)
    assert d["locate"] is False
    # an unanswered request lapses
    loc.request_locate(now=2000)
    assert loc.locate_pending(now=2000 + 601) is False


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} locator tests passed")


def test_check_history() -> None:
    import tempfile, os
    with tempfile.TemporaryDirectory() as d:
        L = Locator(os.path.join(d, "loc.json"))
        L.report("w1", {"batt": 80}, now=1000)
        L.view(viewer_id="p1", viewer_name="Dad's phone", now=1000)
        L.view(viewer_id="p1", viewer_name="Dad's phone", now=1030)          # same check (map refresh)
        L.view(viewer_id="p2", viewer_name="Mum", now=1040)
        L.view(viewer_id="p1", viewer_name="Dad's phone", now=1200)          # a new look 2+ minutes later
        c = L.checks()
        assert c["seq"] == 3 and [x["name"] for x in c["checks"]] == ["Dad's phone", "Mum", "Dad's phone"]
        assert c["checks"][0]["seq"] == 3 and c["checks"][0]["ts"] == 1200
        assert [x["seq"] for x in L.checks(after=2)["checks"]] == [3]
        assert L.directives(now=1201)["check_seq"] == 3
        L2 = Locator(os.path.join(d, "loc.json"))                            # survives a restart
        assert L2.checks()["seq"] == 3
        L2.clear_checks()
        assert L2.checks()["checks"] == [] and L2.checks()["seq"] == 3        # seq keeps counting
