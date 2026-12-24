"""Run: python test_tunnel_guard.py"""

from __future__ import annotations

import tunnel_guard as g


def test_blocks_heavy() -> None:
    for m, p, q in [
        ("POST", "/v1/sync/chunk", b"path=a/b.jpg&offset=0&total=9"),
        ("GET", "/v1/cloud/read", b"path=Movies/film.mkv&offset=0"),
        ("GET", "/v1/webfiles/download", b"share=x&path=a/b.MP4"),
        ("GET", "/v1/cloud/zip", b"path=Photos"),
        ("POST", "/v1/library/video/upload", b"name=a"),
        ("POST", "/v1/media/video/convert", b""),
        ("GET", "/ui/m/abc123", b""),
        ("POST", "/v1/camera/download", b""),
        ("GET", "/v1/albums/1/read", b"path=a/b.jpg"),
    ]:
        assert g.refuse(m, p, q), (m, p)
    assert g.refuse("POST", "/v1/notes/save", b"", g.BODY_MAX + 1)


def test_allows_light() -> None:
    for m, p, q in [
        ("GET", "/v1/overview", b""),
        ("GET", "/v1/media/library", b"offset=0"),
        ("GET", "/v1/media/thumb", b"path=a/b.jpg&size=320"),
        ("GET", "/v1/photos/3/thumb", b""),
        ("GET", "/v1/cloud/read", b"path=Notes/todo.txt"),
        ("GET", "/v1/albums", b""),
        ("GET", "/v1/albums/1/media", b"offset=0"),
        ("GET", "/v1/albums/1/thumb", b""),
        ("POST", "/v1/sync/check", b""),
    ]:
        assert g.refuse(m, p, q) == "", (m, p)


def test_kinds_can_be_switched() -> None:
    saved = set(g.allowed)
    try:
        g.set_allowed(["books", "documents", "photos", "sync"])
        assert g.refuse("POST", "/v1/sync/chunk", b"path=a/b.jpg&offset=0&total=9") == ""
        assert g.refuse("GET", "/v1/cloud/read", b"path=Books/novel.pdf&offset=0") == ""
        assert "archives" in g.refuse("GET", "/v1/cloud/zip", b"path=Photos")
        assert g.refuse("GET", "/v1/cloud/read", b"path=music/a.mp3&offset=0").startswith("heavy-over-tunnel")
        for m, p, q in [("POST", "/v1/sync/chunk", b"path=Camera/clip.MP4&offset=0"), ("GET", "/v1/cloud/read", b"path=f.mkv&offset=0"),
                        ("GET", "/ui/m/abc", b""), ("POST", "/v1/media/video/convert", b""), ("POST", "/v1/library/video/upload", b"name=a")]:
            assert g.refuse(m, p, q).startswith("video-over-tunnel"), (m, p)
        # the watch downloading an audiobook follows the audio rule; listing them is always fine
        assert "audio" in g.refuse("GET", "/v1/audiobooks/0123456789abcdef/read", b"offset=0&length=1048576")
        assert g.refuse("GET", "/v1/audiobooks", b"") == ""
        assert g.refuse("GET", "/v1/cloud/read", b"path=Books/novel.m4b&offset=0").startswith("heavy-over-tunnel")  # m4b is audio
        g.set_allowed(["books", "documents", "audio"])
        assert g.refuse("GET", "/v1/audiobooks/0123456789abcdef/read", b"offset=0&length=1048576") == ""
        g.set_allowed(["books", "documents", "photos", "sync"])
        assert g.refuse("POST", "/v1/notes/save", b"", g.BODY_MAX * 3)          # "big" is not allowed
        g.set_allowed(["big", "videos"])
        assert g.refuse("POST", "/v1/notes/save", b"", g.BODY_MAX * 3) == ""
        assert g.refuse("GET", "/v1/cloud/read", b"path=f.mkv&offset=0") == ""   # videos switched on
        assert not g.answer_too_big(50 * 1024 * 1024)
    finally:
        g.set_allowed(saved)


def test_defaults_and_parsing() -> None:
    assert g.parse_allowed(None) == {"books", "documents"}
    assert g.parse_allowed(None, legacy_heavy=True) == set(g.CATEGORIES) - {"videos"}   # old tunnel_heavy = "on"
    assert g.parse_allowed("photos, Audio ,nonsense") == {"photos", "audio"}
    assert g.parse_allowed("none") == set()
    assert g.parse_allowed(["books"]) == {"books"}
    rows = {r["id"]: r for r in g.settings()}
    assert rows["books"]["default"] and not rows["videos"]["default"]


def test_big_books_pass_but_unknown_big_answers_do_not() -> None:
    saved = set(g.allowed)
    try:
        g.set_allowed(["books"])
        assert not g.answer_too_big(30 * 1024 * 1024, "/v1/cloud/read", b"path=Books/atlas.pdf")
        assert g.answer_too_big(30 * 1024 * 1024, "/v1/cloud/read", b"path=Photos/a.jpg")
        assert g.answer_too_big(30 * 1024 * 1024, "/v1/something", b"")
        assert g.name_refused("trip.mp4") and not g.name_refused("novel.epub") and not g.name_refused("README")
    finally:
        g.set_allowed(saved)


def test_is_tunnel() -> None:
    assert g.is_tunnel({"headers": [(b"CF-Ray", b"1")]})
    assert not g.is_tunnel({"headers": [(b"host", b"x")]})
    assert g.answer_too_big(5 * 1024 * 1024) and not g.answer_too_big(1000)


if __name__ == "__main__":
    test_blocks_heavy(); test_allows_light(); test_kinds_can_be_switched(); test_defaults_and_parsing(); test_big_books_pass_but_unknown_big_answers_do_not(); test_is_tunnel(); print("ok")


def test_games_never_over_tunnel():
    import tunnel_guard as tg
    old = set(tg.allowed)
    try:
        tg.set_allowed(list(tg.CATEGORIES))  # even with EVERY kind allowed
        for p in ("/v1/retro/roms/upload", "/v1/retro/roms/download", "/v1/retro/bios/upload", "/v1/retro/bios/download"):
            assert tg.refuse("POST", p, b"system=psx&name=Game.chd", 10).startswith("games-over-tunnel")
        assert tg.refuse("POST", "/v1/retro/saves/put", b"slot=psx/Game.srm", 1000) == ""
    finally:
        tg.allowed = old
