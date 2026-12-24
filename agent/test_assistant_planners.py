import assistant_planners as p


def test_season_rank_prefers_liked_genres_and_skips_followed():
    shows = [{"title": "A", "genres": ["Isekai"], "studios": [], "score": 70}, {"title": "B", "genres": ["Sports"], "studios": ["X"], "score": 80},
             {"title": "C", "genres": ["Isekai"], "studios": [], "score": 90, "followed": True}]
    r = p.season_rank(shows, {"Isekai": 3}, {"X": 1})
    assert [x["title"] for x in r] == ["A", "B"] and r[0]["because"] == "Because you like Isekai"


def test_translate_plan_and_handoff():
    assert p.translate_plan([], True)["ask"] is None
    t = p.translate_plan([{"series": "S", "chapter": "1"}] * 3, pc_free=False)
    assert t["ask"].startswith("Translate 3 chapters of S") and not t["run_now"]
    pts = [{"p": 0, "t": 0.0}, {"p": 10, "t": 100.0}, {"p": 20, "t": 220.0}]
    assert p.handoff_position(pts, seconds=150) == {"paragraph": 10, "seconds": 100.0}
    assert p.handoff_position(pts, paragraph=20) == {"paragraph": 20, "seconds": 220.0}
    assert p.handoff_position([], seconds=1) is None


def test_games_digest_search_and_travel():
    cat = [{"title": "Golden Sun", "platform": "GBA", "genres": ["rpg"]}, {"title": "Tetris", "platform": "GB", "genres": ["puzzle"]},
           {"title": "Pokemon Emerald", "platform": "GBA", "genres": ["rpg"]}]
    g = p.game_suggestions({"Pokemon Emerald": 30.0}, cat, owned=set(), disliked=set())
    assert [x["title"] for x in g] == ["Golden Sun"] and g[0]["why"] == "you played 30 h of Pokemon Emerald"
    assert "Finished: Dune." in p.weekly_digest([{"kind": "finished", "subject": "Dune"}], ["Frieren"], [])
    assert p.weekly_digest([], [], []).startswith("A quiet week")
    m = p.merge_search({"manga": [{"title": "Slime"}], "series": [{"title": "Slime Anime"}], "book": []}, "slime")
    assert [x["kind"] for x in m] == ["manga", "series"] or [x["kind"] for x in m] == ["series", "manga"]
    assert m[0]["kind"] == "manga"        # exact title match wins
    assert p.merge_search({}, "what is playing?")[-1]["kind"] == "answer"
    t = p.travel_pack(8 * 2**30, 3, [{"kind": "ep", "title": "a", "bytes": 2 * 2**30, "priority": 1}, {"kind": "ep", "title": "b", "bytes": 2 * 2**30, "priority": 2}])
    assert len(t["items"]) == 1 and t["skipped"] == 1


def test_behaviour_page_and_rule_intent():
    import assistant_ask as aa
    b = p.behaviour({"autonomy": {"media": "auto", "security": "off"}, "quiet_hours": [1, 7], "auto_threshold": 0.7}, [{"text": "I only watch anime in English dub", "enabled": True}], [])
    titles = [s["title"] for s in b["sections"]]
    assert titles == ["What it may do", "Limits", "Your rules", "What it remembers", "Always true"]
    assert "Films and series: does safe things by itself (you can undo)" in b["sections"][0]["lines"]
    assert "Security: never" in b["sections"][0]["lines"] and "I only watch anime in English dub" in b["sections"][2]["lines"]
    assert aa.intent("I only watch anime in English dub") == ("rule", "I only watch anime in English dub")
    assert aa.intent("never suggest horror")[0] == "rule" and aa.intent("always use the dub")[0] == "rule"
    assert aa.intent("I only slept 4 hours")[0] != "rule"


def test_live_manual_lists_services_apps_and_disks():
    md = p.homelab_manual([{"n": "jellyfin", "s": "Up 3 days"}, {"n": "adguard", "st": "running"}], {"phone": [143, "3.51"]}, "2.4.46", [{"n": "sdb", "size": "2 TB"}], "2026-12-02 22:00")
    assert md.startswith("# Homelab manual (generated 2026-12-02 22:00)") and "- **adguard** - running" in md and "- **jellyfin** - Up 3 days" in md
    assert "- phone: 3.51" in md and "- sdb: 2 TB" in md


def test_home_line_changes_with_the_day():
    assert p.home_line(8)["greeting"] == "Good morning" and p.home_line(8)["line"] == "All quiet"
    h = p.home_line(19, new_episodes=2, new_chapters=1, next_event="Math test Thu", finishing=3)
    assert h["greeting"] == "Good evening" and h["full"] == "Good evening · 2 new episodes · 1 new chapter · 3 downloads finishing · Math test Thu"
    assert p.home_line(2)["greeting"] == "Good night" and p.home_line(14, new_episodes=1)["line"] == "1 new episode"
