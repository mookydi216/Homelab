"""Movies, music, books (R23, R18): the library scan, ids that cannot escape, and ranged streaming.
Run: python test_media_library.py"""
from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

import media_library as ml
from webui_server import WebUI


def tree(d: Path) -> Library:
    (d / "movies" / "Action").mkdir(parents=True)
    (d / "movies" / "Action" / "The.Film.2019.1080p.BluRay.mp4").write_bytes(bytes(range(256)) * 40)
    (d / "movies" / "Action" / "The.Film.2019.1080p.BluRay.srt").write_text("1\n00:00:01,000 --> 00:00:02,500\nHello\n")
    (d / "movies" / "notes.txt").write_text("not a movie")
    (d / "music" / "Artist - Album").mkdir(parents=True)
    (d / "music" / "Artist - Album" / "01 Song.mp3").write_bytes(b"ID3" + b"x" * 100)
    (d / "music" / "Artist - Album" / "cover.jpg").write_bytes(b"\xff\xd8\xff" + b"0" * 10)
    (d / "books").mkdir()
    (d / "books" / "Novel.epub").write_bytes(b"PK\x03\x04epub")
    (d / "secret.txt").write_text("outside")
    return ml.Library({"movies": [str(d / "movies")], "music": [str(d / "music")], "books": [str(d / "books")]})


Library = ml.Library


def test_scan_and_titles() -> None:
    with tempfile.TemporaryDirectory() as t:
        lib = tree(Path(t))
        [film] = lib.scan("movies")
        assert film["title"] == "The Film (2019)" and film["ext"] == "mp4" and film["folder"] == "Action"
        assert "path" not in film and str(t) not in str(film)  # no real paths leave the server
        assert [i["name"] for i in lib.scan("books")] == ["Novel.epub"] and lib.enabled("music")
        assert not ml.Library({}).enabled("movies")


def test_ids_cannot_escape() -> None:
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        lib = tree(d)
        film = lib.scan("movies")[0]
        assert lib.find("movies", film["id"]).name.endswith(".mp4")
        for bad in ("../../secret.txt", "", "0" * 16, "zz", film["id"] + "x"):
            assert lib.find("movies", bad) is None, bad
        assert lib.find("music", film["id"]) is None  # an id belongs to its own kind
        # a link inside the folder that points outside is refused
        try:
            (d / "movies" / "link.mp4").symlink_to(d / "secret.txt")
        except OSError:
            return
        lib.scan("movies", force=True)
        link = next(i for i in lib.scan("movies") if i["name"] == "link.mp4")
        assert lib.find("movies", link["id"]) is None


def test_own_audiobook_sibling_file() -> None:
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        (d / "books").mkdir()
        (d / "books" / "Novel.epub").write_bytes(b"PK\x03\x04epub")
        (d / "books" / "Novel.mp3").write_bytes(b"ID3" + b"x" * 50)
        (d / "books" / "Other.epub").write_bytes(b"PK\x03\x04epub")  # no sibling audio
        lib = ml.Library({"books": [str(d / "books")]})
        items = {i["name"]: i for i in lib.scan("books")}
        assert items["Novel.epub"]["audio_ext"] == "mp3" and items["Novel.epub"]["audio_size"] == 53
        assert "audio_ext" not in items["Other.epub"] and "audio_size" not in items["Other.epub"]
        novel = lib.find("books", items["Novel.epub"]["id"])
        assert lib.audio_for(novel).name == "Novel.mp3"
        other = lib.find("books", items["Other.epub"]["id"])
        assert lib.audio_for(other) is None


def test_m4b_and_the_watch_audiobook_list() -> None:
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        (d / "books" / "Series").mkdir(parents=True)
        (d / "books" / "Novel.epub").write_bytes(b"PK\x03\x04epub")
        (d / "books" / "Novel.m4b").write_bytes(b"\x00\x00\x00\x20ftypM4B " + b"x" * 40)
        (d / "books" / "Series" / "Bare One.m4b").write_bytes(b"\x00\x00\x00\x20ftypM4B " + b"y" * 10)  # no ebook
        (d / "books" / "notes.txt").write_text("a book, not audio")
        lib = ml.Library({"books": [str(d / "books")]})
        # m4b counts as a book's own audiobook, like mp3
        items = {i["name"]: i for i in lib.scan("books")}
        assert items["Novel.epub"]["audio_ext"] == "m4b" and items["Novel.epub"]["audio_size"] == 52
        assert ml.mime_of(Path("x.m4b")) == "audio/mp4"
        # the watch's list: every audio file in the books folders, with or without an ebook
        abs_ = {a["title"]: a for a in lib.audiobooks()}
        assert set(abs_) == {"Novel", "Bare One"}
        assert abs_["Novel"]["has_book"] and not abs_["Bare One"]["has_book"]
        assert abs_["Bare One"]["folder"] == "Series" and abs_["Bare One"]["ext"] == "m4b" and abs_["Bare One"]["size"] == 22
        assert lib.find_audiobook(abs_["Bare One"]["id"]).name == "Bare One.m4b"
        # ids that are not audiobooks (a book's own id, junk, a path) find nothing
        assert lib.find_audiobook(items["Novel.epub"]["id"]) is None
        assert lib.find_audiobook("../../etc/passwd") is None and lib.find_audiobook("") is None
        # a file that left the folder is gone at once
        (d / "books" / "Series" / "Bare One.m4b").unlink()
        assert lib.find_audiobook(abs_["Bare One"]["id"]) is None


def test_audiobook_in_a_folder_below_the_book() -> None:
    """The owner's own layout: the .epub files with an "audiobook" folder beside them."""
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        (d / "books" / "saga" / "saga audiobook").mkdir(parents=True)
        (d / "books" / "elsewhere").mkdir()
        (d / "books" / "saga" / "Heavens river(4).epub").write_bytes(b"PK\x03\x04")
        (d / "books" / "saga" / "saga audiobook" / "Heavens River (4).m4b").write_bytes(b"a" * 30)   # case + space differ
        (d / "books" / "saga" / "Second.epub").write_bytes(b"PK\x03\x04")
        (d / "books" / "saga" / "Second.mp3").write_bytes(b"b" * 7)                       # next to it wins
        (d / "books" / "saga" / "saga audiobook" / "Second.m4b").write_bytes(b"c" * 9)
        (d / "books" / "saga" / "Third.epub").write_bytes(b"PK\x03\x04")
        (d / "books" / "elsewhere" / "Third.m4b").write_bytes(b"d" * 11)                  # same books folder, other branch
        (d / "books" / "saga" / "Alone.epub").write_bytes(b"PK\x03\x04")
        (d / "books" / "saga" / "saga audiobook" / "Some Other Title.m4b").write_bytes(b"e" * 5)
        lib = ml.Library({"books": [str(d / "books")]})
        items = {i["name"]: i for i in lib.scan("books")}
        assert (items["Heavens river(4).epub"]["audio_ext"], items["Heavens river(4).epub"]["audio_size"]) == ("m4b", 30)
        assert (items["Second.epub"]["audio_ext"], items["Second.epub"]["audio_size"]) == ("mp3", 7)
        assert (items["Third.epub"]["audio_ext"], items["Third.epub"]["audio_size"]) == ("m4b", 11)
        assert "audio_ext" not in items["Alone.epub"]                 # a different name is never paired
        book = lib.find("books", items["Heavens river(4).epub"]["id"])
        assert lib.audio_for(book).name == "Heavens River (4).m4b"
        assert lib.audio_for(lib.find("books", items["Second.epub"]["id"])).name == "Second.mp3"
        assert lib.audio_for(lib.find("books", items["Alone.epub"]["id"])) is None
        abs_ = {a["title"]: a for a in lib.audiobooks()}
        assert abs_["Heavens River (4)"]["has_book"] and not abs_["Some Other Title"]["has_book"]


def test_safe_folder_for_collections() -> None:
    with tempfile.TemporaryDirectory() as t:
        root = Path(t) / "books"
        root.mkdir()
        assert ml.Library.safe_folder(root, "") == root  # empty name = the root itself
        assert ml.Library.safe_folder(root, "Dune Series") == root / "Dune Series"
        # a name with path separators / bad characters is sanitized, not refused
        cleaned = ml.Library.safe_folder(root, "Sci-Fi/Fantasy: Vol 1")
        assert root in cleaned.parents and ".." not in cleaned.parts
        for escape in ("..", "../../etc", "/etc/passwd", "../" * 20 + "x", "x/" + "../" * 5 + "etc"):
            try:
                out = ml.Library.safe_folder(root, escape)
            except ValueError:
                continue
            assert out == root or root in out.parents, escape  # never actually outside root


def test_covers_and_subtitles() -> None:
    with tempfile.TemporaryDirectory() as t:
        lib = tree(Path(t))
        song = lib.find("music", lib.scan("music")[0]["id"])
        assert lib.cover_for(song).name == "cover.jpg"
        film = lib.find("movies", lib.scan("movies")[0]["id"])
        assert lib.subtitle_for(film).suffix == ".srt"
        assert ml.srt_to_vtt("1\n00:00:01,000 --> 00:00:02,500\nHi").startswith("WEBVTT\n\n1\n00:00:01.000 --> 00:00:02.500")


async def get(ui: WebUI, path: str, rng: str = "", tunnel: bool = True) -> tuple[int, dict, bytes]:
    hdrs = ([(b"cf-ray", b"1"), (b"cf-connecting-ip", b"203.0.113.9")] if tunnel else []) + ([(b"range", rng.encode())] if rng else [])
    scope = {"type": "http", "method": "GET", "path": path, "headers": hdrs, "client": ("127.0.0.1", 1), "scheme": "https"}
    out: dict = {"body": b"", "headers": {}}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(m):
        if m["type"] == "http.response.start":
            out["status"], out["headers"] = m["status"], {k.decode(): v.decode() for k, v in m["headers"]}
        else:
            out["body"] += m.get("body", b"")

    await ui.handle(scope, receive, send, None)
    return out["status"], out["headers"], out["body"]


def test_ranged_streaming() -> None:
    # Over the home network: through the free tunnel a stream follows the per-kind tunnel rules
    # (test_tunnel_guard.py), which is not what this test is about.
    async def lan(ui: WebUI, path: str, rng: str = "") -> tuple[int, dict, bytes]:
        return await get(ui, path, rng, tunnel=False)

    async def run() -> None:
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            lib = tree(d)
            tickets = ml.Tickets()
            ui = WebUI("pw12345678", "tok", "Homelab", tickets=tickets)
            f = lib.find("movies", lib.scan("movies")[0]["id"])
            raw = f.read_bytes()
            tok = tickets.issue(f, ml.mime_of(f), f.name)
            st, h, body = await lan(ui, f"/ui/m/{tok}")
            assert st == 200 and body == raw and h["accept-ranges"] == "bytes" and h["content-type"] == "video/mp4"
            st, h, body = await lan(ui, f"/ui/m/{tok}", "bytes=100-199")
            assert st == 206 and body == raw[100:200] and h["content-range"] == f"bytes 100-199/{len(raw)}"
            st, h, body = await lan(ui, f"/ui/m/{tok}", "bytes=-50")
            assert st == 206 and body == raw[-50:]
            st, _, body = await lan(ui, f"/ui/m/{tok}", f"bytes={len(raw) + 5}-")
            assert st == 416
            assert (await lan(ui, "/ui/m/not-a-ticket"))[0] == 404
            sub = lib.subtitle_for(f)
            st, h, body = await lan(ui, "/ui/m/" + tickets.issue(sub, "text/vtt", sub.name, "srt"))
            assert st == 200 and body.startswith(b"WEBVTT") and b"00:00:01.000" in body
            # a streamed file can never script the page
            assert "sandbox" in (await lan(ui, f"/ui/m/{tok}"))[1]["content-security-policy"]
            # expired tickets stop working
            short = ml.Tickets(ttl=-1)
            ui.tickets = short
            assert (await lan(ui, "/ui/m/" + short.issue(f, "video/mp4")))[0] == 404
    asyncio.run(run())


def test_lib_files_are_served_only_by_safe_name() -> None:
    async def run() -> None:
        ui = WebUI("pw12345678", "tok", "Homelab")
        here = Path(__file__).resolve().parent
        (here / "vendor_unit_test.js").write_text("console.log(1)")
        try:
            st, h, body = await get(ui, "/ui/lib/unit_test.js")
            assert st == 200 and "javascript" in h["content-type"] and body == b"console.log(1)"
            for bad in ("../webui_server.py", "..%2fwebui_server.py", "unit_test.py", ".hidden.js", "nope.js"):
                assert (await get(ui, "/ui/lib/" + bad))[0] == 404, bad
        finally:
            (here / "vendor_unit_test.js").unlink(missing_ok=True)
    asyncio.run(run())


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print("  ok ", fn.__name__)
    print(f"\n{len(fns)}/{len(fns)} media-library tests passed")
