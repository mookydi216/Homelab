"""Tests for paperless.py - run: python test_paperless.py"""
from __future__ import annotations

import paperless


class FakeHttp:
    def __init__(self):
        self.calls = []

    def call(self, path, body=None, method=None, headers=None):
        self.calls.append(("CALL", path, body))
        if path.startswith("/api/documents/?query="):
            return {"count": 1, "next": None, "results": [{"id": 5, "title": "Electricity bill", "created_date": "2026-10-01", "added": "2026-10-02",
                                                           "original_file_name": "bill.pdf", "tags": [1],
                                                           "__search_hit__": {"score": 3.2, "highlights": 'total <span class="match">due</span> &amp; paid\n now'}}]}
        if path.startswith("/api/documents/?page_size=1"):
            return {"count": 42}
        if path.startswith("/api/tasks/"):
            return []
        if path == "/api/documents/5/":
            return {"id": 5, "original_file_name": "bill.pdf", "archived_file_name": "2026-10-01 Electricity bill.pdf"}
        raise OSError(path)

    def raw(self, path, data=None, method=None, headers=None, limit=0):
        self.calls.append(("RAW", path, data, headers))
        if path == "/api/documents/post_document/":
            return b'"task-uuid-1"', "application/json"
        return b"%PDF-1.7", "application/pdf"


def test_search_snippet():
    h = FakeHttp()
    r = paperless.Paperless("http://x", "t", h).search("due")
    assert r["count"] == 1 and not r["more"]
    hit = r["results"][0]
    assert hit["id"] == 5 and hit["title"] == "Electricity bill" and hit["created"] == "2026-10-01"
    assert hit["snippet"] == "total due & paid now" and hit["download"] == "/v1/paperless/doc/5/download"
    assert hit["file_name"] == "bill.pdf" and hit["file"] is None  # routes_paperless fills `file` from the index
    assert paperless.Paperless("http://x", "t", h).search("  ") == {"q": "", "count": 0, "results": []}


def test_status_download_upload():
    h = FakeHttp()
    pl = paperless.Paperless("http://x", "t", h)
    assert pl.status() == {"ok": True, "documents": 42, "pending": 0}
    data, ctype, name = pl.download(5)
    assert data.startswith(b"%PDF") and ctype == "application/pdf" and name == "2026-10-01 Electricity bill.pdf"
    assert pl.download(5, original=True)[2] == "bill.pdf" and h.calls[-1][1] == "/api/documents/5/download/?original=true"
    out = pl.upload("scan.pdf", b"%PDF data", title="Scan")
    assert out == {"task": "task-uuid-1", "name": "scan.pdf"}
    _, path, body, headers = h.calls[-1]
    assert headers["Content-Type"].startswith("multipart/form-data") and b'name="document"; filename="scan.pdf"' in body and b"Scan" in body
    try:
        pl.upload("x.pdf", b"")
        raise AssertionError
    except ValueError:
        pass


def test_fetch_to_caches_per_version():
    import tempfile
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from pathlib import Path

    hits = []

    class H(BaseHTTPRequestHandler):
        modified = "2026-11-01T10:00:00Z"

        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802
            hits.append(self.path)
            if self.path == "/api/documents/9/":
                body, ctype = ('{"id": 9, "original_file_name": "a.pdf", "archived_file_name": "A.pdf", "modified": "%s"}' % H.modified).encode(), "application/json"
            elif self.path.startswith("/api/documents/9/download/"):
                body, ctype = b"%PDF" + b"x" * 100_000, "application/pdf"
            else:
                body, ctype = b"{}", "application/json"
            assert self.headers["Authorization"] == "Token t"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        cache = Path(tempfile.mkdtemp()) / "cache"
        pl = paperless.Paperless(f"http://127.0.0.1:{srv.server_address[1]}", "t")
        f, ctype, name = pl.fetch_to(9, False, cache)
        assert f.stat().st_size == 100_004 and ctype == "application/pdf" and name == "A.pdf"
        assert pl.fetch_to(9, False, cache)[0] == f and sum(1 for h in hits if "/download/" in h) == 1  # read from the cache
        H.modified = "2026-11-02T10:00:00Z"  # a new version in Paperless: fetched again, the old copy goes
        f2 = pl.fetch_to(9, False, cache)[0]
        assert f2 != f and not f.exists() and sum(1 for h in hits if "/download/" in h) == 2
        assert pl.fetch_to(9, True, cache)[2] == "a.pdf"
        paperless.prune_cache(cache, max_bytes=150_000)
        assert len(list(cache.glob("*.bin"))) == 1
    finally:
        srv.shutdown()


def test_auth_header():
    pl = paperless.Paperless("http://x/", "tok")
    assert pl.http.headers["Authorization"] == "Token tok" and pl.http.base == "http://x"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} Paperless tests passed")
