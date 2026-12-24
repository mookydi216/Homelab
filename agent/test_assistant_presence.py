import time

import assistant_presence as ap

NOON = time.mktime((2026, 12, 2, 12, 0, 0, 0, 0, -1))
NIGHT = time.mktime((2026, 12, 2, 3, 0, 0, 0, 0, -1))


def sig(**k):
    return {"enabled": True, "quiet": [1, 7], **k}


def test_states():
    assert ap.decide(sig(playing=True), NOON)["state"] == "using"
    assert ap.decide(sig(sensors={"fix_ts": NOON - 60, "place": "school", "activity": "still"}), NOON)["state"] == "away"
    assert ap.decide(sig(sensors={"fix_ts": NOON - 60, "place": "", "activity": "still"}), NOON)["why"] == "out and about"
    assert ap.decide(sig(sensors={"fix_ts": NOON - 60, "place": "home", "activity": "vehicle"}), NOON)["why"] == "on a trip"
    assert ap.decide(sig(sensors={"fix_ts": NOON - 60, "place": "home", "activity": "still"}), NOON)["state"] == "home_idle"
    assert ap.decide(sig(), NIGHT)["state"] == "asleep"
    assert ap.decide(sig(ha_person="not_home"), NOON)["state"] == "away"


def test_stale_position_is_ignored_and_override_wins():
    old = {"fix_ts": NOON - 3 * 3600, "place": "school"}
    assert ap.decide(sig(sensors=old), NOON)["state"] == "home_idle"
    assert ap.decide(sig(playing=True, override_until=NOON + 60), NOON)["state"] == "away"
    assert ap.decide(sig(playing=True, enabled=False), NOON)["state"] == "away"


def test_heavy_wait_follows_provider_and_fails_open():
    ap.set_provider(lambda: sig(playing=True))
    assert ap.heavy_wait() is True
    ap.set_provider(lambda: 1 / 0)
    assert ap.heavy_wait() is False
    ap.set_provider(None)


def test_quiet_hours_over_midnight():
    at = time.mktime((2026, 12, 6, 2, 0, 0, 0, 0, -1))
    assert ap.decide({"quiet": [23, 7]}, at)["state"] == "asleep"
