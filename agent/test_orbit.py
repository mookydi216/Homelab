import datetime as dt

import routes_orbit as ro


def test_upcoming_groups_by_day():
    today = dt.date(2026, 12, 7)

    def fetch(name, a, b):
        if name == "sonarr":
            return [{"kind": "episode", "title": "Show", "sub": "S01E02", "at": "2026-12-08"},
                    {"kind": "episode", "title": "Old", "sub": "", "at": "2026-12-01"}]
        return [{"kind": "film", "title": "Film", "sub": "2026", "at": "2026-12-10"}]
    out = ro.upcoming(7, today, fetch)
    assert len(out["days"]) == 7
    assert out["days"][1]["items"][0]["title"] == "Show"
    assert out["days"][3]["items"][0]["title"] == "Film"
    assert all(i["title"] != "Old" for d in out["days"] for i in d["items"])


def test_smart_sql_kinds():
    for k in ro.SMART:
        where, args, order = ro.smart_sql(k, now=1_000_000)
        assert where.count("?") == len(args)
    try:
        ro.smart_sql("nope")
        raise AssertionError
    except ValueError:
        pass


def test_film_is_listed_on_the_release_of_this_week(monkeypatch):
    import types

    import routes_arr
    film = {"title": "Film", "year": 2026, "inCinemas": "2026-12-09T00:00:00Z", "digitalRelease": "2027-03-01T00:00:00Z"}
    monkeypatch.setattr(routes_arr, "client", lambda name: types.SimpleNamespace(
        http=types.SimpleNamespace(call=lambda path: [film] if name == "radarr" else [])))
    days = ro.upcoming(7, dt.date(2026, 12, 7))["days"]
    assert [d["date"] for d in days if d["items"]] == ["2026-12-09"]
