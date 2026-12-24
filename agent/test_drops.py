"""Receive links (R6): what is let in, what is held, what the virus scan stops.
Run: python test_drops.py"""
from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path

from fastapi import FastAPI

import drops as drops_mod
import tunnel_guard
from drops import Drops, classify
from scan import Scanner, parse_defender
from secure import Gate
from shares import SENDER_MAX, ShareServer, Shares
from test_shares import call


def test_classify() -> None:
    assert classify("report.PDF", b"%PDF-1.7")[0]
    assert classify("notes.txt", b"hello")[0] and classify("notes.txt", b"#!/bin/sh\necho")[0]  # text may start with #!
    assert classify("n.txt", b"MZ is a name")[0]  # plain text that merely starts with MZ
    for name, head in (("setup.exe", b"MZ\x90\x00"), ("invoice.pdf", b"MZ\x90\x00"), ("pic.jpg", b"\x7fELF"),
                       ("run.sh", b"#!/bin/sh"), ("a.zip", b"PK\x03\x04"), ("page.html", b"<html>"), ("x.docm", b"PK"),
                       ("blob", b""), ("m.xyz", b"abc"), ("icon.svg", b"<svg>")):
        assert not classify(name, head)[0], name
    assert "Windows program" in classify("invoice.pdf", b"MZ\x90\x00")[1] and "zip" in classify("a.zip")[1]


def test_defender_codes() -> None:
    assert parse_defender(0, "")["ok"] is True
    assert parse_defender(2, "Threat")["ok"] is False and parse_defender(2, "")["infected"]
    assert parse_defender(5, "")["ok"] is None


def make(d: Path, verdict) -> tuple[Drops, list, Path]:
    root = d / "cloud"
    (root / "anna").mkdir(parents=True)
    log: list = []

    async def scan(path: str) -> dict:
        return verdict(Path(path))

    return Drops(d / "drops.json", lambda o: root / o, scan, log=lambda k, m: log.append(m)), log, root


CLEAN = {"ok": True, "infected": None, "detail": "clean"}


def test_pipeline() -> None:
    async def run() -> None:
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            dr, log, root = make(d, lambda p: {"ok": False, "infected": "Eicar", "detail": "x"} if b"EICAR" in p.read_bytes() else CLEAN)
            inc = dr.incoming_dir("anna")

            def put(name: str, data: bytes) -> Path:
                f = inc / (name + ".part")
                f.write_bytes(data)
                return f

            r = await dr.receive("anna", "tok", "Received", "cv.pdf", put("a", b"%PDF-1.4 hi"), "1.2.3.4")
            assert r["state"] == "stored" and (root / "anna" / "Received" / "cv.pdf").read_bytes() == b"%PDF-1.4 hi"
            r = await dr.receive("anna", "tok", "Received", "cv.pdf", put("b", b"%PDF-1.4 two"), "1.2.3.4")
            assert r["name"] == "cv (2).pdf"  # never overwrites
            r = await dr.receive("anna", "tok", "Received", "virus.txt", put("c", b"X5O EICAR"), "1.2.3.4")
            assert r["state"] == "rejected" and not (root / "anna" / "Received" / "virus.txt").exists()
            assert not list(inc.glob("c*")) and any("VIRUS" in m for m in log)
            # not a simple type: held, with name + type + size in the request, stored only after Approve
            r = await dr.receive("anna", "tok", "Received", "setup.exe", put("e", b"MZ\x90\x00" + b"0" * 2000), "9.9.9.9")
            assert r["state"] == "held" and not (root / "anna" / "Received" / "setup.exe").exists()
            [al] = dr.alerts()
            assert al["aid"].startswith("drop:") and "setup.exe" in al["x"] and "Windows program" in al["x"] and "2.0 KB" in al["x"]
            assert dr.resolve(al["aid"][5:], True) and (root / "anna" / "Received" / "setup.exe").exists()
            assert not dr.alerts() and not list(inc.glob("e*"))
            # denied = deleted
            await dr.receive("anna", "tok", "Received", "x.zip", put("f", b"PK\x03\x04"), "9.9.9.9")
            [al] = dr.alerts()
            assert dr.resolve(al["aid"][5:], False) and not (root / "anna" / "Received" / "x.zip").exists()
            assert not list(inc.glob("f*")) and not dr.resolve("nope", True)
            # nothing can escape the cloud through the folder name
            try:
                dr._file_into("anna", put("h", b"%PDF"), "../../etc", "evil.pdf")
                raise AssertionError("escaped")
            except ValueError:
                pass
    asyncio.run(run())


def test_unscanned_files_are_always_held() -> None:
    async def run() -> None:
        with tempfile.TemporaryDirectory() as t:
            dr, _, root = make(Path(t), lambda p: {"ok": None, "infected": None, "detail": "no scanner installed"})
            f = dr.incoming_dir("anna") / "a.part"
            f.write_bytes(b"%PDF-1.4")
            r = await dr.receive("anna", "tok", "Received", "ok.pdf", f, "1.2.3.4")
            assert r["state"] == "held" and "NOT virus-scanned" in dr.alerts()[0]["x"]
            assert not (root / "anna" / "Received").exists() or not list((root / "anna" / "Received").iterdir())
    asyncio.run(run())


def test_held_files_survive_a_restart() -> None:
    async def run() -> None:
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            dr, _, root = make(d, lambda p: CLEAN)
            f = dr.incoming_dir("anna") / "a.part"
            f.write_bytes(b"PK\x03\x04")
            await dr.receive("anna", "tok", "Received", "a.zip", f, "5.5.5.5")
            again = Drops(d / "drops.json", lambda o: root / o, dr.scan)
            assert len(again.alerts()) == 1 and again.resolve(again.alerts()[0]["aid"][5:], True)
            assert (root / "anna" / "Received" / "a.zip").exists()
    asyncio.run(run())


def test_the_public_page() -> None:
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        dr, _, root = make(d, lambda p: CLEAN)
        (root / "anna" / "Received").mkdir()
        (root / "anna" / "Received" / "earlier.pdf").write_bytes(b"%PDF earlier")
        store = Shares(d / "links.json")
        server = ShareServer(store, lambda o: root / o, drops=dr)
        api = FastAPI()
        gate = Gate(api, "k" * 32, set(), lambda: "", shares=server)
        tok = store.create("anna", "Received", True, kind="drop", max_downloads=2)["token"]
        st, _, body = call(gate, "GET", f"/s/{tok}")
        assert st == 200 and b"type=file" in body and b"earlier.pdf" not in body  # no listing
        for sub in ("/f/earlier.pdf", "/zip", "/f/"):
            assert call(gate, "GET", f"/s/{tok}{sub}")[0] == 404, sub  # nothing to download
        st, _, body = call(gate, "PUT", f"/s/{tok}/up/hello.pdf", b"%PDF-1.4 hello")
        assert st == 200 and body == b"received" and (root / "anna" / "Received" / "hello.pdf").exists()
        # programs are refused through the tunnel by default (Tunnel rules); where they are allowed, a manager must approve
        assert call(gate, "PUT", f"/s/{tok}/up/tool.exe", b"MZ\x90\x00 prog")[0] == 403
        rules = tunnel_guard.snapshot()
        tunnel_guard.set_allowed(rules | {"apps"})
        st, _, body = call(gate, "PUT", f"/s/{tok}/up/tool.exe", b"MZ\x90\x00 prog")
        tunnel_guard.restore(rules)
        assert st == 202 and b"approve" in body and not (root / "anna" / "Received" / "tool.exe").exists()
        assert len(dr.alerts()) == 1
        # the link takes 2 files, then it is paused (423) until a manager unlocks it
        assert store.get(tok)["blocked"] and call(gate, "PUT", f"/s/{tok}/up/third.pdf", b"%PDF")[0] == 423
        assert any("stopped at 2 file" in a["x"] and a["aid"] == "linkblk:" + tok for a in store.blocked_alerts())
        assert call(gate, "GET", f"/s/{tok}")[0] == 423 and not store.live(tok)
        assert not list((root / "anna" / "Received").glob("third*"))
        assert store.resolve_block(tok, True) and store.live(tok) and store.get(tok)["downloads"] == 0
        assert call(gate, "PUT", f"/s/{tok}/up/third.pdf", b"%PDF-1.4 3")[0] == 200
        assert not store.blocked_alerts()
        # bad names
        tok2 = store.create("anna", "Received", True, kind="drop")["token"]
        for bad in (".hidden", "a.part", ""):
            assert call(gate, "PUT", f"/s/{tok2}/up/{bad}", b"x")[0] in (403, 404), bad
        # an old-style share link still works the way it did
        plain = store.create("anna", "Received", True, upload=True)["token"]
        assert b"earlier.pdf" in call(gate, "GET", f"/s/{plain}")[2]


def test_unlimited_and_size_limit() -> None:
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        dr, _, root = make(d, lambda p: CLEAN)
        (root / "anna" / "Received").mkdir(parents=True)
        store = Shares(d / "links.json")
        blocked: list[str] = []
        server = ShareServer(store, lambda o: root / o, drops=dr, on_block=blocked.append)
        gate = Gate(FastAPI(), "k" * 32, set(), lambda: "", shares=server)
        # no expiry and no limits: nothing ever blocks it
        free = store.create("anna", "Received", True, days=0, kind="drop")
        assert free["forever"] and free["max"] == 0 and free["max_bytes"] == 0 and free["live"]
        for i in range(5):
            assert call(gate, "PUT", f"/s/{free['token']}/up/f{i}.pdf", b"%PDF-1.4 " + b"x" * 100)[0] == 200
        assert store.live(free["token"]) and not blocked
        assert call(gate, "GET", f"/s/{free['token']}")[0] == 200
        # a normal share link still needs 1-30 days
        try:
            store.create("anna", "Received", True, days=0)
            raise AssertionError("days=0 must only work for receive links")
        except Exception as e:  # noqa: BLE001
            assert "days" in str(e)
        # a size limit: the file that would go over is refused, the link pauses, a manager unlocks it
        lim = store.create("anna", "Received", True, days=0, kind="drop", max_bytes=1000)["token"]
        assert call(gate, "PUT", f"/s/{lim}/up/a.pdf", b"%PDF-1.4 " + b"x" * 400)[0] == 200
        assert store.live(lim) and not blocked
        st, _, body = call(gate, "PUT", f"/s/{lim}/up/big.pdf", b"%PDF-1.4 " + b"x" * 900)
        assert st == 403 and b"paused" in body and blocked == [lim] and not store.live(lim)
        assert not (root / "anna" / "Received" / "big.pdf").exists()
        assert call(gate, "PUT", f"/s/{lim}/up/b.pdf", b"%PDF-1.4 hi")[0] == 423
        assert store.resolve_block(lim, True) and store.live(lim)
        assert call(gate, "PUT", f"/s/{lim}/up/b.pdf", b"%PDF-1.4 hi")[0] == 200
        # Deny removes the link
        store.block(lim)
        assert store.resolve_block(lim, False) and store.get(lim) is None


def test_sender_mode() -> None:
    """Sender mode: each browser gets a cookie identity with its own total cap; the owner sees, blocks and forgets senders."""
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        dr, _, root = make(d, lambda p: CLEAN)
        (root / "anna" / "Received").mkdir(parents=True)
        store = Shares(d / "links.json")
        server = ShareServer(store, lambda o: root / o, drops=dr)
        gate = Gate(FastAPI(), "k" * 32, set(), lambda: "", shares=server)
        link = store.create("anna", "Received", True, days=0, kind="drop", sender_cap=1000)
        tok = link["token"]
        assert link["sender_cap"] == 1000 and link["senders"] == 0
        assert store.create("anna", "Received", True, days=0, kind="drop", sender_cap=5 << 30)["sender_cap"] == SENDER_MAX
        assert store.create("anna", "Received", True, kind="share", sender_cap=1000)["sender_cap"] == 0
        # no cookie yet: uploads and /me are refused until the page was opened
        assert call(gate, "PUT", f"/s/{tok}/up/a.pdf", b"%PDF-1.4 x")[0] == 403
        assert call(gate, "GET", f"/s/{tok}/me")[0] == 403
        st, hdrs, body = call(gate, "GET", f"/s/{tok}")
        assert st == 200 and b"remembered" in body and b"id=nm" in body
        sc = hdrs["set-cookie"]
        assert sc.startswith(f"sd_{tok[:12]}=") and "HttpOnly" in sc and "SameSite=Lax" in sc and "Secure" in sc
        jar = {"cookie": sc.split(";")[0]}
        sid = sc.split("=", 1)[1].split(".")[0]
        # the same browser comes back: no new identity
        st, hdrs, _ = call(gate, "GET", f"/s/{tok}", headers=jar)
        assert st == 200 and "set-cookie" not in hdrs and len(store.senders(tok)) == 1
        # a forged cookie is not a sender
        assert call(gate, "PUT", f"/s/{tok}/up/a.pdf", b"%PDF", headers={"cookie": f"sd_{tok[:12]}={sid}.{'0' * 24}"})[0] == 403
        assert call(gate, "POST", f"/s/{tok}/name", b"  Ana   Silva ", headers=jar)[0] == 200
        assert call(gate, "PUT", f"/s/{tok}/up/a.pdf", b"%PDF-1.4 " + b"x" * 591, headers=jar)[0] == 200  # 600 bytes
        st, _, body = call(gate, "GET", f"/s/{tok}/me", headers=jar)
        me = json.loads(body)
        assert st == 200 and me["name"] == "Ana Silva" and me["bytes"] == 600 and me["files"] == 1 and me["left"] == 400
        # over the sender's own cap: refused, nothing saved, the LINK is not paused
        st, _, body = call(gate, "PUT", f"/s/{tok}/up/big.pdf", b"%PDF-1.4 " + b"x" * 500, headers=jar)
        assert st == 403 and b"more than you may send" in body and store.live(tok) and not store.get(tok)["blocked"]
        assert not (root / "anna" / "Received" / "big.pdf").exists()
        assert call(gate, "PUT", f"/s/{tok}/up/b.pdf", b"%PDF-1.4 " + b"x" * 391, headers=jar)[0] == 200  # exactly the 400 left
        st, _, body = call(gate, "PUT", f"/s/{tok}/up/c.pdf", b"%PDF", headers=jar)
        assert st == 403 and b"used all the space" in body
        # another browser has its own allowance
        sc2 = call(gate, "GET", f"/s/{tok}")[1]["set-cookie"]
        jar2 = {"cookie": sc2.split(";")[0]}
        assert call(gate, "PUT", f"/s/{tok}/up/d.pdf", b"%PDF-1.4 two", headers=jar2)[0] == 200
        listing = store.senders(tok)
        assert len(listing) == 2 and store.public(tok)["senders"] == 2
        ana = next(s for s in listing if s["id"] == sid)
        assert ana["files"] == 2 and ana["bytes"] == 1000 and [x["name"] for x in ana["log"]] == ["a.pdf", "b.pdf"]
        # the owner blocks the second sender, then forgets them (their cookie stops working)
        sid2 = sc2.split("=", 1)[1].split(".")[0]
        assert store.sender_block(tok, sid2, True)
        st, _, body = call(gate, "PUT", f"/s/{tok}/up/e.pdf", b"%PDF", headers=jar2)
        assert st == 403 and b"can't send any more" in body
        assert store.sender_block(tok, sid2, False) and call(gate, "PUT", f"/s/{tok}/up/e.pdf", b"%PDF-1.4 e", headers=jar2)[0] == 200
        assert store.sender_remove(tok, sid2) and not store.sender_remove(tok, sid2) and not store.sender_block(tok, sid2, True)
        assert call(gate, "PUT", f"/s/{tok}/up/f.pdf", b"%PDF", headers=jar2)[0] == 403
        # held files (need approval) are logged but rejected ones don't count against the cap
        store.sender_note(tok, sid, "virus.pdf", 50, "rejected")
        assert store.sender(tok, sid)["bytes"] == 1000 and store.sender(tok, sid)["log"][-1]["state"] == "rejected"
        # survives a restart
        again = Shares(d / "links.json")
        assert again.sender_from_cookie(tok, jar["cookie"].split("=", 1)[1]) == sid and again.sender(tok, sid)["name"] == "Ana Silva"
        # a link without sender mode sets no cookie
        plain = store.create("anna", "Received", True, kind="drop")["token"]
        assert "set-cookie" not in call(gate, "GET", f"/s/{plain}")[1]


def test_sender_routes(tmp_path, monkeypatch) -> None:
    """Owner routes: list senders, block/unblock, forget; only the link's own account, only receive links."""
    import pytest
    from fastapi import HTTPException

    import server_app
    server_app.load_routes()
    import routes_shares as rs

    store = Shares(tmp_path / "links.json")
    monkeypatch.setattr(rs, "share_links", store)
    who = {"name": "anna"}
    monkeypatch.setattr(rs, "profile_session", lambda r: who["name"])
    monkeypatch.setattr(rs, "_needs", lambda n, p: None)
    tok = store.create("anna", "Received", True, days=0, kind="drop", sender_cap=1000)["token"]
    share = store.create("anna", "Received", True)["token"]
    sid = store.sender_new(tok, "203.0.113.5", "Firefox")
    out = asyncio.run(rs.receive_senders(None, tok))
    assert out["cap"] == 1000 and [x["id"] for x in out["senders"]] == [sid] and out["senders"][0]["ua"] == "Firefox"
    assert asyncio.run(rs.receive_sender_set(None, tok, sid, {"blocked": True}))["ok"] and store.sender(tok, sid)["blocked"]
    assert asyncio.run(rs.receive_sender_set(None, tok, sid, {"blocked": False}))["ok"] and not store.sender(tok, sid)["blocked"]
    assert asyncio.run(rs.receive_sender_set(None, tok, sid, {"remove": True}))["ok"] and store.sender(tok, sid) is None
    for bad in (lambda: rs.receive_sender_set(None, tok, sid, {"blocked": True}),   # gone
                lambda: rs.receive_senders(None, share),                             # not a receive link
                lambda: rs.receive_senders(None, "nope")):
        with pytest.raises(HTTPException) as e:
            asyncio.run(bad())
        assert e.value.status_code == 404
    who["name"] = "bob"  # someone else's link
    with pytest.raises(HTTPException) as e:
        asyncio.run(rs.receive_senders(None, tok))
    assert e.value.status_code == 404


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v) and not v.__code__.co_argcount]  # fixture tests: pytest only
    for fn in fns:
        fn()
        print("  ok ", fn.__name__)
    print(f"\n{len(fns)}/{len(fns)} receive-link tests passed")
