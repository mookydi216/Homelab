"""media_progress.py: movie / episode keys, newest-wins places and continue-watching cards."""
import time

import media_progress as mp


def main():
    now = 1_700_000_000.0

    assert mp.movie_key("  film-1 ") == "m:film-1"
    assert mp.episode_key("The Expanse", 2, 5) == "e:the-expanse:s2e5"
    assert mp.episode_key("Bad", "x", None) == "e:bad:s0e0"
    assert mp.account_name("Ada/Phone 1!") == "Ada_Phone_1_"
    assert mp.account_name("") == "_owner"
    assert mp.parse_key("m:film-1") == {"kind": "movie", "id": "film-1"}
    ep = mp.parse_key("e:the-expanse:s2e5")
    assert ep == {"kind": "episode", "series": "the expanse", "season": 2, "episode": 5}
    assert mp.title_of("m:film-1") == "film-1"
    assert mp.title_of("e:the-expanse:s2e5") == "the expanse S02E05"

    old = mp.clean_entry({"pos_s": 30, "dur_s": 100, "event": "progress"}, now=now)
    assert old["pct"] == 30.0 and old["at"] == int(now * 1000) and not old["finished"]
    fresh = mp.clean_entry({"pos_s": 95, "dur_s": 100, "event": "stop"}, old, now + 10)
    assert fresh["finished"] is True and fresh["pct"] == 95.0
    stale = mp.clean_entry({"pos_s": 1, "dur_s": 100}, fresh, now + 5)
    assert stale == fresh  # an offline device cannot wind it back
    done = mp.clean_entry({"pos_s": 100, "dur_s": 100, "finished": True}, old, now + 20)
    assert done["finished"] is True and done["pct"] == 100.0

    state = {}
    assert mp.apply(state, "m:film-1", {"pos_s": 40, "dur_s": 100, "at": 1000})
    assert not mp.apply(state, "m:film-1", {"pos_s": 10, "dur_s": 100, "at": 500})
    got = mp.apply_many(state, [
        {"key": "e:show:s1e2", "pos_s": 12, "dur_s": 40, "at": 2000},
        {"key": "m:film-2", "pos_s": 8, "dur_s": 100, "at": 3000},
        {"key": "m:film-3", "pos_s": 6, "dur_s": 100, "at": 2500},
        {"key": "", "pos_s": 1},
        "bad",
    ])
    assert got == {"applied": 3, "kept": 0, "bad": 2}
    assert not mp.apply_many(state, [{"key": "m:film-2", "pos_s": 8, "dur_s": 100, "at": 3000}])["applied"]
    assert [r["key"] for r in mp.resume(state)] == ["m:film-2", "m:film-3", "e:show:s1e2", "m:film-1"]
    assert mp.resume(state, 2)[0]["pct"] == 8.0
    assert mp.progress_line("m:film-2", state["progress"]["m:film-2"]).endswith("8%")
    assert mp.progress_line("m:film-2", {"finished": True}) == "film-2 - watched"
    s = mp.summary(state)
    assert s["total"] == 4 and s["movies"] == 3 and s["episodes"] == 1 and s["active"] == 4

    many = {"progress": {f"m:f{i}": {"at": i, "pos_s": 10, "finished": False} for i in range(1200)}}
    mp.prune(many, 100)
    assert len(many["progress"]) == 100 and "m:f1199" in many["progress"] and "m:f0" not in many["progress"]
    print("ok  media_progress keys, newest-wins, batch, resume, summary, prune")


if __name__ == "__main__":
    main()
