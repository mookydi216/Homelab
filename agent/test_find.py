"""Find anything: the engine (find_anything.py) and /v1/find end to end through the app (temp config, temp folders).

Run: python -m pytest test_find.py
"""
from __future__ import annotations

import asyncio
import os
import tempfile
import threading
import time
from pathlib import Path

import find_anything as fa

TMP = Path(tempfile.mkdtemp())
DATA, BOOKS, NOTES = TMP / "data", TMP / "books", TMP / "notes"
for d in (DATA / "trips", BOOKS / "Bobiverse", NOTES):
    d.mkdir(parents=True)
(DATA / "trips" / "lisbon-tickets.pdf").write_bytes(b"%PDF-1.4 x")
(DATA / "trips" / "porto.txt").write_text("x")
(BOOKS / "Bobiverse" / "We Are Legion.epub").write_bytes(b"PK x")
(NOTES / "note-1.md").write_text("# Shopping\n\nmilk, bread and tickets for lisbon\n")
(NOTES / "note-2.md").write_text("# Lisbon\n\nthe trip plan\n")
(NOTES / "note-3.md").write_text("# Other\n\nnothing here\n")
(TMP / "config.toml").write_text(
    f'name = "T"\ntoken = "tok"\nnotes_dir = "{NOTES}"\n[library]\nbooks = ["{BOOKS}"]\n'
    f'[files]\nroots = [{{name = "Data", path = "{DATA}"}}]\n')
os.environ.update(HOMELAB_AGENT_CONFIG=str(TMP / "config.toml"), HOMELAB_ACCESS=str(TMP / "a.json"), HOMELAB_SECURITY=str(TMP / "s.json"),
                  HOMELAB_PROFILES=str(TMP / "p.json"), HOMELAB_CLOUD=str(TMP / "cloud"), HOMELAB_FILES_INDEX="0")


# --------------------------------------------------------------------------- engine
def test_score_order():
    q = "lisbon"
    exact, prefix, inside, words, text = (fa.score(q, "Lisbon"), fa.score(q, "Lisbon trip"), fa.score(q, "my lisbon trip"),
                                          fa.score("lisbon trip", "trip to lisbon"), fa.score(q, "Shopping", "tickets for lisbon"))
    assert exact > prefix > inside > words > text > 0
    assert fa.score("", "x") == 0
    now = time.time()
    assert fa.score(q, "Lisbon trip", when=now - 3600, now=now) > fa.score(q, "Lisbon trip", when=now - 400 * 86400, now=now)


def test_snippet_around():
    s = fa.snippet_around("a " * 200 + "the lisbon word " + "b " * 200, "lisbon", 60)
    assert "lisbon" in s and s.startswith("…") and s.endswith("…") and len(s) <= 62
    assert fa.snippet_around("short", "x") == "short"


def test_run_groups_partial_and_slow_source_answers_later():
    gate = threading.Event()

    def fast(q, n):
        return [{"id": "1", "title": "Lisbon"}, {"id": "2", "title": "Lisbon plan"}, {"id": "1", "title": "Lisbon"}]

    def slow(q, n):
        gate.wait(5)
        return [{"id": "c1", "title": "about lisbon", "snippet": "x"}]

    def broken(q, n):
        raise RuntimeError("boom")

    def off(q, n):
        raise LookupError("not set up")

    cache = fa.Inflight()
    srcs = [fa.Source("note", fast), fa.Source("claude", slow, timeout=0.2, name="claude"),
            fa.Source("doc", broken, name="doc"), fa.Source("mesh", off, name="mesh")]
    t0 = time.monotonic()
    r = asyncio.run(fa.run("lisbon", srcs, cache=cache))
    assert time.monotonic() - t0 < 1.0
    assert r["pending"] and r["status"]["claude"]["state"] == "slow"
    assert r["status"]["doc"]["state"] == "error" and "boom" in r["status"]["doc"]["error"]
    assert r["status"]["mesh"]["state"] == "off"
    (g,) = r["groups"]
    assert g["kind"] == "note" and [x["id"] for x in g["results"]] == ["1", "2"]  # deduped, best first
    gate.set()
    time.sleep(0.1)
    r2 = asyncio.run(fa.run("Lisbon", srcs, cache=cache))  # same words: the slow source's answer is picked up
    assert not r2["pending"] and {g["kind"] for g in r2["groups"]} == {"note", "claude"}
    assert r2["groups"][0]["kind"] == "note"  # an exact title beats a word inside a title


def test_budget_caps_every_source():
    def slowish(q, n):
        time.sleep(0.5)
        return [{"id": "x", "title": "lisbon"}]
    r = asyncio.run(fa.run("lisbon", [fa.Source("file", slowish, timeout=2)], budget=0.1, cache=fa.Inflight()))
    assert r["status"]["file"]["state"] == "slow" and r["groups"] == []


def test_pick_kinds():
    s = [fa.Source("file", lambda q, n: []), fa.Source("note", lambda q, n: [])]
    assert [x.kind for x in fa.pick(s, "note")] == ["note"] and len(fa.pick(s, "")) == 2


# --------------------------------------------------------------------------- the route
def _client():
    import server_app as agent
    agent.load_routes()
    import routes_files
    routes_files.index.scan(full=True)
    from fastapi.testclient import TestClient
    return agent, TestClient(agent.app)


def test_find_route_end_to_end():
    agent, c = _client()
    H = {"authorization": "Bearer tok", "x-device-kind": "phone"}
    agent.mesh_hub.add_messages("dev1", [{"c": "m:ch:0", "f": "m:1", "p": "9", "ts": int(time.time() * 1000), "t": "meet in Lisbon at 5"}])
    assert c.get("/v1/find?q=lisbon").status_code == 401
    r = c.get("/v1/find", params={"q": "lisbon"}, headers=H).json()
    kinds = {g["kind"]: g for g in r["groups"]}
    assert {"file", "note", "mesh"} <= set(kinds), r
    f = kinds["file"]["results"][0]
    assert f["title"] == "lisbon-tickets.pdf" and f["open"] == {"screen": "file", "root": "data", "path": "trips/lisbon-tickets.pdf",
                                                                "size": 10, "kind": "document", "dir": False}
    notes = kinds["note"]["results"]
    assert [n["open"]["nid"] for n in notes] == ["note-2", "note-1"]  # the title match first
    assert "lisbon" in notes[1]["snippet"].lower()
    m = kinds["mesh"]["results"][0]
    assert m["open"]["screen"] == "mesh" and m["title"] == "Primary channel" and "Lisbon" in m["snippet"]
    st = r["status"]
    for k in ("immich-smart", "doc"):
        assert st[k]["state"] == "off", st  # not connected in this config
    assert st["claude"]["state"] == "off"
    b = c.get("/v1/find", params={"q": "legion", "kinds": "book"}, headers=H).json()
    (g,) = b["groups"]
    assert g["results"][0]["title"] == "We Are Legion" and g["results"][0]["open"]["screen"] == "book"
    assert g["results"][0]["thumb"].endswith("/cover") and set(b["status"]) <= {"book", "listen"} and "book" in b["status"]
    assert c.get("/v1/find", params={"q": "  "}, headers=H).json()["groups"] == []


def test_paths_map_to_files_roots():
    _client()
    import routes_find
    assert routes_find.file_target(DATA / "trips" / "porto.txt") == ("data", "trips/porto.txt")
    assert routes_find.file_target("/elsewhere/x.jpg") is None
    host = routes_find.immich_host_path("/mnt/homelab-cloud/anna/Phone/a.jpg")
    assert host.endswith("/cloud/anna/Phone/a.jpg") and routes_find.immich_host_path("/data/upload/x.jpg") == ""
    rows = routes_find.immich_assets([{"id": "a1", "originalPath": "/data/x.jpg", "originalFileName": "x.jpg", "type": "IMAGE",
                                       "localDateTime": "2025-06-20T16:42:59.949Z", "exifInfo": {"city": "Lisboa"}}], "Looks like it", base=42)
    assert rows[0]["open"] == {"screen": "gallery"} and "Lisboa" in rows[0]["snippet"] and rows[0]["score"] == 42
    assert rows[0]["thumb"] == "/v1/immich/assets/a1/thumb"
    assert routes_find._ts(1_700_000_000_000) == 1_700_000_000 and routes_find._ts("2025-01-01T00:00:00Z") > 0


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))


def test_mesh_words_with_accents_and_audiobook_hits(monkeypatch):
    import json
    import sqlite3

    import routes_find as rf
    import routes_whisper
    db = TMP / "mesh-find.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE messages (conv, frm, pid, ts, data)")
        for i, t in enumerate(("Olá do Porto", "ÁGUA fria", "ola sem acento")):
            c.execute("INSERT INTO messages VALUES ('c1','a',?,?,?)", (i, 1000 + i, json.dumps({"t": t, "f": "a"})))
    monkeypatch.setattr(rf, "mesh_hub", type("Hub", (), {"path": db, "conv_title": staticmethod(lambda c: "Chat")}))
    assert [r["open"]["text"] for r in rf.src_mesh("olá", 8)] == ["Olá do Porto"]
    assert [r["open"]["text"] for r in rf.src_mesh("água", 8)] == ["ÁGUA fria"]

    d = TMP / "transcripts-find"
    d.mkdir()
    monkeypatch.setattr(routes_whisper, "TRANSCRIPTS", d)
    segs = [{"start": i * 30, "end": i * 30 + 30, "text": f"the dragon number {i}" if i % 4 == 0 else "nothing"} for i in range(40)]
    (d / "book-abc.jsonl").write_text("".join(json.dumps(s) + "\n" for s in segs))
    (d / "book-other.jsonl").write_text(json.dumps({"start": 0, "end": 1, "text": "cats"}) + "\n")
    ids = [r["id"] for r in rf.src_listen("dragon", 5)]
    assert len(ids) == 5 and len({int(i.split("@")[1]) // 60000 for i in ids}) == 5
