import assistant_media_rules as r

NOW = 1_000_000.0


def ep(series, season, n, pct, ago=3600, **k):
    return {"series": series, "season": season, "episode": n, "played_pct": pct, "last_played": NOW - ago, "has_file": True, **k}


def test_finished_season_needs_every_episode_watched_recently():
    done = [ep("A", 1, 1, 100), ep("A", 1, 2, 95)]
    assert [c["key"] for c in r.finished_seasons(done, NOW)] == ["season_done:A:1"]
    assert r.finished_seasons([ep("A", 1, 1, 100), ep("A", 1, 2, 50)], NOW) == []
    assert r.finished_seasons([ep("A", 1, 1, 100, ago=10 * 86400), ep("A", 1, 2, 100, ago=10 * 86400)], NOW) == []
    card = r.finished_seasons(done, NOW)[0]
    assert len(card["actions"]) == 3
    assert {a["id"] for a in card["actions"]} == {"next_season", "similar", "free_space"}
    assert card["season"] == 1 and card["series"] == "A"


def test_dub_waiting_and_new_dubs():
    eps = [ep("B", 1, 1, 0, dub_followed=True, dub=False, score=0), ep("B", 1, 2, 0, dub_followed=True, dub=True, score=100),
           ep("C", 1, 1, 0, dub_followed=False, dub=False, score=0)]
    w = r.dub_waiting(eps)
    assert w == [{"series": "B", "episodes": [1], "text": "B: 1 episode waiting for an English dub"}]
    after = [dict(eps[0], dub=True), eps[1], eps[2]]
    assert r.new_dubs(eps, after) == ["English dub of B ep 1 is here"]
