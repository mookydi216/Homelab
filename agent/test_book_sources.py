from collections import OrderedDict

import book_sources as bs


def _rows(*titles):
    return lambda: [{"title": t} for t in titles]


def test_matches_title_volume_and_language():
    assert bs.matches({"title": "Project Hail Mary - Andy Weir"}, "Project Hail Mary", "Andy Weir")
    assert not bs.matches({"title": "Bobiverse Book 2"}, "Bobiverse Book 1")
    assert not bs.matches({"title": "El Marciano (Español)"}, "The Martian")
    assert not bs.matches({"title": "Other Thing"}, "Project Hail Mary")


def test_chain_falls_through_and_remembers_failures():
    bs.forget_failures()
    boom = lambda: (_ for _ in ()).throw(RuntimeError("down"))  # noqa: E731
    steps = OrderedDict(abb=boom, prowlarr_audio=_rows("Something else"), librivox=_rows("Pride and Prejudice"))
    r = bs.resolve("Pride and Prejudice", "", "audiobook", steps)
    assert r["ok"] and r["source"] == "librivox" and [t["name"] for t in r["tried"]] == ["abb", "prowlarr_audio", "librivox"]
    again = bs.resolve("Pride and Prejudice", "", "audiobook", steps)
    assert "skipped" in again["tried"][0]["why"]            # abb failed: skipped for a day
    assert not bs.resolve("Nothing Like This", "", "audiobook", steps)["ok"]
