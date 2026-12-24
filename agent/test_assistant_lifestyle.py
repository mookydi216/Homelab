import datetime as dt

import assistant_lifestyle as L

TODAY = dt.date(2026, 12, 2)    # a Wednesday


def test_sm2():
    c = L.sm2_next({}, 5, TODAY)
    assert c["interval"] == 1 and c["reps"] == 1 and c["due"] == "2026-12-03"
    c = L.sm2_next(c, 5, TODAY)
    assert c["interval"] == 6
    c = L.sm2_next(c, 5, TODAY)
    assert c["interval"] == 16
    assert L.sm2_next(c, 1, TODAY)["interval"] == 1 and L.sm2_next(c, 1, TODAY)["reps"] == 0


def test_find_dates_todo_rain_price():
    d = L.find_dates("math test on Thursday and entrega 12/12", TODAY)
    assert [x["date"] for x in d] == ["2026-12-03", "2026-12-12"]
    assert L.find_dates("lunch on Thursday", TODAY) == []
    t = L.parse_todo("remind me to buy flux when I'm out", TODAY)
    assert t == {"place": "out", "task": "buy flux"}
    t = L.parse_todo("remind me to bring the laptop tomorrow at 8am", TODAY)
    assert t["due"] == "2026-12-03" and t["time"] == "08:00" and t["task"] == "bring the laptop"
    assert L.rain_alert({8: 70}, 8) and L.rain_alert({8: 10, 9: 20}, 8) is None
    assert "target" in L.price_alert([50, 49, 48], 48.5)
    assert L.price_alert([100] * 10 + [80]).startswith("Down 20 %")
    assert L.price_alert([100, 99, 101]) is None


def test_sleep_diary_internet_idea_mood():
    night = [{"t": i * 60, "motion": 0.02, "hr": 52} for i in range(420)] + [{"t": 9999, "motion": 0.6, "hr": 90}]
    s = L.sleep_summary(night)
    assert s["hours"] == 7.0 and s["restless_min"] == 1
    assert L.diary_entry("2026-12-02", {}) == "2026-12-02: A quiet day."
    assert "Went to school." in L.diary_entry("d", {"places": ["school"], "steps": 5000})
    assert L.internet_down(True, [True, False, False, False]) and not L.internet_down(False, [False] * 3)
    i = L.idea_tag("build a circuit for the room node")
    assert "project" in i["tags"]
    assert "rested" in L.mood_week([8, 8], [0.5], [4000, 6000])


def test_route_and_chain_and_secrets():
    st = {"server_ram_free_gb": 5, "pc_free": True, "cloud_ok": True, "claude_ok": True}
    assert L.route_task({"tokens": 500}, st)["where"] == "server"
    assert L.route_task({"tokens": 9000}, st)["where"] == "gaming_pc"
    assert L.route_task({"tokens": 9000, "secrets": True}, {**st, "pc_free": False})["strip_secrets"]
    assert L.route_task({"tokens": 9000}, {"claude_ok": False})["where"] == "queue"
    assert "[removed]" in L.strip_secrets("password = hunter2 and key AbCdEfGhIjKlMnOpQrStUvWxYz0123456789")
    r = L.run_chain([("a", lambda: None), ("b", lambda: 1 / 0), ("c", lambda: "found")])
    assert r["ok"] and r["source"] == "c" and [t["ok"] for t in r["tried"]] == [False, False, True]
    assert not L.run_chain([("a", lambda: None)])["ok"]


def test_internet_down_needs_three_failures_in_a_row():
    assert not L.internet_down(True, [False, False, True])
    assert L.internet_down(True, [True, False, False, False])


def test_sleep_summary_handles_sparse_watch_samples():
    # 32 samples 15 minutes apart, all still = 8 hours asleep (the watch samples every 15 min to save battery)
    sparse = [{"t": 1000 + i * 900, "motion": 0.02, "hr": 0} for i in range(32)]
    assert L.sleep_summary(sparse)["hours"] >= 7.5
    minute = [{"t": 1000 + i * 60, "motion": 0.0, "hr": 0} for i in range(120)]
    assert L.sleep_summary(minute)["hours"] == 2.0


def test_29_february_does_not_break_the_date_search():
    assert L.find_dates("exam 29/2", dt.date(2028, 3, 10)) == []
