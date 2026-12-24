"""Direct server-to-server sync (peer_sync.py): the offer window, the code, paths that cannot escape,
the resumable pull, the config merge, and the real encrypted round trip through the Gate - with the
peer key reaching only /v1/peer, and never through the tunnel.
Run: python test_peer_sync.py"""
from __future__ import annotations

import asyncio
import json
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fastapi import FastAPI, Request, Response

import peer_sync as ps
from secure import Channel, Gate

FULL, PEER = "full-token-0123456789abcdefgh", "peer-token-0123456789abcdefgh"


def test_offer_window_and_code() -> None:
    with tempfile.TemporaryDirectory() as t:
        offer = Path(t) / ps.OFFER_NAME
        assert ps.offer_until(offer) == 0 and not ps.offer_accepts(offer, "anything")
        pin = ps.open_offer(offer, 1)
        assert ps.offer_until(offer) > time.time() + 3000
        assert ps.offer_accepts(offer, pin) and not ps.offer_accepts(offer, pin + "x") and not ps.offer_accepts(offer, "")
        assert pin not in offer.read_text()                       # only its hash is kept
        pin2 = ps.open_offer(offer, 1)                            # a new offer: the old code is dead
        assert pin2 != pin and not ps.offer_accepts(offer, pin) and ps.offer_accepts(offer, pin2)
        offer.write_text(json.dumps({"until": int(time.time()) - 5, "pin": ps._pin_hash(pin2)}))
        assert not ps.offer_accepts(offer, pin2) and ps.offer_until(offer) == 0   # over = closed
        ps.open_offer(offer, 1)
        assert ps.close_offer(offer) and not ps.close_offer(offer) and not ps.offer_accepts(offer, pin2)
        code = ps.make_code(PEER, "ab12cd34")
        assert ps.split_code("  " + code + "\n") == (PEER, "ab12cd34")
        for bad in ("", "short.pin", PEER, PEER + "."):
            try:
                ps.split_code(bad)
            except ValueError:
                continue
            raise AssertionError(bad)


def test_paths_cannot_escape() -> None:
    with tempfile.TemporaryDirectory() as t:
        root = Path(t) / "root"
        root.mkdir()
        (Path(t) / "outside.txt").write_text("secret")
        assert ps.safe_join(root, "a/b.txt") == root / "a" / "b.txt"
        assert ps.safe_join(root, "a\\b.txt") == root / "a" / "b.txt"
        for bad in ("", ".", "..", "../outside.txt", "a/../../outside.txt", "/etc/passwd", "C:/Windows/x", "c:\\x", "~/x", "a/..\\..\\outside.txt"):
            try:
                ps.safe_join(root, bad)
            except ValueError:
                continue
            raise AssertionError(bad)
        try:
            ps.read_piece(root, "../outside.txt", 0, 10)
        except ValueError:
            pass
        else:
            raise AssertionError("read outside the root")


class FakePeer:
    """The other server, minus the network: the same two calls `pull_category` makes."""

    def __init__(self, root: Path, fail_after: int = -1) -> None:
        self.root, self.fail_after, self.pieces = root, fail_after, 0

    def files(self, cat: str) -> list[dict]:
        return ps.list_files(self.root)

    def piece(self, cat: str, rel: str, offset: int, length: int) -> bytes:
        self.pieces += 1
        if self.fail_after >= 0 and self.pieces > self.fail_after:
            raise ps.PeerError("link dropped")
        return ps.read_piece(self.root, rel, offset, length)


def test_pull_is_incremental_and_resumes() -> None:
    old_piece = ps.PIECE
    ps.PIECE = 10                                                  # small pieces, so a file needs several
    try:
        with tempfile.TemporaryDirectory() as t:
            src, dst = Path(t) / "old", Path(t) / "new"
            (src / "me" / "deep").mkdir(parents=True)
            (src / ".trash").mkdir()
            (src / "me" / "photo.jpg").write_bytes(bytes(range(95)))
            (src / "me" / "deep" / "note.md").write_text("hello")
            (src / "empty.txt").write_bytes(b"")
            (src / ".trash" / "gone.txt").write_text("x")           # hidden folders stay behind
            (src / ("half.bin" + ps.PART)).write_text("x")                 # a half-written file is not offered
            (dst / "mine").mkdir(parents=True)
            (dst / "mine" / "keep.txt").write_text("this server's own")
            r = ps.pull_category(FakePeer(src), "cloud", dst)
            assert (r["copied"], r["already_there"], r["failed"]) == (3, 0, 0) and r["bytes"] == 100
            assert (dst / "me" / "photo.jpg").read_bytes() == bytes(range(95))
            assert (dst / "empty.txt").is_file() and not (dst / ".trash").exists() and not (dst / ("half.bin" + ps.PART)).exists()
            assert (dst / "mine" / "keep.txt").read_text() == "this server's own"    # nothing of its own is touched
            assert int((dst / "me" / "photo.jpg").stat().st_mtime) == int((src / "me" / "photo.jpg").stat().st_mtime)
            # again: nothing travels
            again = FakePeer(src)
            assert ps.pull_category(again, "cloud", dst)["already_there"] == 3 and again.pieces == 0
            # a changed file and a new one do
            (src / "me" / "deep" / "note.md").write_text("hello, longer now")
            (src / "new.txt").write_text("fresh")
            r = ps.pull_category(FakePeer(src), "cloud", dst)
            assert (r["copied"], r["already_there"]) == (2, 2) and (dst / "me" / "deep" / "note.md").read_text() == "hello, longer now"
            # the link drops part way through a big file: what arrived stays, and the next run carries on
            (src / "big.bin").write_bytes(bytes(range(200)) + bytes(range(55)))
            r = ps.pull_category(FakePeer(src, fail_after=7), "cloud", dst)
            assert r["failed"] == 1 and not (dst / "big.bin").exists()
            assert (dst / ("big.bin" + ps.PART)).stat().st_size == 70
            resumed = FakePeer(src)
            r = ps.pull_category(resumed, "cloud", dst)
            assert r["copied"] == 1 and r["failed"] == 0 and resumed.pieces == 19      # 185 bytes left, not all 255
            assert (dst / "big.bin").read_bytes() == (src / "big.bin").read_bytes()
            # a listing that tries to write outside the destination is refused, not followed
            class Evil(FakePeer):
                def files(self, cat: str) -> list[dict]:
                    return [{"p": "../escaped.txt", "s": 3, "m": 0}]
            assert ps.pull_category(Evil(src), "cloud", dst)["failed"] == 1 and not (Path(t) / "escaped.txt").exists()
    finally:
        ps.PIECE = old_piece


def test_config_from_windows_made_fit_for_linux() -> None:
    old = '''name = "GAMING_PC"
port = 8765
tunnel = "quick"
claude_cwd = "C:\\\\Users\\\\d"
cloud_root = "D:/homelab-cloud"
tunnel_allow = "apps,books"

[library]
movies = ["C:/Users/user/Movies"]
books = ["C:/Users/user/Books", "D:/bobiverse"]

[screen]
vnc_port = 5900
recordings = "C:/Users/user/rec"
'''
    mine = '''name = "linuxbox"
port = 8765
claude_cwd = "/home/user"

[library]
books = ["/srv/books"]
'''
    text, notes = ps.merge_config(old, mine, windows_here=False)
    import tomllib
    cfg = tomllib.loads(text)
    assert cfg["name"] == "GAMING_PC" and cfg["tunnel"] == "quick" and cfg["tunnel_allow"] == "apps,books"   # identity follows
    assert cfg["claude_cwd"] == "/home/user"                       # this machine's own path wins
    assert "cloud_root" not in cfg                              # a folder that only exists over there: off (default applies)
    assert cfg["library"] == {"books": ["/srv/books"]}          # this server's own drives
    assert cfg["screen"] == {"vnc_port": 5900}
    assert "C:/Users/user/Movies" not in text and len(notes) == 4
    # same operating system on both sides: paths are left alone (only [library] stays this server's)
    text2, _ = ps.merge_config(old, mine.replace("/home/user", "C:/me").replace("/srv/books", "E:/books"), windows_here=True)
    cfg2 = tomllib.loads(text2)
    assert cfg2["cloud_root"] == "D:/homelab-cloud" and cfg2["library"] == {"books": ["E:/books"]}


# ---- the real thing: Peer -> HTTP -> Gate (/x envelope, scope "peer") -> routes shaped like routes_peer.py

def _serve(root: Path, offer: Path) -> tuple[ThreadingHTTPServer, list]:
    app = FastAPI()

    def check(request: Request, pin: str) -> None:
        from fastapi import HTTPException
        if request.headers.get("x-device-kind", "") != "peer":
            raise HTTPException(403, "only another Homelab server")
        if not ps.offer_accepts(offer, pin):
            raise HTTPException(403, "no sync is open on this server")

    @app.get("/v1/peer/info")
    async def info(request: Request, pin: str = "") -> dict:
        check(request, pin)
        return {"name": "old", "version": "9", "categories": {"cloud": {"files": len(ps.list_files(root)), "bytes": 1}}}

    @app.get("/v1/peer/list")
    async def listing(request: Request, cat: str = "", pin: str = "") -> dict:
        check(request, pin)
        return {"files": ps.list_files(root)}

    @app.get("/v1/peer/read")
    async def read(request: Request, cat: str = "", p: str = "", offset: int = 0, length: int = ps.PIECE, pin: str = "") -> Response:
        check(request, pin)
        from fastapi import HTTPException
        try:
            return Response(ps.read_piece(root, p, offset, length), media_type="application/octet-stream")
        except (ValueError, OSError) as e:
            raise HTTPException(400, "bad path") from e

    @app.get("/v1/overview")
    async def overview() -> dict:
        return {"secret": "stats"}

    gate = Gate(app, FULL, set(), lambda: "", scopes={"peer": (PEER, (("GET", "/v1/peer"),))})
    extra_headers: list = []                                       # the test flips this to play "through the tunnel"

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a: object) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802
            body = self.rfile.read(int(self.headers.get("content-length", 0)))
            out: dict = {}

            async def receive() -> dict:
                return {"type": "http.request", "body": body, "more_body": False}

            async def send(msg: dict) -> None:
                if msg["type"] == "http.response.start":
                    out["status"] = msg["status"]
                elif msg["type"] == "http.response.body":
                    out["body"] = out.get("body", b"") + msg.get("body", b"")
            scope = {"type": "http", "method": "POST", "path": self.path, "headers": list(extra_headers), "query_string": b"",
                     "client": ("10.0.0.7", 5555), "server": ("10.0.0.2", 8765)}
            asyncio.run(gate(scope, receive, send))
            self.send_response(out["status"])
            self.send_header("content-length", str(len(out.get("body", b""))))
            self.end_headers()
            self.wfile.write(out.get("body", b""))

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, extra_headers


def test_end_to_end_through_the_gate() -> None:
    with tempfile.TemporaryDirectory() as t:
        src, dst, offer = Path(t) / "old", Path(t) / "new", Path(t) / ps.OFFER_NAME
        (src / "albums").mkdir(parents=True)
        blob = bytes(range(256)) * 300                              # binary, must arrive byte for byte
        (src / "albums" / "pic.jpg").write_bytes(blob)
        (src / "notes with spaces & ünïcode.md").write_text("olá", encoding="utf-8")
        srv, tunnel_headers = _serve(src, offer)
        address = f"127.0.0.1:{srv.server_address[1]}"
        try:
            pin = ps.open_offer(offer, 1)
            peer = ps.Peer(address, ps.make_code(PEER, pin))
            assert peer.info()["name"] == "old"
            r = ps.pull_category(peer, "cloud", dst)
            assert (r["copied"], r["failed"]) == (2, 0)
            assert (dst / "albums" / "pic.jpg").read_bytes() == blob
            assert (dst / "notes with spaces & ünïcode.md").read_text(encoding="utf-8") == "olá"

            def refused(p: ps.Peer, path: str = "/v1/peer/info") -> str:
                try:
                    p.call(path)
                except ps.PeerError as e:
                    return str(e)
                raise AssertionError("was let in")
            # the peer key opens /v1/peer and nothing else on the server
            assert "not allowed" in refused(peer, "/v1/overview")
            # a file outside the folder is never read
            assert refused(peer, "/v1/peer/read") != "" and not (dst / "escaped").exists()
            try:
                peer.piece("cloud", "../" + offer.name, 0, 100)
            except ps.PeerError:
                pass
            else:
                raise AssertionError("read outside the root")
            # the right key with the wrong pin, and the wrong key altogether
            assert "no sync is open" in refused(ps.Peer(address, ps.make_code(PEER, "00000000")))
            assert "did not accept" in refused(ps.Peer(address, ps.make_code("x" * 30, pin)))
            # the server's own full key is not a peer: the routes insist on the peer scope
            full = ps.Peer(address, ps.make_code(FULL, pin))
            assert "only another Homelab server" in refused(full)
            # through the tunnel: never, even with everything right
            tunnel_headers.append((b"cf-ray", b"abc"))
            assert "peer-lan-only" in refused(peer)
            tunnel_headers.clear()
            assert peer.info()["name"] == "old"
            # the offer closed: the same code opens nothing any more
            ps.close_offer(offer)
            assert "no sync is open" in refused(peer)
        finally:
            srv.shutdown()


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print("  ok ", fn.__name__)
    print(f"\n{len(fns)}/{len(fns)} peer-sync tests passed")
