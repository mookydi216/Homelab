import assistant_sensors as s

HOME = {"name": "home", "lat": 38.7000, "lon": -9.1000, "radius": 100}
SCHOOL = {"name": "school", "lat": 38.7100, "lon": -9.1200, "radius": 150}


def test_places_are_validated():
    out = s.clean_places([{"name": " Home ", "lat": "38.7", "lon": -9.1}, {"name": "", "lat": 1, "lon": 1},
                          {"name": "bad", "lat": 99, "lon": 0}, "x", {"name": "wide", "lat": 1, "lon": 1, "radius": 99999}])
    assert [p["name"] for p in out] == ["home", "wide"]
    assert out[0]["radius"] == s.DEFAULT_RADIUS_M and out[1]["radius"] == s.DEFAULT_RADIUS_M


def test_nearest_place_and_activity():
    assert s.nearest_place(38.7002, -9.1001, [HOME, SCHOOL]) == "home"
    assert s.nearest_place(38.7100, -9.1200, [HOME, SCHOOL]) == "school"
    assert s.nearest_place(39.0, -9.0, [HOME, SCHOOL]) == ""
    assert [s.activity(v) for v in (0.1, 1.3, 3.0, 12.0)] == ["still", "walking", "running", "vehicle"]
    assert s.activity(None, "walking") == "walking"


def test_sample_keeps_only_sane_values():
    c = s.clean_sample({"lat": 38.7, "lon": -9.1, "speed": 999, "batt": 54, "net": "WIFI", "steps": "1200", "x": 1}, now=5)
    assert c == {"ts": 5, "lat": 38.7, "lon": -9.1, "batt": 54, "steps": 1200, "net": "wifi"}
    assert "lat" not in s.clean_sample({"lat": 200, "lon": 0, "batt": 10})


def test_leaving_home_by_bus_makes_events():
    latest, ev = s.update({}, s.clean_sample({"lat": 38.7001, "lon": -9.1, "speed": 0}, now=100), [HOME, SCHOOL])
    assert latest["place"] == "home" and ev == [("place_enter", "home", "")]
    latest, ev = s.update(latest, s.clean_sample({"lat": 38.705, "lon": -9.11, "speed": 9}, now=200), [HOME, SCHOOL])
    assert ev == [("place_leave", "home", ""), ("trip_start", "home", "")]
    latest, ev = s.update(latest, s.clean_sample({"lat": 38.7100, "lon": -9.1200, "speed": 0.1}, now=900), [HOME, SCHOOL])
    assert ev == [("place_enter", "school", ""), ("trip_end", "school", "")]
    assert "At school" in s.describe(latest, now=950)


def test_battery_only_sample_keeps_position():
    latest, _ = s.update({}, s.clean_sample({"lat": 38.7001, "lon": -9.1}, now=100), [HOME])
    latest, ev = s.update(latest, s.clean_sample({"batt": 40, "chg": True}, now=400), [HOME])
    assert ev == [] and latest["place"] == "home" and latest["batt"] == 40
    assert "battery 40 % charging" in s.describe(latest, now=460)
    assert s.describe({}) == "I have no position from the phone yet."


def test_watch_heart_rate_is_kept_when_sane():
    c = s.clean_sample({"hr": 62, "batt": 80}, now=1)
    assert c["hr"] == 62 and c["batt"] == 80
    assert "hr" not in s.clean_sample({"hr": 400}, now=1)
