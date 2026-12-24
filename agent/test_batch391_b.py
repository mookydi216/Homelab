"""python test_batch391_b.py - photo clean-up, parts, phone backup, calendar, sunrise, PDF, catalogue, spare (offline, throw-away folder)"""
import datetime as dt, io, json, os, tempfile, time
from pathlib import Path
import numpy as np
from PIL import Image, ImageFilter
D = Path(tempfile.mkdtemp(prefix="b391b-"))
import app_catalogue as ac, calendar_store as cal, kicad_view as kv, parts_drawer as pd, pdf_sign as ps, peer_sync, phone_backup as pb, photo_cleanup as pc, spare_server as sp, sunrise as sr
pc.DB, pd.STATE, pb.DB, cal.STATE, cal.FOUND, sr.STATE, ac.STATE, ac.ROOT = D / "p.db", D / "pd.json", D / "ph.db", D / "cal.json", D / "found.json", D / "sun.json", D / "ac.json", D / "services"
sp.OFFER, sp.MINE = D / "offer.json", D / "spare.json"


def raises(kind, fn, *a, **k):
    try: fn(*a, **k)
    except kind as e: return str(e)
    raise SystemExit(f"{getattr(fn, '__name__', fn)}{a} did not raise")


def jpg(im): b = io.BytesIO(); im.save(b, "JPEG", quality=90); return b.getvalue()


def test_photos():
    rng = np.random.default_rng(4); pic = lambda s: Image.fromarray(np.random.default_rng(s).integers(0, 255, (30, 40, 3), dtype=np.uint8)).resize((800, 600), Image.NEAREST)
    a, other = pic(1), pic(2); near = Image.fromarray(np.clip(np.asarray(a).astype(int) + rng.integers(-9, 9, (600, 800, 3)), 0, 255).astype(np.uint8)); soft = a.filter(ImageFilter.GaussianBlur(2)); fog = other.filter(ImageFilter.GaussianBlur(45))
    imgs = {"a": (a, 0), "b": (soft, 5), "c": (near, 8), "d": (other, 10), "e": (a, 90000), "f": (fog, 200000)}; calls = []
    class Http:
        def call(self, path, body=None, method=None):
            calls.append((path, body, method)); return {"assets": {"items": [{"id": k, "originalFileName": k + ".jpg", "localDateTime": dt.datetime.fromtimestamp(1.7e9 + t).isoformat(), "exifInfo": {"fileSizeInByte": 10**6}} for k, (_, t) in imgs.items()], "nextPage": None}}
    class Im: http = Http(); asset_thumb = staticmethod(lambda i, s: (jpg(imgs[i][0]), "image/jpeg"))
    pc.scan(Im); l = pc.listing(); assert [sorted(x["id"] for x in g) for g in l["groups"]] == [["a", "b", "c"]] and l["groups"][0][0]["best"] and l["groups"][0][0]["id"] != "b", l
    assert [b["id"] for b in l["blurry"]] == ["f"], l["blurry"]
    raises(ValueError, pc.remove, Im, ["a", "b", "c"]); raises(ValueError, pc.remove, Im, ["zz"]); raises(ValueError, pc.remove, Im, [])
    pc.remove(Im, ["b"]); assert calls[-1] == ("/assets", {"ids": ["b"], "force": False}, "DELETE"); pc.leave(["f"]); l = pc.listing(); assert not l["blurry"] and l["photos"] == 5
    imgs.pop("c"); imgs.pop("b"); pc.scan(Im); assert not pc.listing()["groups"]


def test_parts():
    pd.STATE.write_text(json.dumps([{"id": "o", "name": "old", "qty": 2, "location": "L", "package": "0805", "value": "1k"}])); assert pd.listing()[0]["line"] == "2 pieces · L · 0805 · 1k"; pd.STATE.unlink()
    for x in (("4k7", "4.7k"), ("4700", "4.7k"), ("100nF", "0.1uF"), ("100n", "100n/16V"), ("1uF 10V", "1u"), ("10 kΩ", "10K"), ("XIAO nRF52840", "xiao-nrf52840")): assert pd.norm(x[0]) == pd.norm(x[1]), (x, pd.norm(x[0]), pd.norm(x[1]))
    assert pd.norm("10k") != pd.norm("10") and pd.norm("1M") != pd.norm("1m") and pd.size("Capacitor_SMD:C_0402_1005Metric") == "0402" and pd.size("SOT-23-5_x") == "sot235" and pd.size("R_0603") == "0603"
    pd.add("100n", 50, "Box A", "0402", "c1525"); assert "now 60" in pd.add("0.1uF", "10", "", "C_0402_1005Metric")["message"]; pd.add("10k", 3, "Box B", "0603")
    bom = kv.read_bom('"Refs","Value","Footprint","Qty","DNP","LCSC"\n"C1,C2","100n","X:C_0402_1005Metric","2","",""\n"R1","10k","X:R_0402","1","",""\n"R2","10k","X:R_0603_1608Metric","2","",""\n"J1","USB","X:J","1","DNP",""\n'); assert len(bom) == 3
    m = {r["refs"]: r for r in pd.missing(bom, 2)}; assert m["C1,C2"]["ok"] and m["R1"]["have"] == 0 and m["R2"]["title"] == "1 missing: 10k", m
    pd.use(bom, 1); assert [r["qty"] for r in pd.listing("box")] == [58, 1]; i = pd.listing("10k")[0]["id"]; pd.change(i, "qty", "+5"); pd.change(i, "qty", "-2"); pd.change(i, "place", "C"); assert pd.listing("10k")[0]["line"].startswith("4 pieces · C"); raises(ValueError, pd.change, i, "qty", "x"); raises(KeyError, pd.change, "no", "qty", "1")
    assert "2 parts" in pd.read_list("LCSC Part Number,Manufacture Part Number,Package,Order Qty.\nC25804,0603WAF1002T5E,0603,100\nC1525,CL05B104,0402,40\n")["message"] and next(r for r in pd.rows() if r["lcsc"] == "C1525")["qty"] == 98


def test_phone_backup():
    m = [{"num": "+351 912 345 678", "at": 1000, "out": False, "body": "Olá 100% sure"}, {"num": "912345678", "at": 2000, "out": True, "body": "ok"}, {"num": "Vodafone", "at": 1500, "body": "code 1"}]
    assert pb.put("p1", m, [{"num": "912345678", "at": 3000, "kind": 3, "secs": 0}]) == {"sms": 3, "calls": 1} and pb.put("p2", m, [])["sms"] == 0 and pb.marks("p1") == {"sms": 2000, "call": 3000} and pb.marks("new") == {"sms": 0, "call": 0}
    card = "BEGIN:VCARD\r\nFN:Ana\r\nEND:VCARD"; P = [{"uid": "u1", "name": "Ana", "nums": ["+351912345678"], "card": card}, {"uid": "u2", "name": "Rui", "nums": [], "card": card.replace("Ana", "Rui")}]
    assert pb.people_put("p1", P, True) == {"new": 2, "changed": 0, "gone": 0} and pb.talks()[0]["name"] == "Ana" and pb.talk("912345678")["rows"][0]["title"] == "ok" and "missed" in pb.calls()[0]["line"]
    assert len(pb.search("olá sure")) == 1 and not pb.search("")
    assert pb.people_put("p1", P[:1], True)["gone"] == 1 and pb.people_put("p1", [], True)["gone"] == 0 and pb.people("rui")[0]["gone"] and "Rui" not in pb.cards() and "Rui" in pb.cards(["u2"])
    pb.people_put("p2", [{"uid": "u9", "name": "Ana B", "nums": ["912345678"], "card": card}], True); assert pb.cards(dev="p2") == "" and "Ana" in pb.cards(dev="p3"); assert oct(pb.DB.stat().st_mode)[-3:] == "600"


def test_calendar():
    e = cal.put({"title": " Dentist ", "start": "2027-03-12T14:30", "end": "2027-03-12T15:00", "remind": 60}); assert cal.sync([], 0)["events"][0]["title"] == "Dentist"
    r = cal.sync([{**e, "title": "old", "at": 5}], 0); assert r["events"][0]["title"] == "Dentist" and r["rev"] == 1
    time.sleep(.005); r = cal.sync([{**e, "title": "new", "at": e["at"] + 1}, {"id": "x", "title": "", "start": "2027-01-01"}], 1); assert r["events"][0]["title"] in ("new", "Dentist") and r["refused"][0]["id"] == "x"
    for bad in ({"title": "a", "start": "soon"}, {"title": "a", "start": "2027-03-12T10:00", "end": "2027-03-12T09:00"}, {"title": "a", "start": "2027-03-12", "repeat": "often"}): raises(ValueError, cal.put, bad)
    ev = lambda **k: cal.clean({"title": "t", **k}); days = lambda e, a, b: [x["day"] for x in cal.between(dt.date.fromisoformat(a), dt.date.fromisoformat(b), [e])]
    assert days(ev(start="2026-01-31", all_day=True, repeat="month"), "2026-02-01", "2026-05-31") == ["2026-03-31", "2026-05-31"]
    assert days(ev(start="2020-02-29", all_day=True, repeat="year"), "2026-01-01", "2028-12-31") == ["2028-02-29"] and days(ev(start="2026-01-05T09:00", repeat="week", until="2026-01-19", skip=["2026-01-12"]), "2026-01-01", "2026-03-01") == ["2026-01-05", "2026-01-19"]
    assert days(ev(start="2026-01-01", end="2026-01-03", all_day=True), "2026-01-03", "2026-01-09") == ["2026-01-01"] and days(ev(start="2010-01-01T08:00", repeat="day"), "2026-06-01", "2026-06-02") == ["2026-06-01", "2026-06-02"]
    cal.put({"title": "Aula; de, ção " + "á" * 60, "start": "2027-04-01", "end": "2027-04-02", "all_day": True, "repeat": "year", "until": "2030-04-01", "skip": ["2028-04-01"], "note": "a\nb"})
    before = cal.sync([], 0)["events"]; text = cal.ics(); assert all(len(x.encode()) <= 75 for x in text.split("\r\n")); cal.STATE = D / "cal2.json"; assert "2 events" in cal.read_ics(text)["message"]
    strip = lambda l: sorted(json.dumps({k: v for k, v in x.items() if k not in ("at", "rev")}, sort_keys=True) for x in l); assert strip(cal.sync([], 0)["events"]) == strip(before)
    g = "BEGIN:VEVENT\nUID:z\nDTSTART:20270701T100000Z\nDTEND:20270701T110000Z\nRRULE:FREQ=WEEKLY;INTERVAL=2\nSUMMARY:Two\nEND:VEVENT\n"; assert "1 repeat" in cal.read_ics(g)["message"]; cal.read_ics(g); assert len(cal.sync([], 0)["events"]) == 3; raises(ValueError, cal.read_ics, "x")
    cal.FOUND.write_text(json.dumps([{"id": "f", "date": "2099-01-01", "text": "Test  maths", "why": "x", "source": "note"}])); cal.take("f"); assert not cal.found() and any(x.get("title") == "Test maths" for x in cal.sync([], 0)["events"]); raises(KeyError, cal.remove, "nope")
    doc = {"activeId": "a", "calendars": [{"id": "a", "slots": [{"s": "08:00", "e": "09:00"}, {"s": "09:00", "e": "10:00"}], "days": [[{"n": "Math", "c": "#fff"}, {"n": "Math", "c": "#fff"}]] + [[None, None]] * 6}]}
    assert cal.week_sync(doc, {"a|0|0": 5}, 100)["at"] == 100 and cal.week_sync({"calendars": []}, {}, 50)["doc"] == doc and cal.lessons(0) == [{"name": "Math", "start": "08:00", "end": "10:00", "place": "", "color": "#fff"}] and cal.lessons(1) == []; raises(ValueError, cal.week_sync, {"x": 1}, {}, 200)


def test_sunrise():
    k = {"l1": "Bed", "l2": "Desk"}; raises(ValueError, sr.save, True, "07:00", "mon", 20, "Lampe", True, k); raises(ValueError, sr.save, True, "7h", "", 20, "", True, k); raises(ValueError, sr.save, True, "07:00", "", 20, "", True, {})
    sr.save(True, "07:00", "mon fri", 20, "bed", True, k); s = sr.state(); assert s["lamps"] == ["l1"]
    sat = dt.datetime(2026, 12, 19, 12).timestamp(); assert dt.datetime.fromtimestamp(sr.next_wake(sat, s)) == dt.datetime(2026, 12, 21, 7); sr.phone_alarm(int(sat + 3600) * 1000); assert sr.next_wake(sat, sr.state()) == sat + 3600
    v = [sr.look(i / 20)[0] for i in range(21)]; assert v == sorted(v) and v[0] == 1 and v[-1] == 100 and sr.look(0)[1] == "#ff2800"
    class Home:
        def __init__(s): s.sets, s.off = [], False
        def list(s): return {"devices": [{"id": "l1", "state": {"on": not s.off}}, {"id": "l2", "state": {}}]}
        def set(s, d, bri=None, color=None): s.sets.append((d, bri))
    c = [1000.0]; h = Home(); st = {**s, "minutes": 10, "top": 100}; step = lambda n: c.__setitem__(0, c[0] + n)
    sr.shine(h, 1600, st, step, lambda: c[0]); assert h.sets[-1] == ("l1", 100) and {d for d, _ in h.sets} == {"l1"} and c[0] >= 1600 and not sr._run["at"]
    c[0] = 1000.0; h = Home()
    def off(n): step(n); h.off = c[0] > 1100
    sr.shine(h, 1600, st, off, lambda: c[0]); assert len(h.sets) < 10                     # the owner switched the lamp off


def test_pdf():
    import pypdfium2 as pdfium
    for turn in (0, 90, 180, 270):
        d = pdfium.PdfDocument.new(); p = d.new_page(400, 600); p.set_rotation(turn); b = io.BytesIO(); d.save(b)
        out = ps.stamp(b.getvalue(), [{"page": 0, "kind": "text", "x": .1, "y": .1, "size": .03, "text": "João ção\nsecond"}, {"page": 0, "kind": "ink", "lines": [[[.6, .8], [.9, .8]], [[.6, .9]]], "width": .01}, {"page": 0, "kind": "tick", "x": .8, "y": .1, "size": .03}])
        a = np.asarray(Image.open(io.BytesIO(ps.picture(out, 0, 800))).convert("L")) < 128; H, W = a.shape; box = lambda y0, y1, x0, x1: a[int(y0 * H):int(y1 * H), int(x0 * W):int(x1 * W)].sum()
        assert box(.1, .2, .1, .5) > 200 and box(.78, .82, .6, .9) > 1000 and box(.09, .14, .78, .9) > 30 and box(.3, .7, 0, 1) == 0, (turn, box(.1, .2, .1, .5), box(.78, .82, .6, .9), box(.3, .7, 0, 1))
        assert "João ção" in pdfium.PdfDocument(out)[0].get_textpage().get_text_range()
    raises(ValueError, ps.stamp, b.getvalue(), []); raises(ValueError, ps.stamp, b"no", [{}]); raises(ValueError, ps.stamp, b.getvalue(), [{"page": 4, "kind": "tick", "x": 0, "y": 0}]); raises(ValueError, ps.stamp, b.getvalue(), [{"page": 0, "kind": "ink", "lines": [[[9, 9], [1, 1]]]}]); assert len(ps.info(b.getvalue())["pages"]) == 1


def test_catalogue():
    import subprocess
    for k in ac.APPS:
        f = D / f"{k}.yml"; f.write_text(ac.compose(k, 18800, "pw")); r = subprocess.run(["docker", "compose", "-f", str(f), "config", "--format", "json"], capture_output=True, text=True); assert r.returncode == 0, (k, r.stderr)
        s = json.loads(r.stdout)["services"][k]; assert s["ports"][0]["host_ip"] == "127.0.0.1" and s["container_name"] == "app-" + k
    a = ac.APPS["mealie"]; assert ac.room(a, 4000, 100) == "" and "memory" in ac.room(a, 900, 100) and "space" in ac.room(a, 4000, 5); raises(KeyError, ac.install, "nope"); raises(ValueError, ac.switch, "mealie", "remove"); ac.running = lambda: {}; assert len(ac.listing()["more"]) == len(ac.APPS)


def test_spare():
    import fleet_export
    pin = sp.offer(); assert sp.accepts(pin, "old pc") and not sp.accepts("x") and not sp.accepts("") and "old pc" in sp.page()["role"]; sp.close(); assert not sp.accepts(pin); sp.offer(); sp.close()
    main = D / "main"; (main / "cloud/a").mkdir(parents=True); (main / "cloud/a/f.txt").write_text("v1"); (main / "config.toml").write_text("x=1"); up = [True]
    class Peer:
        def info(s):
            if not up[0]: raise peer_sync.PeerError("no answer")
            return {"name": "Main", "categories": {"cloud": {"files": 1}, "library-movies": {"files": 5}, "../x": {"files": 1}}}
        def identity(s): f = D / "b.hlfe"; fleet_export.export_bundle({"config.toml": main / "config.toml"}, f, "ab" * 8); return f.read_bytes()
        def files(s, cat): return peer_sync.list_files(main / cat)
        def piece(s, cat, rel, o, n): return peer_sync.read_piece(main / cat, rel, o, n)
    from jsonfile import save, load
    import sqlite3; live = D / "live"; (live / "books-state/_owner").mkdir(parents=True); (live / "books-state/_owner/state.json").write_text("{}"); (live / "manga.json").write_text('{"a":1}'); (live / "device-keys.json").write_text("SECRET"); (live / "x-token.txt").write_text("SECRET")
    c = sqlite3.connect(live / "q.db"); c.execute("PRAGMA journal_mode=WAL"); c.execute("CREATE TABLE t(a)"); c.execute("INSERT INTO t VALUES(7)"); c.commit()
    snap = sp.snapshot(live, D / "snap"); assert sorted(p.name for p in snap.rglob("*") if p.is_file()) == [".made", "manga.json", "q.db", "state.json"] and sqlite3.connect(snap / "q.db").execute("SELECT a FROM t").fetchone() == (7,)
    (live / "manga.json").unlink(); sp.snapshot(live, snap, 0); assert not (snap / "manga.json").exists(); there = D / "there"; there.mkdir(); (there / "q.db").write_text("old"); sp._bring(snap, there); assert sqlite3.connect(there / "q.db").execute("SELECT a FROM t").fetchone() == (7,) and (there / "q.db.before-spare").read_text() == "old"
    c.execute("INSERT INTO t VALUES(8)"); c.commit(); w = live / "q.db-wal"; os.utime(w, (w.stat().st_mtime + 5,) * 2); sp.snapshot(live, snap, 0); assert sqlite3.connect(snap / "q.db").execute("SELECT count(*) FROM t").fetchone() == (2,)   # new rows only in the -wal
    old = sqlite3.connect(there / "w.db"); old.execute("PRAGMA journal_mode=WAL"); old.execute("CREATE TABLE t(a)"); old.commit(); sqlite3.connect(snap / "w.db").close(); (snap / "w.db").write_bytes((snap / "q.db").read_bytes()); assert (there / "w.db-wal").exists(); sp._bring(snap, there)
    assert not (there / "w.db-wal").exists() and sqlite3.connect(there / "w.db.before-spare").execute("SELECT count(*) FROM t").fetchone() == (0,)   # the old one is complete
    code = peer_sync.make_code("tok" * 12, "ab" * 8); save(sp.MINE, {"address": "h:1", "code": code, "box": str(D / "box"), "main": "Main", "ok_at": 0, "missed": 0, "taken": 0}); q = lambda s: None
    raises(ValueError, sp.take, q, {}, lambda a: False); assert "1 new files" in sp.visit(peer=Peer(), log=q)["line"] and (D / "box/data/cloud/a/f.txt").read_text() == "v1"
    up[0] = False; [sp.visit(peer=Peer(), log=q) for _ in range(3)]; assert "GONE" in sp.page()["state"] and "does not answer" in sp.alerts()[0]["x"]
    got = {}; raises(ValueError, sp.take, got.update, {}, lambda a: True); assert not got; sp.take(got.update, {"cloud": D / "new/cloud"}, lambda a: False); assert got["config.toml"] == b"x=1" and (D / "new/cloud/a/f.txt").read_text() == "v1" and "IN CHARGE" in sp.page()["state"]
    class Slow(Peer):
        def identity(s): save(sp.MINE, {**load(sp.MINE), "taken": 5}); return Peer.identity(s)      # spare-take while a copy runs
    was = load(sp.MINE); save(sp.MINE, {**was, "taken": 0}); up[0] = True; sp.visit(peer=Slow(), log=q); assert load(sp.MINE)["taken"] == 5; save(sp.MINE, was)
    assert "in charge" in sp.visit(peer=Peer(), log=q)["line"]; sp.back(); assert sp.page()["state"] == "waiting"


if __name__ == "__main__":
    import sys
    bad = 0
    for k, v in list(globals().items()):
        if k.startswith("test_"):
            try: v(); print("ok", k)
            except BaseException as e: bad += 1; import traceback; print("FAIL", k, "".join(traceback.format_exception(e)[-2:])[-700:])
    sys.exit(bool(bad))
