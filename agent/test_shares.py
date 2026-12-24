"""Share links (F3): the store, and the public /s/ pages behind the gate.
Run: python test_shares.py"""
from __future__ import annotations

import asyncio
import io
import json
import os
import tempfile
import time
import zipfile
from pathlib import Path

from fastapi import FastAPI

import shares
from secure import Gate
from shares import Shares, ShareServer, ShareError


def call(app, method: str, path: str, body: bytes = b"", headers: dict | None = None, ip: str = "203.0.113.5", lan: bool = False):
    """One request through an ASGI app, as from outside through the tunnel. -> (status, headers, body)"""
    hdrs = ([] if lan else [(b"cf-ray", b"1"), (b"cf-connecting-ip", ip.encode())]) + [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    scope = {"type": "http", "method": method, "path": path, "headers": hdrs, "query_string": b"",
             "client": ("127.0.0.1", 5000), "server": ("127.0.0.1", 8787)}
    pieces = [body[i:i + 1000] for i in range(0, len(body), 1000)] or [b""]
    out: dict = {"body": b""}

    async def receive():
        chunk = pieces.pop(0) if pieces else b""
        return {"type": "http.request", "body": chunk, "more_body": bool(pieces)}

    async def send(msg):
        if msg["type"] == "http.response.start":
            out["status"], out["headers"] = msg["status"], {k.decode(): v.decode() for k, v in msg["headers"]}
        else:
            out["body"] += msg.get("body", b"")

    asyncio.run(app(scope, receive, send))
    return out["status"], out["headers"], out["body"]


def setup(d: Path, **kw):
    root = d / "cloud"
    (root / "anna" / "Trip" / "day1").mkdir(parents=True)
    (root / "anna" / "Trip" / "a.jpg").write_bytes(b"A" * 3000)
    (root / "anna" / "Trip" / "day1" / "b.txt").write_text("bee")
    (root / "anna" / "Trip" / ".hidden").write_text("no")
    (root / "anna" / "secret.txt").write_text("private")
    (root / "bob").mkdir()
    (root / "bob" / "bob.txt").write_text("bob's")
    store = Shares(d / "share-links.json")
    server = ShareServer(store, lambda o: root / o, **kw)
    api = FastAPI()

    @api.get("/v1/anything")
    async def anything():
        return {"leak": True}

    gate = Gate(api, "k" * 32, set(), lambda: "", shares=server)
    return root, store, server, gate


def test_store() -> None:
    with tempfile.TemporaryDirectory() as d:
        store = Shares(Path(d) / "s.json")
        for bad in ({"days": 0}, {"days": 31}, {"upload": True}):
            try:
                store.create("anna", "x.txt", False, **bad)
                raise AssertionError(bad)
            except ShareError:
                pass
        s = store.create("anna", "/Trip/", True, days=2, password="pw", max_downloads=3, upload=True)
        assert len(s["token"]) >= 24 and s["path"] == "Trip" and s["password"] and s["live"]
        raw = json.loads((Path(d) / "s.json").read_text())
        assert "\"pw\"" not in json.dumps(store.list()) and raw["links"][s["token"]]["pw"] != "pw"  # only a hash on disk
        assert store.check_password(s["token"], "pw") and not store.check_password(s["token"], "nope")
        store.create("bob", "b.txt", False)
        assert [x["owner"] for x in store.list("anna")] == ["anna"] and len(store.list()) == 2
        assert not store.revoke(s["token"], owner="bob") and store.revoke(s["token"], owner="anna")
        assert len(Shares(Path(d) / "s.json").list()) == 1  # persisted


def test_folder_share_pages_downloads_and_sandbox() -> None:
    with tempfile.TemporaryDirectory() as d:
        root, store, server, gate = setup(Path(d))
        t = store.create("anna", "Trip", True, days=1)["token"]
        st, h, body = call(gate, "GET", f"/s/{t}")
        assert st == 200 and b"a.jpg" in body and b"day1/b.txt" in body and b".hidden" not in body, body
        assert "default-src 'none'" in h["content-security-policy"] and "script-src 'none'" in h["content-security-policy"]
        assert h["x-content-type-options"] == "nosniff" and h["referrer-policy"] == "no-referrer"
        st, h, body = call(gate, "GET", f"/s/{t}/f/day1/b.txt")
        assert st == 200 and body == b"bee" and h["content-disposition"].startswith("attachment")
        for evil in ("../secret.txt", "..%2Fsecret.txt", "%2E%2E/secret.txt", "../../bob/bob.txt", ".hidden",
                     "day1/../../secret.txt"):
            st, _, body = call(gate, "GET", f"/s/{t}/f/{evil}")
            assert st in (403, 404) and b"private" not in body and b"bob's" not in body, (evil, st)
        # a link pointing outside the share is neither listed nor followed
        try:
            os.symlink(root / "anna" / "secret.txt", root / "anna" / "Trip" / "link.txt")
            st, _, body = call(gate, "GET", f"/s/{t}")
            assert b"link.txt" not in body
            assert call(gate, "GET", f"/s/{t}/f/link.txt")[0] == 403
        except (OSError, NotImplementedError):
            pass  # no symlinks for this user (Windows without developer mode)
        assert call(gate, "GET", f"/s/{t}/zip")[0] == 403 and call(gate, "GET", f"/s/{t}/f/a.jpg")[0] == 403  # photos never go through the tunnel
        st, h, body = call(gate, "GET", f"/s/{t}/zip", lan=True)
        names = set(zipfile.ZipFile(io.BytesIO(body)).namelist())
        assert st == 200 and names == {"a.jpg", "day1/b.txt"}, names
        # the plain API stays closed from outside, and unknown tokens are 404
        assert call(gate, "GET", "/v1/anything")[0] == 403
        assert call(gate, "GET", "/s/nope")[0] == 404
        assert call(gate, "PUT", f"/s/{t}/up/x.txt", b"x")[0] == 404  # uploads not allowed on this link


def test_single_file_limit_and_expiry() -> None:
    with tempfile.TemporaryDirectory() as d:
        _, store, _, gate = setup(Path(d))
        t = store.create("anna", "secret.txt", False, max_downloads=2)["token"]
        assert call(gate, "GET", f"/s/{t}")[0] == 200
        assert call(gate, "GET", f"/s/{t}/f/")[2] == b"private"
        assert call(gate, "GET", f"/s/{t}/f/../Trip/a.jpg")[0] in (200, 403)  # a file link ignores the path part
        assert store.public(t)["downloads"] == 2 and call(gate, "GET", f"/s/{t}/f/")[0] == 410
        assert call(gate, "GET", f"/s/{t}")[0] == 410
        t2 = store.create("anna", "secret.txt", False)["token"]
        store.state["links"][t2]["expires"] = time.time() - 1
        assert call(gate, "GET", f"/s/{t2}/f/")[0] == 410


def test_password_cookie_and_rate_limit() -> None:
    with tempfile.TemporaryDirectory() as d:
        _, store, server, gate = setup(Path(d))
        t = store.create("anna", "Trip", True, password="open sesame")["token"]
        st, _, body = call(gate, "GET", f"/s/{t}")
        assert st == 200 and b"type=password" in body and b"a.jpg" not in body
        assert call(gate, "GET", f"/s/{t}/f/a.jpg", lan=True)[0] == 200 and b"A" * 10 not in call(gate, "GET", f"/s/{t}/f/a.jpg", lan=True)[2]
        assert call(gate, "POST", f"/s/{t}", b"password=wrong")[0] == 401
        st, h, _ = call(gate, "POST", f"/s/{t}", b"password=open+sesame")
        assert st == 303 and "HttpOnly" in h["set-cookie"] and "SameSite=Strict" in h["set-cookie"] and "Secure" in h["set-cookie"]
        assert "open" not in h["set-cookie"]
        cookie = h["set-cookie"].split(";")[0]
        st, _, body = call(gate, "GET", f"/s/{t}", headers={"cookie": cookie})
        assert st == 200 and b"a.jpg" in body
        assert call(gate, "GET", f"/s/{t}/f/a.jpg", headers={"cookie": cookie}, lan=True)[2] == b"A" * 3000
        other = store.create("anna", "Trip", True, password="x")["token"]  # the cookie is for one link only
        assert b"type=password" in call(gate, "GET", f"/s/{other}", headers={"cookie": cookie.replace(t[:12], other[:12])})[2]
        for _ in range(10):
            call(gate, "POST", f"/s/{t}", b"password=guess", ip="198.51.100.9")
        assert call(gate, "POST", f"/s/{t}", b"password=open+sesame", ip="198.51.100.9")[0] == 429  # locked out
        server.requests = shares.Limiter(3, 60)
        codes = [call(gate, "GET", f"/s/{t}", ip="192.0.2.1")[0] for _ in range(4)]
        assert codes[-1] == 429


def test_uploads() -> None:
    with tempfile.TemporaryDirectory() as d:
        scanned = []
        room = {"n": 10_000}

        async def after(owner, f):
            scanned.append((owner, f.name))
            if f.name == "virus.exe":
                raise ShareError("rejected by the virus scan")

        root, store, _, gate = setup(Path(d), room=lambda o: room["n"], after_upload=after)
        t = store.create("anna", "Trip", True, upload=True)["token"]
        st, h, body = call(gate, "GET", f"/s/{t}")
        assert b"type=file" in body and "'nonce-" in h["content-security-policy"] and b"<script nonce=" in body
        assert call(gate, "PUT", f"/s/{t}/up/new.txt", b"hello" * 500)[0] == 200
        assert (root / "anna" / "Trip" / "new.txt").read_bytes() == b"hello" * 500
        assert call(gate, "PUT", f"/s/{t}/up/new.txt", b"again")[0] == 200
        assert (root / "anna" / "Trip" / "new (2).txt").read_bytes() == b"again"  # never overwrites
        assert call(gate, "PUT", f"/s/{t}/up/..%2F..%2Fbob%2Fx.txt", b"x")[0] == 200
        assert not (root / "bob" / "x.txt").exists() and (root / "anna" / "Trip" / "x.txt").exists()  # name only
        for bad in (".htaccess", "a.part", ""):
            assert call(gate, "PUT", f"/s/{t}/up/{bad}", b"x")[0] in (403, 404), bad
        assert call(gate, "PUT", f"/s/{t}/up/virus.exe", b"MZ")[0] == 403 and not (root / "anna" / "Trip" / "virus.exe").exists()
        assert call(gate, "PUT", f"/s/{t}/up/big.bin", b"x" * 20_000)[0] == 403  # over the space left
        assert not list((root / "anna" / "Trip").glob("big*"))
        room["n"] = 0
        assert call(gate, "PUT", f"/s/{t}/up/more.txt", b"x")[0] == 403
        assert ("anna", "new.txt") in scanned


def test_removed_account_kills_links() -> None:
    with tempfile.TemporaryDirectory() as d:
        alive = {"anna": True}
        _, store, _, gate = setup(Path(d), allowed=lambda o: alive.get(o, False))
        t = store.create("anna", "Trip", True)["token"]
        assert call(gate, "GET", f"/s/{t}")[0] == 200
        alive["anna"] = False
        assert call(gate, "GET", f"/s/{t}")[0] == 404 and call(gate, "GET", f"/s/{t}/f/a.jpg")[0] == 404


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for fn in tests:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(tests)}/{len(tests)} share-link tests passed")
