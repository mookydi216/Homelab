import smart_forecast as sf

DAY = 86400


def hist(tmp_path, points):
    """points: list of (days_ago, {attr: value})"""
    h = sf.History(tmp_path / "s.json")
    h.data["/dev/sda"] = [[int(1_000_000_000 - d * DAY), {str(k): v for k, v in a.items()}] for d, a in sorted(points, reverse=True)]
    return h, 1_000_000_000


def test_counter_leaves_zero(tmp_path):
    h, now = hist(tmp_path, [(20, {5: 0}), (10, {5: 0}), (0, {5: 3})])
    f = h.forecast(now=now)
    assert any("went from 0 to 3" in x["x"] and x["level"] == "high" for x in f)


def test_accelerating_and_days_to_limit(tmp_path):
    h, now = hist(tmp_path, [(21, {5: 10}), (14, {5: 11}), (7, {5: 12}), (0, {5: 30})])
    f = h.forecast(realloc_limit=100, now=now)
    assert any("rising faster" in x["x"] for x in f)
    d = [x for x in f if "reach 100" in x["x"]]
    assert d and d[0]["days"] == 27  # (100-30)/(18/7)


def test_flat_is_quiet(tmp_path):
    h, now = hist(tmp_path, [(20, {5: 4, 194: 35}), (10, {5: 4, 194: 36}), (0, {5: 4, 194: 36})])
    assert h.forecast(now=now) == []


def test_ssd_wear_and_temp_and_cable(tmp_path):
    h, now = hist(tmp_path, [(35, {"percentage_used": 50, "temperature": 35, "199": 0}), (14, {"percentage_used": 60, "temperature": 40}), (7, {"percentage_used": 65, "temperature": 44}), (0, {"percentage_used": 70, "temperature": 46})])
    f = h.forecast(now=now)
    assert any("SSD wear" in x["x"] for x in f) and any("warmer" in x["x"] for x in f)
    h2, now = hist(tmp_path, [(14, {199: 0}), (7, {199: 2}), (0, {199: 40})])
    assert any("SATA cable" in x["x"] for x in h2.forecast(now=now))


def test_record_throttles(tmp_path):
    h = sf.History(tmp_path / "s.json")
    d = [{"dev": "/dev/sda", "attrs": {5: 0, 9: None}}]
    assert h.record(d, 1000) and not h.record(d, 1000 + 3600) and h.record(d, 1000 + 7 * 3600)
    assert sf.History(tmp_path / "s.json").data["/dev/sda"][0][1] == {"5": 0}
