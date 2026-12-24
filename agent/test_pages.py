"""Saved pages: SSRF guard, scripts removed, style sheets and pictures put inside, list / read / delete.
Run: python test_pages.py"""

from __future__ import annotations

import http.server
import tempfile
import threading
from pathlib import Path

import pages as pg

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 40
PAGE = b"""<html><head><title>Hello &amp; welcome</title><link rel="stylesheet" href="/s.css"><script>alert(1)</script></head>
<body onload="x()"><img src="/p.png" srcset="a 1x"><a href="/next">next</a><iframe src="http://evil"></iframe>
<a href="javascript:alert(1)">bad</a><p>text here</p></body></html>"""


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/":
            body, ct = PAGE, "text/html; charset=utf-8"
        elif self.path == "/s.css":
            body, ct = b"p{color:red}", "text/css"
        elif self.path == "/p.png":
            body, ct = PNG, "image/png"
        elif self.path == "/go":
            self.send_response(302); self.send_header("Location", "/"); self.end_headers(); return
        elif self.path == "/file.bin":
            body, ct = b"\x00\x01", "application/octet-stream"
        else:
            self.send_response(404); self.end_headers(); return
        self.send_response(200); self.send_header("Content-Type", ct); self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a: object) -> None:
        pass


def serve() -> tuple[http.server.HTTPServer, str]:
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def test_only_public_web_links() -> None:
    for bad in ("file:///etc/passwd", "ftp://example.com/x", "http://127.0.0.1/", "http://localhost:8791/", "http://10.0.0.5/",
                "http://192.168.1.1/", "http://169.254.169.254/latest", "http://[::1]/", "not a url", "http://user:pw@example.com/"):
        try:
            pg.check_url(bad)
            raise AssertionError(f"{bad} must be refused")
        except pg.PageError:
            pass


def test_tor_proxy_allows_onion_but_not_private_networks() -> None:
    # 2026-11-30: the Tor proxy does the DNS lookup; this server must not resolve the name itself.
    assert pg.check_url("http://example.onion/page", proxy="socks5h://127.0.0.1:9150", allow_onion=True).endswith("/page")
    for bad in ("http://127.0.0.1:8791/", "http://10.0.0.5/", "http://user:pw@example.com/"):
        try:
            pg.check_url(bad, proxy="socks5h://127.0.0.1:9150", allow_onion=True)
            raise AssertionError(f"{bad} must be refused")
        except pg.PageError:
            pass
    try:
        pg.check_url("http://example.onion/")
        raise AssertionError("plain saves must not accept Tor addresses")
    except pg.PageError:
        pass


def test_save_read_list_delete() -> None:
    srv, base = serve()
    try:
        with tempfile.TemporaryDirectory() as t:
            st = pg.PageStore(Path(t), allow_private=True)
            m = st.save("o", base + "/go")  # a redirect is followed
            assert m["title"] == "Hello & welcome" and m["url"] == base + "/"
            html = st.read("o", m["id"]).decode()
            assert "alert(1)" not in html and "<script" not in html and "iframe" not in html and "onload" not in html
            assert "javascript:" not in html and "srcset" not in html
            assert "<style>p{color:red}</style>" in html and "<link" not in html
            assert 'src="data:image/png;base64,' in html and "text here" in html
            assert f'href="{base}/next"' in html and "Saved " in html
            assert [p["id"] for p in st.list("o")] == [m["id"]] and st.list("o", "welcome") and not st.list("o", "nothing")
            assert st.list("someone-else") == []  # each owner has their own
            try:
                st.save("o", base + "/file.bin")
                raise AssertionError("a binary file is not a page")
            except pg.PageError as e:
                assert "not a web page" in str(e)
            assert st.delete("o", m["id"]) and not st.list("o") and not st.delete("o", m["id"])
            try:
                st.read("o", "../../etc/passwd")
                raise AssertionError("path tricks")
            except pg.PageError:
                pass
    finally:
        srv.shutdown()


def test_private_addresses_refused_by_default() -> None:
    srv, base = serve()
    try:
        with tempfile.TemporaryDirectory() as t:
            try:
                pg.PageStore(Path(t)).save("o", base + "/")
                raise AssertionError("loopback must be refused")
            except pg.PageError as e:
                assert "private" in str(e)
    finally:
        srv.shutdown()


def test_odd_addresses_do_not_lose_the_page() -> None:
    srv, base = serve()
    try:
        page = b'<link rel="stylesheet" href="http://[x/s.css"><img src="http://[x/a.png"><img src="/p.png"><img src="/p.png"><a href="//[x">odd</a>'
        _, out = pg.snapshot(base + "/", page, "text/html", allow_private=True)[:2]
        out = out.decode() if isinstance(out, bytes) else out
        assert out.count("data:image/png;base64,") == 2 and "odd" in out
    finally:
        srv.shutdown()
    try:
        pg.check_url("http://100.100.1.2/")
        raise AssertionError("a VPN address must be refused")
    except pg.PageError as e:
        assert "private" in str(e)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print("  ok ", fn.__name__)
    print(f"\n{len(fns)}/{len(fns)} saved-page tests passed")
