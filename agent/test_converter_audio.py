"""Tests for the multi-file audio joiner / audiobook editor - run: python test_converter_audio.py"""
from __future__ import annotations

import subprocess
import tempfile
import time
from pathlib import Path

import converter as c


def test_multi_targets():
    """Two or more audio files offer both the chaptered M4B and the joined MP3."""
    real = c.tools
    c.tools = lambda: {"ffmpeg": True, "ffprobe": True, "qpdf": False, "pillow": True}
    try:
        ops = c.multi_ops(["m4a", "mp3"])
        assert any(o["op"] == "audiobook" and o["to"] == "m4b" for o in ops)
        assert any(o["op"] == "audiobook" and o["to"] == "mp3" for o in ops)
        assert c.multi_ops(["mp3"]) == [] and c.multi_ops(["pdf", "mp3"]) == []
        conv = c.Converter(Path(tempfile.mkdtemp()))
        assert conv.check(["mp3", "m4a"], "m4b", "audiobook") == "audiobook"
        assert conv.check(["mp3", "m4a"], "mp3", "audiobook") == "audiobook"
    finally:
        c.tools = real


def test_chapter_order_and_names():
    """The phone's ↑/↓ buttons and edited chapter names reach the FFMETADATA, and MP3 uses the MP3 codec."""
    tmp = Path(tempfile.mkdtemp())
    conv = c.Converter(tmp)
    conv._probe = lambda p: {"duration": 10.0, "streams": []}
    seen: list[list[str]] = []
    conv._exec = lambda j, cmd, timeout, work, total: seen.append(cmd)  # no ffmpeg needed
    files = [c.Source(Path("01-intro.m4a"), "01-intro.m4a"), c.Source(Path("02-body.m4a"), "02-body.m4a")]
    job = c.Job("j", files, "mp3", "audiobook", {"title": "My Book", "author": "Me", "sort": False,
                                                 "order": ["02-body.m4a", "01-intro.m4a"],
                                                 "chapter_titles": ["The middle", "The start"]}, "owner", None)
    out = conv._audiobook(job, tmp, "My Book.mp3")
    assert out.name == "My Book.mp3"
    meta = (tmp / "chapters.txt").read_text(encoding="utf-8")
    assert "title=My Book" in meta and "artist=Me" in meta
    assert meta.index("title=The middle") < meta.index("title=The start")
    assert "file '" + str(files[1].path) + "'" in (tmp / "list.txt").read_text(encoding="utf-8")
    assert any(x == "libmp3lame" for x in seen[0]), seen[0]


def test_video_to_audio():
    """A real mp4 -> mp3 conversion (the bundled portable ffmpeg makes this work on Windows too)."""
    if not c.tools()["ffmpeg"]:
        print("  skip  video -> audio (ffmpeg not installed)")
        return
    assert any(x["to"] == "mp3" for x in c.targets("mp4"))
    tmp = Path(tempfile.mkdtemp(prefix="homelab-video-audio-"))
    src = tmp / "clip.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc=duration=1:size=160x120:rate=10", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=1", "-shortest", "-c:v", "libx264", "-c:a", "aac", str(src)], check=True)
    conv = c.Converter(tmp / "work")
    j = conv.submit([c.Source(src, src.name)], "mp3", "", owner="test")
    for _ in range(120):
        j = conv.get(j.id)
        if j.status in ("done", "failed", "cancelled"):
            break
        time.sleep(0.25)
    assert j.status == "done", f"{j.status}: {j.error}"
    assert Path(j.result).is_file() and Path(j.result).stat().st_size > 0


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} converter audio tests passed")
