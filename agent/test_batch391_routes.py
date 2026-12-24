"""python test_batch391_routes.py - every page and door of the 2026-12-20 batch in a throw-away server (nothing of the live one is touched)"""
import os, re, tempfile
from pathlib import Path
T = Path(tempfile.mkdtemp(prefix="b391r-")); (T / "config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\n')
for k, f in (("AGENT_CONFIG", "config.toml"), ("ACCESS", "access.json"), ("SECURITY", "security.json"), ("PROFILES", "profiles.json"), ("CLOUD", "cloud")): os.environ["HOMELAB_" + k] = str(T / f)
import server_app as agent
agent.load_routes()
import routes_batch391 as r, panels, canary, calendar_store, file_versions, dictionary, app_catalogue, anilist
from fastapi.testclient import TestClient
c, H = TestClient(agent.app), {"authorization": "Bearer testtoken"}
get = lambda p, want=200: (lambda x: (x, (_ for _ in ()).throw(SystemExit(f"GET {p}: {x.status_code} {x.text[:300]}")) if x.status_code != want else 0)[0])(c.get(p, headers=H))
def post(p, b=None, want=200):
    x = c.post(p, headers=H, json=b or {}); assert x.status_code == want, (p, x.status_code, x.text[:300]); return x.json()
assert T in canary.STATE.parents if hasattr(canary, "STATE") else True; assert T in file_versions.BOX.parents and T in calendar_store.STATE.parents
routes = {(m, re.sub(r"\{[^}]*\}", "{}", x.path)) for x in agent.app.routes for m in getattr(x, "methods", None) or ()}
known = lambda m, p: any(m == a and re.fullmatch("/".join("[^/]+" if s == "{}" else s if s.startswith("{") else re.escape(s) for s in b.split("/")), p) for a, b in routes)


def acts(o):
    if isinstance(o, dict):
        if "path" in o and str(o["path"]).startswith("/v1") : yield o.get("method", "POST"), o["path"]
        if "src" in o: yield "GET", o["src"]
        if str(o.get("image", "")).startswith("/v1"): yield "GET", o["image"]
        for v in o.values(): yield from acts(v)
    elif isinstance(o, list):
        for v in o: yield from acts(v)


n = 0
for p in r.PANELS + [r._uptime_panel("a b"), r._talk_panel("+351"), r._version_panel("4")]:
    for m, path in acts(p):
        assert known(m, re.sub(r"\{[^}]*\}", "x", path).split("?")[0]), f"{p['id']}: no door {m} {path}"; n += 1
    for b in p["blocks"]:
        if "src" in b and not b["src"].startswith(("/v1/versions/", "/v1/uptime/")):
            d = get(b["src"]).json()
            if b["t"] == "kv":
                for _, t in b["rows"]:
                    for f in re.findall(r"\{(\w+)\}", t): assert f in d, f"{p['id']}: {b['src']} has no {f}: {list(d)}"
            if b.get("path"): assert b["path"] in d, f"{p['id']}: {b['src']} has no list {b['path']}"
print("ok", len(r.PANELS), "pages,", n, "doors exist and every shown field is there")
for x in r.PANELS: assert c.get("/v1/panel/" + x["id"], headers={**H, "x-device-kind": "phone"}).status_code == 200, x["id"]
no = [x.path for x in agent.app.routes if getattr(getattr(x, "endpoint", None), "__module__", "") == "routes_batch391" and "{" not in x.path and "GET" in x.methods and TestClient(agent.app).get(x.path).status_code not in (401, 429)]; assert not no, no
import sec_watch; sec_watch.THROTTLE.__init__()
q = post("/v1/quotes", {"text": "To be or not", "book": "Hamlet", "iid": "i1", "block": 3}); assert get("/v1/quotes?iid=i1").json()["rows"][0]["text"] == "To be or not"; assert "Hamlet" in get("/v1/quotes/export").json()["text"]
post("/v1/agenda", {"title": "Dentist", "date": "2099-03-12", "from": "14:30", "to": "15:00", "remind": "30"}); e = post("/v1/agenda/sync", {"events": [], "since": 0})["events"][0]; assert e["start"] == "2099-03-12T14:30" and e["remind"] == 30; post("/v1/agenda", {"title": "x", "date": "soon"}, 400)
assert "Dentist" in get("/v1/agenda/ics").json()["text"] and len(get("/v1/agenda/between?a=2099-03-01&b=2099-03-30").json()["rows"]) == 1; assert c.delete("/v1/agenda/" + e["id"], headers=H).status_code == 200
assert post("/v1/agenda/week", {"doc": {"calendars": []}, "reminders": {}, "at": 5})["at"] == 5
post("/v1/parts", {"name": "100n", "qty": "20", "foot": "0402", "place": "A"}); i = get("/v1/parts").json()["rows"][0]["id"]; post(f"/v1/parts/{i}/qty", {"value": "-4"}); assert get("/v1/parts?q=100n").json()["rows"][0]["qty"] == 16; post("/v1/parts/list", {"path": "../../etc/passwd"}, 400)
assert post("/v1/phone-backup", {"sms": [{"num": "912345678", "at": 5, "body": "hi"}], "calls": []})["sms"] == 1; assert get("/v1/phone-backup").json()["marks"]["sms"] == 5 and get("/v1/phone-backup/talk?num=912345678").json()["rows"]; get("/v1/phone-backup/zzz", 404)
post("/v1/contacts", {"cards": [{"uid": "u", "name": "Ana", "nums": ["91"], "card": "BEGIN:VCARD\nFN:Ana\nEND:VCARD"}], "whole": True}); assert "Ana" in get("/v1/contacts/cards?uid=u").json()["text"] and get("/v1/contacts/cards?missing=1").json()["text"] == ""
post("/v1/sunrise/alarm", {"at": 0}); post("/v1/sunrise", {"on": True, "time": "07:00"}, 400); post("/v1/sunrise/try", {}, 400); post("/v1/catalogue/zzz/install", {}, 404); post("/v1/anilist/zzz", {}, 404); post("/v1/canary/zzz", {}, 404); get("/v1/tv/box/photos", 403)
post("/v1/tv-frame", {"on": True, "minutes": 3}); assert get("/v1/tv-frame").json()["on"] == "on"
import pypdfium2, io
import routes_files, file_manager as fmm; (T / "docs").mkdir(); routes_files.files = fmm.FileManager(lambda: [fmm.Root("t", "Test", T / "docs")]); w = {"id": "t"}
if w:
    d = pypdfium2.PdfDocument.new(); d.new_page(300, 400); b = io.BytesIO(); d.save(b); x = c.put if False else None
    f = r._pdf.__globals__; import routes_files; routes_files.files.write(w["id"], "a.pdf", 0, b.getvalue()); ans = post("/v1/pdf/sign", {"root": w["id"], "path": "a.pdf", "marks": [{"page": 0, "kind": "tick", "x": .5, "y": .5}]}); assert ans["name"] == "a (signed).pdf"; assert post("/v1/pdf/sign", {"root": w["id"], "path": ans["path"], "marks": [{"page": 0, "kind": "tick", "x": .5, "y": .5}]})["name"] == "a (signed 2).pdf"
    assert get(f"/v1/pdf/info?root={w['id']}&path=a.pdf").json()["pages"] and get(f"/v1/pdf/page?root={w['id']}&path=a.pdf&n=0").content[:2] == b"\xff\xd8"; get(f"/v1/pdf/info?root={w['id']}&path=../x.pdf", 400); print("ok signing through the server")
print("ok doors, wrong input and no entry without the key")
