"""Tests for subtitles.py (the subliminal download itself is stood in for) - run: python test_subtitles.py"""
from __future__ import annotations

import tempfile
from pathlib import Path

import media_library
import subtitles as subs


def _films():
    d = Path(tempfile.mkdtemp())
    a = d / "Up (2009)" / "Up (2009).mkv"
    b = d / "Cars (2006)" / "Cars (2006).mkv"
    for f in (a, b):
        f.parent.mkdir(parents=True)
        f.write_bytes(b"v")
    (b.parent / "Cars (2006).pt.srt").write_text("1")
    (b.parent / "Cars (2006).en.srt").write_text("1")
    return d, a, b


def test_missing_and_tagged_lookup():
    d, a, b = _films()
    assert subs.missing(a) == ["pt", "en"] and subs.missing(b) == []
    (a.parent / "Up (2009).pt-BR.srt").write_text("1")
    assert subs.missing(a) == ["en"]
    lib = media_library.Library({"movies": [str(d)]})
    assert lib.subtitle_for(a).name == "Up (2009).pt-BR.srt" and lib.subtitle_for(b).name == "Cars (2006).pt.srt"


def test_fetcher_one_retry_and_off():
    d, a, b = _films()
    calls = []

    def fake(video, langs, creds):
        calls.append((video.name, tuple(langs)))
        if video == a and "en" in langs:
            (a.parent / "Up (2009).en.srt").write_text("1")
            return ["en"]
        return []
    f = subs.Fetcher(d / "s.json", lambda: [a, b], fetch_fn=fake)
    assert f.due() == [a]
    r = f.tick()
    assert calls == [("Up (2009).mkv", ("pt", "en"))] and r["got"] == ["en"] and r["missing"] == ["pt"] and r["has"] == ["en"]
    assert f.due() == [] and f.tick() is None  # tried: not again for a week
    assert f.due(now=r["t"] + 8 * 86400) == [a]
    f.set_enabled(False)
    assert subs.Fetcher(d / "s.json", lambda: [a]).enabled is False and f.tick() is None


def test_fetch_errors_are_recorded():
    d, a, _ = _films()
    f = subs.Fetcher(d / "s.json", lambda: [a], fetch_fn=lambda v, l, c: 1 / 0)
    r = f.one(a)
    assert "division" in r["error"] and f.status(a)["error"]


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} subtitle tests passed")
