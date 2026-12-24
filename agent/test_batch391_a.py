"""python test_batch391_a.py - quotes, lyrics, dictionary, AniList, page search, uptime, tamper alarm, file versions (offline, throw-away folder)"""
import io, json, os, tempfile, time, zipfile
from pathlib import Path
from PIL import Image
D = Path(tempfile.mkdtemp(prefix="b391a-"))
import anilist, canary, dictionary, file_versions as fv, lyrics, manga_text as mt, quotes, uptime
quotes.STATE, lyrics.DIR, anilist.STATE, dictionary.DB = D / "q.json", D / "ly", D / "an.json", D / "d.db"
mt.STATE, mt.DB, uptime.DB, canary.STATE, fv.BOX = D / "mt.json", D / "mt.db", D / "up.db", D / "c.json", D / "ver"


def raises(kind, fn, *a, **k):
    try: fn(*a, **k)
    except kind: return True
    raise SystemExit(f"{fn.__name__}{a} did not raise")


def test_quotes():
    a = quotes.add("  A  line\n of text ", "Dune", "i1", 5, qid="a" * 12); assert a["text"] == "A line of text"
    assert quotes.add("A line of text", "Dune", "i1", 5, qid="a" * 12)["id"] == a["id"] and len(quotes.listing()) == 1
    quotes.note(a["id"], "good"); assert quotes.listing("dune GOOD") and not quotes.listing("xyz") and not quotes.listing(iid="i2")
    assert quotes.export() == "# Dune\n\n> A line of text\n\ngood\n\n"; raises(ValueError, quotes.add, " "); raises(KeyError, quotes.drop, "zz"); quotes.drop(a["id"]); assert not quotes.listing()


def test_dictionary():
    f = {"data.noun": "00000001 04 n 02 stop 0 halt 0 000 | the act of stopping; \"a stop at the shop\"\n00000002 04 n 01 mouse 0 000 | a small rodent\n", "data.verb": "00000003 30 v 01 stop 0 000 | to halt\n",
         "data.adj": "00000004 00 s 01 stopped(p) 0 000 | blocked\n", "noun.exc": "mice mouse\n", "index.sense": "stop%2:38:00:: 00000003 1 9\n"}
    assert dictionary.build(f, dictionary.DB) == 4
    r = dictionary.lookup("Stopped,"); assert r["word"] == "stopped" and [x["of"] for x in r["rows"]] == ["", "stop", "stop"] and r["rows"][1]["kind"] == "verb", r
    assert r["rows"][2]["example"] == "a stop at the shop" and r["rows"][2]["same"] == "halt" and dictionary.lookup("mice")["word"] == "mouse" and not dictionary.lookup("qq")["rows"]


def test_lyrics():
    assert lyrics.parse("[ti:x]\n[00:02.50][00:10.00]Hi\n[00:01.00]\n") == [{"t": 1000, "x": ""}, {"t": 2500, "x": "Hi"}, {"t": 10000, "x": "Hi"}]
    assert lyrics.names("01 - Get Lucky (Official Video)", "Daft Punk") == ("Get Lucky", "Daft Punk") and lyrics.names("A - B", "") == ("B", "A")
    rows = [{"trackName": "Song", "artistName": "X", "duration": 300, "syncedLyrics": "[00:01.00]live"}, {"trackName": "Song", "artistName": "X", "duration": 201, "syncedLyrics": "[00:01.00]right"}]
    n = []
    get = lambda p: n.append(p) or rows
    assert lyrics.find(None, "Song", "X", 200, get)["lines"][0]["x"] == "right" and lyrics.find(None, "Song", "X", 200, get)["lines"] and len(n) == 1
    assert not lyrics.find(None, "Other", "X", 200, get)["lines"]; s = D / "s.mp3"; s.with_suffix(".lrc").write_text("[00:01.00]mine"); assert lyrics.find(s, "Song", "X")["from"] == "file"


def test_anilist_only_goes_up():
    sent = []
    def get(q, v, token=""):
        if "search" in v or "s" in v and "t" in v: return {"Page": {"media": [{"id": 7, "format": "NOVEL", "title": {"romaji": "Abc"}, "synonyms": []}, {"id": 9, "format": "MANGA", "title": {"romaji": "ABC!"}, "synonyms": []}] if v["s"] == "Abc" else []}}
        if "p" in v: sent.append(v); return {}
        return {"Media": {"chapters": 12, "episodes": None, "mediaListEntry": {"progress": 5, "status": "PAUSED"}}}
    r = lambda n, name="Abc": [{"key": "m:" + name, "kind": "MANGA", "names": [name], "n": n}]
    assert anilist.push(r(6), get)["line"] == "off"; anilist._change(lambda d: d.update(token="t" * 50))
    anilist.push(r(3), get); assert sent == []                       # AniList already says 5
    anilist.push(r(6), get); assert sent[-1] == {"i": 9, "p": 6, "s": "CURRENT"}; anilist.push(r(6), get); assert len(sent) == 1
    anilist.push(r(99), get); assert sent[-1]["p"] == 12 and sent[-1]["s"] == "COMPLETED"; anilist.push(r(4), get); assert len(sent) == 2
    assert "1 not found" in anilist.push(r(1, "Zzz"), get)["line"]; assert "t" * 50 not in json.dumps(anilist.page())
    raises(ValueError, anilist.set_client, "abc")


def test_page_search():
    root = D / "manga"; (root / "A b").mkdir(parents=True); (root / "Zed").mkdir()
    b = io.BytesIO(); Image.new("RGB", (40, 60)).save(b, "PNG")
    for p in ("A b/Ch 1.cbz", "Zed/Ch 2.cbz"):
        with zipfile.ZipFile(root / p, "w") as z: [z.writestr(n, b.getvalue()) for n in ("10.png", "2.png", "x.txt")]
    assert [f.name for f in mt.todo(root, ["Zed"])] == ["Ch 2.cbz", "Ch 1.cbz"]
    f = root / "Zed/Ch 2.cbz"; mt.keep(root, f, [["nothing"], ["THE DIGITAL LIT-", "ERACY of you"]], mt.stamp(f))
    r = mt.search("digital literacy"); assert r and r[0]["page"] == 2 and r[0]["series"] == "Zed", r
    assert mt.search("digital banana you")[0]["page"] == 2 and not mt.search("banana") and not mt.search("") and not mt.search('"') and len(mt.todo(root, [])) == 1
    assert mt.picture(root, "Zed/Ch 2.cbz", 1)[:2] == b"\xff\xd8"; raises(KeyError, mt.picture, root, "../q.json", 0); raises(KeyError, mt.picture, root, "Zed/Ch 2.cbz", 9)
    f.write_bytes(f.read_bytes() + b"\0" * 5); assert len(mt.todo(root, [])) == 2
    w = D / "w.py"; w.write_text("import sys,json\nfor l in sys.stdin:\n print(json.dumps({'pages':[['hello there']]}),flush=True)\n")
    import sys; mt.PY, mt.HERE = Path(sys.executable), D; (D / "manga_text_worker.py").write_text(w.read_text())
    assert mt.run(root, [], 0, lambda hand: "" if hand else "night")["line"] == "night"; assert mt.run(root, [], 5, lambda hand: "")["done"] == 2 and len(mt.search("hello there")) == 2
    (D / "manga_text_worker.py").write_text("import sys\nsys.exit(1)"); f.write_bytes(f.read_bytes() + b"1"); assert mt.run(root, [], 5, lambda h: "")["done"] == 1 and not mt._now["busy"]


def test_uptime():
    t = 1_800_000_000
    for i, s in enumerate(["up"] * 60 + ["down"] * 20 + ["paused"] * 30 + ["up"] * 20): uptime.note({"x": s, "y": "up"}, t + i * 60)
    end = t + 129 * 60; r = {x["name"]: x for x in uptime.listing(30, end)["rows"]}
    assert r["y"]["pct"] == 100 and "never down" in r["y"]["line"] and 79 < r["x"]["pct"] < 81 and "down 1x, 20 min" in r["x"]["line"] and "paused 30 min" in r["x"]["line"], r
    uptime.note({"x": "up"}, end + 7200); d = uptime.detail("x", end + 7200); assert "server was off for 2 h" in d["stops"][0]["line"] and len(d["days"]) == 30, d["stops"]
    assert uptime.look(lambda: "a\trunning\tUp 2 h (unhealthy)\nb\texited\tExited\nc\tcreated\t\n", lambda: False) == {"Homelab server": "up", "Docker": "up", "a": "down", "b": "down", "Internet": "down"}


def test_tamper_alarm():
    a, b = D / "fa", D / "fb"; a.mkdir(); b.mkdir(); (b / canary.NAMES[0]).write_text("the owner's own"); canary.place([a, b])
    assert len(canary.state()["files"]) == 3 and canary.check()["bad"] == 0 and not canary.alerts()
    f = a / canary.NAMES[0]; os.utime(f, (1, 1)); assert canary.check()["bad"] == 0                # only the date
    f.write_bytes(b"encrypted"); (b / canary.NAMES[1]).unlink(); assert canary.check()["bad"] == 2 and canary.check()["bad"] == 0 and "Tamper alarm: 2" in canary.alerts()[0]["x"]
    canary.folders = lambda: [a, b]; canary.fine(); assert not canary.alerts() and canary.check()["bad"] == 0 and len(canary.state()["files"]) == 3
    import shutil; shutil.rmtree(a); assert canary.check()["bad"] == 0                                 # the whole drive is away
    canary.switch(False); assert not (b / canary.NAMES[1]).exists() and (b / canary.NAMES[0]).read_text() == "the owner's own"


def test_versions():
    fv.MIN_FREE = 0
    r = D / "docs"; (r / "build").mkdir(parents=True); f = r / "a.txt"; f.write_text("one"); (r / "film.mkv").write_text("x"); (r / "build/b.txt").write_text("x")
    assert fv.scan([r])["line"] == "1 new copies" and fv.scan([r])["line"] == "0 new copies"; f.write_text("two!"); fv.scan([r]); f.write_text("three")
    v = fv.search("a.txt")[0]; rows = fv.versions(v["id"])["rows"]; assert len(rows) == 2 and fv.content(rows[1]["id"])[1] == b"one"
    fv.restore(rows[1]["id"]); assert f.read_text() == "one" and fv.content(fv.versions(v["id"])["rows"][0]["id"])[1] == b"three"     # what was there is kept first
    fv.restore(rows[0]["id"], True); assert (r / "a (old).txt").read_text() == "two!"; f.unlink(); assert fv.versions(v["id"])["now"] == "deleted"; fv.restore(rows[0]["id"]); assert f.read_text() == "two!"
    raises(KeyError, fv.content, 999)
    n = 1_800_000_000.0; g = r / "g.md"
    for i in range(100): g.write_text(str(i)); fv.keep(g, at=n - i * 3600 * 6)
    canary.STATE = D / "c2.json"; fv.thin(n); left = fv.versions(fv.search("g.md")[0]["id"])["rows"]; assert 25 < len(left) < 40 and left[0]["title"], len(left)
    fv.thin(n + 400 * 86400); assert len(fv.versions(fv.search("g.md")[0]["id"])["rows"]) == 1 and f.read_text() == "two!"


if __name__ == "__main__":
    for k, v in list(globals().items()):
        if k.startswith("test_"): v(); print("ok", k)
