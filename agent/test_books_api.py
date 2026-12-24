"""Book reader plumbing: accounts need the `books` switch, the reader page and bundled libraries are in place.
Run: python test_books_api.py"""
import re
from pathlib import Path

from webui_server import account_api_allowed

HERE = Path(__file__).resolve().parent


def test_books_permission():
    assert account_api_allowed("/v1/books/state", ["books"], "PUT")
    assert not account_api_allowed("/v1/books/state", ["view"], "GET")
    assert not account_api_allowed("/v1/books/../notes", ["books"], "GET")


def test_reader_page_and_libs_are_bundled():
    assert (HERE / "webui_reader.html").is_file()
    for f in HERE.glob("vendor_*.js"):  # every relative import resolves to a bundled file (tts is optional, on demand)
        for m in re.finditer(r"""(?:from|import)\s*\(?\s*['"]\./([^'"]+)['"]""", f.read_text(encoding="utf-8")):
            assert (HERE / f"vendor_{m.group(1)}").is_file() or m.group(1) == "tts.js", (f.name, m.group(1))
    assert (HERE / "vendor_pdf.worker.mjs").is_file() and (HERE / "vendor_foliate-LICENSE.txt").is_file()


def test_series_decoration_and_decimal_order():
    """The shelf gets series/order without moving a file (reading positions key on the item id)."""
    import server_app
    server_app.load_routes()
    import book_meta
    import routes_library as rl

    assert book_meta._number("3") == 3
    assert book_meta._number("3.5") == 3.5
    assert book_meta._number("bad") == ""
    assert book_meta._number(True) == ""
    old = book_meta._CACHE
    book_meta._CACHE = {
        "a": {"title": "", "author": "", "series": "Bobiverse", "number": 3},
        "b": {"title": "", "author": "", "series": "Bobiverse", "number": 3.5},
    }
    try:
        rows = [{"id": "a", "title": "All These Worlds"}, {"id": "b", "title": "Trouble"},
                {"id": "c", "title": "Unsorted"}]
        out = rl._decorate_books(rows)
        assert out[0]["series"] == "Bobiverse" and out[0]["number"] == 3
        assert out[1]["number"] == 3.5
        assert "series" not in out[2] and "number" not in out[2]
        assert "number" not in rows[0]  # the scan cache must not be mutated
    finally:
        book_meta._CACHE = old


def test_book_reader_audio_place_accepts_book_id(monkeypatch):
    """The phone starts a sibling audiobook by book id; its place must not 404 (owner report 2026-11-27)."""
    import server_app
    server_app.load_routes()
    import routes_library as rl

    old = rl._AUDIO_BOOK.copy()
    rl._AUDIO_BOOK.clear()
    monkeypatch.setattr(rl.library, "find_audiobook", lambda aid: None)
    monkeypatch.setattr(rl.library, "find", lambda kind, iid: object() if (kind, iid) == ("books", "book1") else None)
    try:
        assert rl._place_key("book1") == "book1", "the book id is already the shared reading-place key"
        assert rl._place_key("book1") == "book1"  # the second call uses the bounded cache
        try:
            rl._place_key("missing")
            raise AssertionError("a missing id must still be rejected")
        except Exception as e:
            assert getattr(e, "status_code", None) == 404
    finally:
        rl._AUDIO_BOOK.clear()
        rl._AUDIO_BOOK.update(old)


def test_library_upload_in_pieces(tmp_path):
    import asyncio
    from fastapi import HTTPException
    import server_app
    server_app.load_routes()
    import routes_library as rl
    from media_library import Library
    old = rl.library
    rl.library = Library({"music": [str(tmp_path)]})

    class Req:
        def __init__(self, body, headers=None):
            self.body_, self.headers = body, headers or {}

        async def body(self):
            return self.body_

    up = lambda body, **kw: asyncio.run(rl.library_upload(Req(body), "music", **kw))  # noqa: E731
    try:
        assert up(b"abc", name="a.mp3", offset=0, total=6, folder="Album")["done"] is False
        assert up(b"def", name="a.mp3", offset=3, total=6, folder="Album")["done"] is True
        assert (tmp_path / "Album" / "a.mp3").read_bytes() == b"abcdef"
        assert up(b"x", name="L" * 300 + ".mp3", offset=0, total=1)["done"] is True  # a very long name is shortened
        assert any(len(p.name) <= 120 and p.suffix == ".mp3" for p in tmp_path.iterdir())
        for bad in ({"name": "evil.exe"}, {"name": "a.mp3", "folder": "../x"}):
            try:
                up(b"x", **{"offset": 0, "total": 1, **bad})
                raise AssertionError("accepted " + str(bad))
            except HTTPException as e:
                assert e.status_code == 400
        try:
            asyncio.run(rl.library_upload(Req(b"x", {"x-profile-session": "s"}), "music", name="a.mp3", offset=0, total=1))
            raise AssertionError("account allowed")
        except HTTPException as e:
            assert e.status_code == 403
    finally:
        rl.library = old


def test_library_rename_and_delete(tmp_path):
    import asyncio
    from fastapi import HTTPException
    import server_app
    server_app.load_routes()
    import routes_library as rl
    from media_library import Library
    old = rl.library
    (tmp_path / "Old Name.epub").write_bytes(b"x")
    rl.library = Library({"books": [str(tmp_path)]})

    class Req:
        headers: dict = {}

    try:
        iid = rl.library.scan("books", True)[0]["id"]
        assert asyncio.run(rl.library_rename(Req(), "books", iid, {"name": "New/Name"}))["name"] == "New_Name.epub"
        assert (tmp_path / "New_Name.epub").is_file()
        iid = rl.library.scan("books", True)[0]["id"]
        asyncio.run(rl.library_delete(Req(), "books", iid))
        assert not (tmp_path / "New_Name.epub").exists() and (tmp_path / ".trash" / "New_Name.epub").is_file()
        assert rl.library.scan("books", True) == []
        try:
            asyncio.run(rl.library_delete(Req(), "books", "0" * 16))
            raise AssertionError("deleted a missing item")
        except HTTPException as e:
            assert e.status_code == 404
    finally:
        rl.library = old


def test_open_books_search_and_get(tmp_path, monkeypatch):
    import asyncio
    from fastapi import HTTPException
    import server_app
    server_app.load_routes()
    import routes_library as rl
    import open_books
    from media_library import Library
    (tmp_path / "Books").mkdir()
    monkeypatch.setattr(rl, "library", Library({"books": [str(tmp_path / "Books")]}))
    monkeypatch.setattr(open_books, "search", lambda q: [{"source": "gutenberg", "id": "1", "title": "T", "author": "A"}])

    def fake_fetch(source, ident, title, author, folder):
        folder.mkdir(parents=True, exist_ok=True)
        f = folder / "T -- A.epub"
        f.write_bytes(b"PK" + b"x" * 3000)
        return f
    monkeypatch.setattr(open_books, "fetch", fake_fetch)

    class Req:
        def __init__(self, headers=None):
            self.headers = headers or {}

    class Scan:
        async def scan_file(self, path, run):
            return {"ok": True, "infected": None}
    monkeypatch.setattr(rl, "scanner", Scan())
    assert asyncio.run(rl.books_open_search(Req(), "pride"))["results"][0]["title"] == "T"
    got = asyncio.run(rl.books_open_get(Req(), {"source": "gutenberg", "id": "1", "title": "T", "author": "A"}))
    assert got["name"] == "T -- A.epub" and (tmp_path / "Books" / "Downloaded" / "T -- A.epub").is_file()
    for call in (lambda: asyncio.run(rl.books_open_search(Req({"x-profile-session": "s"}), "pride")),
                 lambda: asyncio.run(rl.books_open_get(Req({"x-profile-session": "s"}), {}))):
        try:
            call()
            raise AssertionError("an account must not add books")
        except HTTPException as e:
            assert e.status_code == 403
