import series_sources as ss


def test_variants():
    v = ss.name_variants("Re:Zero (2016)", 2, ["Re:Zero kara Hajimeru Isekai Seikatsu"])
    assert "Re Zero S02" in v and "Re Zero 2nd Season" in v and any("Hajimeru" in x for x in v)
    assert ss.name_variants("Frieren", 1) == ["Frieren"]


def test_resolve_tries_names_and_dub_rule():
    calls = []

    def search(n):
        calls.append(n)
        return [{"title": "Show 2nd Season 1080p", "seeders": 5}] if "2nd" in n else []
    r = ss.resolve(["Show S02", "Show 2nd Season"], search)
    assert r["ok"] and r["source"] == "Show 2nd Season" and calls == ["Show S02", "Show 2nd Season"]
    assert not ss.resolve(["x"], lambda n: [{"title": "dead", "seeders": 0}])["ok"]
    assert ss.resolve(["x"], lambda n: [{"title": "usenet", "seeders": None}])["ok"]
    assert not ss.resolve(["Show 2nd Season"], search, dub=True)["ok"]               # no dub release -> not a match
    assert ss.resolve(["x"], lambda n: [{"title": "Show Dual-Audio", "seeders": 2}], dub=True)["ok"]
