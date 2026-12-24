import assistant_trip as t

NOW = 1_000_000.0


def ch(iid, n, mtime=NOW - 100 * 86400, size=1000, lang="en"):
    return {"iid": iid, "chapter": str(n), "name": f"Ch {n}.cbz", "size": size, "mtime": mtime, "lang": lang}


def series(title, items, **kw):
    return {"title": title, "mid": kw.pop("mid", title), "items": items, **kw}


def test_continue_next_chapters_after_the_last_read_one():
    s = series("A", [ch("a1", 1), ch("a2", 2), ch("a3", 3), ch("a4", 4), ch("a5", 5), ch("a6", 6)], following=True)
    state = {"pos": {"a2": {"f": 1.0, "at": 5}}, "prefs": {"read": {"a1": True}}}
    got = t.pick([s], state, now=NOW)
    assert [g["iid"] for g in got] == ["a3", "a4", "a5", "a6"]       # 4 per series, none before the last read one
    assert all(g["why"].startswith("next") for g in got)


def test_new_chapters_liked_and_exclusions():
    reading = series("B", [ch("b1", 1), ch("b2", 2, mtime=NOW - 3600)], following=True, status="reading")
    liked = series("C", [ch(f"c{i}", i) for i in range(1, 6)], status="liked")
    archived = series("D", [ch("d1", 1)], status="read")
    hated = series("E", [ch("e1", 1, mtime=NOW - 60)], following=True)
    french = series("F", [ch("f1", 1, mtime=NOW - 60, lang="fr")], following=True)
    got = t.pick([reading, liked, archived, hated, french], {}, now=NOW,
                 disliked=lambda s: s["title"] == "E")
    assert [g["iid"] for g in got] == ["b2", "c1", "c2", "c3"]
    assert got[0]["why"] == "new chapter" and got[1]["why"] == "you liked this series"


def test_caps_have_and_finished():
    s = series("G", [ch(f"g{i}", i, size=40 * 2**20) for i in range(1, 8)], following=True)
    state = {"pos": {"g1": {"f": 1.0, "at": 1}}}
    got = t.pick([s], state, n=12, max_bytes=100 * 2**20, have={"g2"}, now=NOW)
    assert [g["iid"] for g in got] == ["g3", "g4"]                    # g2 is on the phone, 100 MB cap = 2 chapters
    assert t.stale_trip_copies({"prefs": {"read": {"x": True}}, "pos": {"y": {"f": 0.5}, "z": {"f": 0.99}}}, ["x", "y", "z", "w"]) == ["x", "z"]
