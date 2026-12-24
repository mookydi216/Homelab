"""Video thumbnails and conversion (I13). Needs ffmpeg + ffprobe; skipped without them.
Run with the agent's venv python:  python test_video.py"""
from __future__ import annotations

import subprocess
import tempfile
import time
from pathlib import Path

import pytest
import video
from library import Library

FFMPEG, FFPROBE = video.tool("ffmpeg"), video.tool("ffprobe")
needs_ffmpeg = pytest.mark.skipif(not (FFMPEG and FFPROBE), reason="ffmpeg/ffprobe not installed")


def make_clip(path: Path, w: int, h: int, seconds: int = 2) -> None:
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size={w}x{h}:rate=10",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", str(seconds), "-c:v", "libx264",
                    "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(path)], check=True)


@needs_ffmpeg
def test_probe_thumbnail_and_convert() -> None:
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        src = d / "holiday.mov"
        make_clip(src, 3840, 2160)
        info = video.probe(src, FFPROBE)
        assert info["width"] == 3840 and info["height"] == 2160 and 1.5 < info["duration"] < 2.5, info

        thumb = d / "t.jpg"
        video.thumbnail(src, thumb, 320, FFMPEG, FFPROBE)
        assert thumb.read_bytes()[:2] == b"\xff\xd8"  # a JPEG

        lib = Library(d / "thumbs")
        assert lib.thumbnail(src, 320, FFMPEG, FFPROBE)[:2] == b"\xff\xd8"
        try:
            lib.thumbnail(d / "nothing.mp4", 320, None)
            raise AssertionError("no file")
        except OSError:
            pass

        seen = []
        dst = video.output_name(src, 1080)
        assert dst.name == "holiday 1080p.mp4"
        video.convert(src, dst, 1080, FFMPEG, info["duration"], seen.append)
        out = video.probe(dst, FFPROBE)
        assert (out["width"], out["height"]) == (1920, 1080), out
        assert seen and seen[-1] == 1.0 and all(0 <= f <= 1 for f in seen)
        assert src.exists() and not dst.with_name(dst.name + ".part").exists()
        assert video.output_name(src, 1080).name == "holiday 1080p (2).mp4"  # never overwrites

        small = d / "small.mp4"
        make_clip(small, 640, 360, 1)
        video.convert(small, d / "small 1080p.mp4", 1080, FFMPEG, 1.0)
        assert video.probe(d / "small 1080p.mp4", FFPROBE)["height"] == 360  # never upscaled


@needs_ffmpeg
def test_a_broken_file_fails_cleanly() -> None:
    with tempfile.TemporaryDirectory() as d:
        bad = Path(d) / "bad.mp4"
        bad.write_bytes(b"not a video")
        for fn in (lambda: video.probe(bad, FFPROBE), lambda: video.thumbnail(bad, Path(d) / "t.jpg", 320, FFMPEG),
                   lambda: video.convert(bad, Path(d) / "out.mp4", 720, FFMPEG, 1.0)):
            try:
                fn()
                raise AssertionError("should fail")
            except video.VideoError:
                pass
        assert not (Path(d) / "out.mp4").exists() and not (Path(d) / "out.mp4.part").exists()


def test_jobs_report_progress_to_their_owner_only() -> None:
    jobs = video.Jobs()

    def work(progress):  # noqa: ANN001, ANN202
        progress(0.5)
        time.sleep(0.2)
        return "clip 720p.mp4"

    jid = jobs.start("anna", work)
    assert jobs.get(jid, "bob") is None
    for _ in range(50):
        if jobs.get(jid, "anna")["state"] == "done":
            break
        time.sleep(0.05)
    assert jobs.get(jid, "anna") == {**jobs.get(jid, "anna"), "state": "done", "progress": 1.0, "dst": "clip 720p.mp4"}
    failed = jobs.start("anna", lambda p: (_ for _ in ()).throw(video.VideoError("disk full")))
    for _ in range(50):
        if jobs.get(failed, "anna")["state"] != "running":
            break
        time.sleep(0.05)
    assert jobs.get(failed, "anna")["state"] == "failed" and jobs.get(failed, "anna")["error"] == "disk full"


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    if not (FFMPEG and FFPROBE):
        tests = [test_jobs_report_progress_to_their_owner_only]
        print("  (ffmpeg not installed: only the job tests run)")
    for t in tests:
        t()
        print(f"  ok  {t.__name__}")
    print(f"\n{len(tests)} video tests passed")
