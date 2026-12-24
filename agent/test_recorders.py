"""2026-12-21: audioDB recorder links - Today text, status, summaries, the public gate. Offline."""
import asyncio
import os
import tempfile
from pathlib import Path

os.environ.setdefault("HOMELAB_FILES_INDEX", "0")

import memos as memos_mod
import recorders as rec


def test_today_text() -> None:
    ev = [{"day": "2026-12-21", "start": "2026-12-21T09:30", "all_day": False, "title": "Dentista", "place": "Rua Augusta"},
          {"day": "2026-12-21", "start": "2026-12-21", "all_day": True, "title": "Anos da Mãe"},
          {"day": "2026-12-22", "start": "2026-12-22T10:00", "all_day": False, "title": "tomorrow"}]
    w = {"now_c": 12.4, "now_sky": "cloudy", "min_c": 8, "max_c": 15.2, "sky": "showers", "rain_pct": 40}
    t = rec.today_text(ev, w, "2026-12-21")
    assert t.splitlines() == ["WNow 12 C, cloudy", "WToday 8-15 C, showers, rain 40 %", "E09:30|Dentista (Rua Augusta)", "E|Anos da Mae"], t
    assert t.isascii() and len(t.encode()) <= rec.TODAY_MAX
    many = [{"day": "2026-12-21", "start": "2026-12-21T10:00", "all_day": False, "title": "x" * 60}] * 40
    assert len(rec.today_text(many, None, "2026-12-21")) <= rec.TODAY_MAX
    assert rec.today_text([], None, "2026-12-21") == ""


def test_store_and_status() -> None:
    with tempfile.TemporaryDirectory() as d:
        s = rec.Recorders(Path(d) / "r.json")
        rid, tok = s.create("Pocket rec", "owner")
        assert s.by_token(tok)["id"] == rid and s.by_token("nope") is None and s.by_token("") is None
        assert tok not in (Path(d) / "r.json").read_text()                       # only the hash is kept
        st = s.set_status(rid, {"battery": 76, "lat": 38.7, "lon": -9.1, "battery_evil": 1, "neighbours": [{"name": "Ana's ré", "rssi": -90}] * 30,
                                "lost": 1, "fw": "2.1.0<script>"}, now=100)
        assert st["battery"] == 76 and "battery_evil" not in st and len(st["neighbours"]) == 16 and st["lost"] is True
        assert st["neighbours"][0]["name"] == "Ana's re"
        s.set_status(rid, {"battery": 900})
        assert "battery" not in s.items[rid]["status"]
        view = s.view()
        assert view[0]["name"] == "Pocket rec" and "token" not in view[0] and "who" not in view[0]
        s2 = rec.Recorders(Path(d) / "r.json")                                    # survives a restart
        assert s2.by_token(tok)["id"] == rid and s2.remove(rid) and s2.by_token(tok) is None


def test_parse_summary() -> None:
    a = rec.parse_summary("SUMMARY: They planned the trip.\nIt is in May.\nACTIONS:\n- Ana books the hotel by Friday\n2) Call the bank\n")
    assert a["summary"] == "They planned the trip. It is in May." and a["actions"] == ["Ana books the hotel by Friday", "Call the bank"]
    assert rec.parse_summary("SUMMARY: Chat.\nACTIONS: none")["actions"] == []
    assert rec.parse_summary("just text")["summary"] == "just text"


def test_memo_summary() -> None:
    with tempfile.TemporaryDirectory() as d:
        m = memos_mod.Memos(Path(d) / "memos")
        notes = Path(d) / "notes"
        long_text = "we will meet the builder on monday and decide the kitchen " * 8
        memo = m.add("owner", b"R" * 2000, "recorder x", lambda wav: {"text": long_text}, notes)
        out = m.summarize(memo["id"], lambda msgs: {"text": "SUMMARY: Kitchen plans.\nACTIONS:\n- Meet the builder on Monday"}, notes)
        assert out["summary"] == "Kitchen plans." and out["actions"] == ["Meet the builder on Monday"]
        note = (notes / f"{memo['note']}.md").read_text()
        assert "## Summary" in note and "- [ ] Meet the builder on Monday" in note
        assert m.search("builder monday", "owner") and m.search("kitchen plans", "owner")
        short = m.add("owner", b"R" * 2000, "", lambda wav: {"text": "hello there"}, notes)
        assert "summary" not in m.summarize(short["id"], lambda msgs: 1 / 0, notes)    # too short: the AI is not asked
        def boom(msgs):  # noqa: ANN001, ANN202
            raise OSError("pc off")
        assert m.summarize(memo["id"], boom, notes)["summary_error"] == "pc off"


def test_gate() -> None:
    import routes_recorders as rr
    _, tok = rr.store.create("gate test", "owner")
    g = rr.RecorderGate()
    assert g.claims("/r/x/today") and not g.claims("/v1/recorders")
    sent: list = []
    async def send(m):  # noqa: ANN001, ANN202
        sent.append(m)
    async def go(path: str, method: str = "GET") -> int:
        sent.clear()
        reached = []
        orig = rr.app
        async def fake(scope, receive, send_):  # noqa: ANN001, ANN202
            reached.append(scope["path"])
            await send_({"type": "http.response.start", "status": 200, "headers": []})
        rr.app = fake
        try:
            await g.handle({"path": path, "method": method}, None, send)
        finally:
            rr.app = orig
        return sent[0]["status"]
    assert asyncio.run(go(f"/r/{tok}/today")) == 200
    assert asyncio.run(go(f"/r/{tok}/status", "POST")) == 200
    assert asyncio.run(go("/r/wrongtoken/today")) == 404                   # unknown token never reaches the API
    assert asyncio.run(go(f"/r/{tok}/../../v1/recorders")) == 404          # nothing else under /r/
    assert asyncio.run(go(f"/r/{tok}/today", "POST")) == 404
    assert asyncio.run(go(f"/r/{tok}/clip", "GET")) == 404


def main() -> None:
    for t in (test_today_text, test_store_and_status, test_parse_summary, test_memo_summary, test_gate):
        t()
        print("ok ", t.__name__)
    print("ALL PASSED")


if __name__ == "__main__":
    main()
