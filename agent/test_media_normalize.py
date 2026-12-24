"""Tests for the post-import media normalizer - run: pytest -q test_media_normalize.py"""
from __future__ import annotations

import os
import tempfile
import threading
import time
from pathlib import Path

import media_normalize as mn


def _setup(tmp: Path, cfg: dict | None = None) -> tuple[mn.MediaNormalizer, Path]:
    root = tmp / "TV" / "Show" / "Season 01"
    root.mkdir(parents=True)
    options = {"roots": [str(tmp / "TV")], "movie_roots": [str(tmp / "Movies")], "min_bytes": 100,
               "movie_min_bytes": 100, "settle_seconds": 0,
               "threads": 1, "timeout": 30}
    options.update(cfg or {})
    return mn.MediaNormalizer(tmp / "state.json", options), root


def _video(root: Path, name: str = "Show - S01E01.mkv", size: int = 1000) -> Path:
    p = root / name
    p.write_bytes(b"x" * size)
    old = time.time() - 3600
    os.utime(p, (old, old))
    return p


def _probe_for(src: Path, before: dict, after: dict):
    def probe(path: Path) -> dict:
        return after if "homelab-normalizing" in path.name else before
    return probe


def _runner_write(data: bytes):
    def run(cmd: list[str], timeout: int) -> None:
        Path(cmd[-1]).write_bytes(data)
    return run


def test_command_uses_low_priority_h264_crf24_and_keeps_all_tracks(tmp_path):
    n, root = _setup(tmp_path)
    src, out = root / "a.mkv", root / "a.homelab-normalizing.mkv"
    cmd = n.command(src, out)
    assert "ffmpeg" in cmd and "-crf" in cmd and "24" in cmd
    assert "libx264" in cmd and "-c:v" in cmd and "h264" not in " ".join(cmd[:2])
    # MKV keeps every audio (dub + original), every subtitle and the fonts ASS subtitles need.
    assert "0:a?" in cmd and "0:s?" in cmd and "0:t?" in cmd
    assert "-c:s" in cmd and "-c:t" in cmd
    assert "-maxrate" in cmd and "8000000" in cmd  # owner: <= 8 Mbps
    assert str(out) == cmd[-1]


def test_mp4_keeps_first_audio_and_subtitle_only(tmp_path):
    n, root = _setup(tmp_path)
    cmd = n.command(root / "a.mp4", root / "a.homelab-normalizing.mp4")
    assert "0:a:0?" in cmd and "0:s:0?" in cmd and "0:t?" not in cmd and "mov_text" in cmd


def test_film_profile_keeps_4k_and_uses_hevc(tmp_path):
    n, _ = _setup(tmp_path)
    film = tmp_path / "Movies" / "Film (2026)"
    film.mkdir(parents=True)
    src = _video(film, "Film.mkv")
    prof = n.profile(src)
    assert prof["name"] == "film" and prof["height"] == 2160 and prof["codec"] == "hevc"
    cmd = n.command(src, film / "x.mkv", prof, {"height": 2160, "pix_fmt": "yuv420p10le",
                                                    "transfer": "smpte2084", "primaries": "bt2020"})
    assert "libx265" in cmd and "yuv420p10le" in cmd and "libx264" not in cmd
    params = cmd[cmd.index("-x265-params") + 1]
    assert "hdr10=1" in params and "vbv-maxrate=16000" in params and "colorprim=bt2020" in params


def test_uhd_marker_gives_a_series_the_film_profile(tmp_path):
    n, root = _setup(tmp_path)
    src = _video(root)
    assert n.profile(src)["name"] == "series"
    (root.parent / mn.UHD_MARKER).write_text("4K compact\n")
    assert n.profile(src)["name"] == "film"


def test_big_h264_episode_is_reencoded_but_efficient_one_is_kept(tmp_path):
    n, root = _setup(tmp_path)
    prof = n.profile(_video(root))
    assert not n._already_small({"codec": "h264", "height": 1080, "bps": 8_300_000}, prof)  # 1.5 GB / 24 min
    assert n._already_small({"codec": "h264", "height": 1080, "bps": 2_000_000}, prof)
    assert n._already_small({"codec": "hevc", "height": 1080, "bps": 3_000_000}, prof)
    assert not n._already_small({"codec": "h264", "height": 2160, "bps": 2_000_000}, prof)


def test_failed_encode_is_remembered_and_not_retried(tmp_path):
    before = {"codec": "hevc", "height": 1080, "duration": 100.0, "bytes": 1000, "bps": 80_000_000}
    too_big = {"codec": "h264", "height": 1080, "duration": 100.0, "bytes": 980, "bps": 78_400}
    n, root = _setup(tmp_path)
    src = _video(root, size=1000)
    calls = []
    n._probe_fn = _probe_for(src, before, too_big)

    def run(cmd, timeout):
        calls.append(1)
        Path(cmd[-1]).write_bytes(b"z" * 980)
    n._runner = run
    n.tick()
    assert n.peek(10)[0] == [] and n.data["items"][str(src)]["failed"]
    n.tick()
    assert len(calls) == 1 and src.read_bytes() == b"x" * 1000


def test_continuous_pass_converts_the_whole_backlog(tmp_path):
    before = {"codec": "hevc", "height": 1080, "duration": 100.0, "bytes": 1000, "bps": 80_000_000}
    after = {"codec": "h264", "height": 1080, "duration": 100.0, "bytes": 600, "bps": 48_000}
    n, root = _setup(tmp_path)
    eps = [_video(root, f"Show - S01E0{i}.mkv") for i in range(1, 4)]
    n._probe_fn = lambda p: after if "homelab-normalizing" in p.name else before
    n._runner = _runner_write(b"y" * 600)
    out = n.tick()
    assert len(out["results"]) == 3 and all(e.read_bytes() == b"y" * 600 for e in eps)


def test_stale_temp_file_from_an_interrupted_encode_is_replaced(tmp_path):
    before = {"codec": "hevc", "height": 1080, "duration": 100.0, "bytes": 1000, "bps": 80_000_000}
    after = {"codec": "h264", "height": 1080, "duration": 100.0, "bytes": 600, "bps": 48_000}
    n, root = _setup(tmp_path)
    src = _video(root)
    (root / (src.stem + ".homelab-normalizing.mkv")).write_bytes(b"partial")
    n._probe_fn = _probe_for(src, before, after)
    n._runner = _runner_write(b"y" * 600)
    assert n.tick()["ok"] and src.read_bytes() == b"y" * 600


def test_verified_encode_replaces_original_and_records_it(tmp_path):
    before = {"codec": "hevc", "height": 1080, "duration": 100.0, "bytes": 1000, "bps": 80_000_000}
    after = {"codec": "h264", "height": 1080, "duration": 100.0, "bytes": 600, "bps": 48_000}
    n, root = _setup(tmp_path)
    src = _video(root, size=1000)
    n._probe_fn = _probe_for(src, before, after)
    n._runner = _runner_write(b"y" * 600)
    out = n.tick()
    assert out["ok"] and out["results"][0]["saved"] == 400
    assert src.read_bytes() == b"y" * 600
    assert not list(root.glob("*homelab-normalizing*"))
    assert str(src) in n.data["items"] and n.data["runs"][-1]["to"] == 600


def test_a_file_replaced_or_deleted_during_the_encode_is_left_alone(tmp_path):
    before = {"codec": "hevc", "height": 1080, "duration": 100.0, "bytes": 1000, "bps": 80_000_000}
    after = {"codec": "h264", "height": 1080, "duration": 100.0, "bytes": 600, "bps": 48_000}
    n, root = _setup(tmp_path)
    a, b = _video(root, "A - S01E01.mkv"), _video(root, "B - S01E01.mkv")
    n._probe_fn = lambda p: after if "homelab-normalizing" in p.name else before

    def run(cmd, timeout):
        Path(cmd[-1]).write_bytes(b"y" * 600)
        if "A - " in cmd[-1]:
            a.write_bytes(b"better release" * 200)      # Sonarr's upgrade arrives meanwhile
        else:
            b.unlink()
    n._runner = run
    out = n.tick()
    assert not out["ok"] and a.read_bytes().startswith(b"better") and not b.exists()
    assert not list(root.glob("*homelab-normalizing*")) and str(a) not in n.data["items"]


def test_unverified_encode_leaves_original_untouched(tmp_path):
    before = {"codec": "hevc", "height": 1080, "duration": 100.0, "bytes": 1000, "bps": 80_000_000}
    too_big = {"codec": "h264", "height": 1080, "duration": 100.0, "bytes": 980, "bps": 78_400}
    n, root = _setup(tmp_path)
    src = _video(root, size=1000)
    n._probe_fn = _probe_for(src, before, too_big)
    n._runner = _runner_write(b"z" * 980)
    out = n.tick()
    assert not out["ok"] and "smaller enough" in out["skipped"][0]
    assert src.read_bytes() == b"x" * 1000
    assert n.data["items"][str(src)].get("failed") and not list(root.glob("*homelab-normalizing*"))


def test_already_small_h264_is_skipped_without_encoding(tmp_path):
    small = {"codec": "h264", "height": 1080, "duration": 100.0, "bytes": 1000, "bps": 80_000}
    n, root = _setup(tmp_path, {"max_video_bps": 8_000_000})
    src = _video(root, size=1000)
    called = []
    n._probe_fn = lambda p: small
    n._runner = lambda cmd, timeout: called.append(cmd)
    out = n.tick()
    assert not out["ok"] and "target bitrate" in out["skipped"][0]
    assert not called and src.read_bytes() == b"x" * 1000


def test_busy_tick_never_waits(tmp_path):
    """A real pass holds the lock on another thread; a later tick must report busy immediately."""
    n, root = _setup(tmp_path)
    _video(root)
    held, release = threading.Event(), threading.Event()

    def hold():
        n._lock.acquire()
        held.set()
        release.wait(5)
        n._lock.release()

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    assert held.wait(5)
    result = {}

    def call():
        t0 = time.monotonic()
        result.update(n.tick(), waited=time.monotonic() - t0)

    caller = threading.Thread(target=call, daemon=True)
    caller.start()
    caller.join(2)
    release.set()
    holder.join(2)
    assert not caller.is_alive(), "tick waited behind a running encode"
    assert result["reason"] == "busy" and result["busy"] is True and result["waited"] < 0.2


def test_high_quality_marker_skips_even_an_explicit_path(tmp_path):
    """The in-app Higher quality opt-in leaves a marker: no backlog tick or manual run may shrink it."""
    before = {"codec": "hevc", "height": 1080, "duration": 100.0, "bytes": 1000, "bps": 80_000_000}
    after = {"codec": "h264", "height": 1080, "duration": 100.0, "bytes": 600, "bps": 48_000}
    n, root = _setup(tmp_path)
    src = _video(root, size=1000)
    (root.parent / mn.HQ_MARKER).write_text("Higher quality\n")
    n._probe_fn = _probe_for(src, before, after)
    n._runner = _runner_write(b"y" * 600)
    assert n.peek(10)[0] == []
    assert not n.tick(path=str(src))["ok"]
    assert src.read_bytes() == b"x" * 1000


def test_manual_path_must_be_inside_media_root(tmp_path):
    before = {"codec": "hevc", "height": 1080, "duration": 100.0, "bytes": 1000, "bps": 80_000_000}
    n, _ = _setup(tmp_path)
    outside = _video(tmp_path, "outside.mkv")
    n._probe_fn = lambda p: before
    n._runner = _runner_write(b"y" * 600)
    out = n.tick(path=str(outside))
    assert not out["ok"] and "configured media roots" in out["skipped"][0]
    assert outside.read_bytes() == b"x" * 1000


def test_encode_pauses_while_someone_is_watching(tmp_path, monkeypatch):
    """A real child process is stopped while pause_check() says someone watches, then finishes."""
    import sys
    n, root = _setup(tmp_path)
    calls = {"n": 0}

    def watching():
        calls["n"] += 1
        return calls["n"] == 1   # watching at the first check only
    n.pause_check = watching
    monkeypatch.setattr(mn.time, "monotonic", (lambda real=mn.time.monotonic: (lambda: real() * 10))())
    n._run([sys.executable, "-c", "import time; time.sleep(3)"], 60)
    assert calls["n"] >= 2 and n.paused is False


def test_killed_encode_is_retried_not_marked_failed(tmp_path):
    """An encode killed by a signal (OOM killer, agent stop) must not be remembered as 'cannot shrink'."""
    import sys
    before = {"codec": "hevc", "height": 1080, "duration": 100.0, "bytes": 1000, "bps": 80_000_000}
    n, root = _setup(tmp_path)
    src = _video(root)
    n._probe_fn = lambda p: before
    n.pause_check = lambda: False
    n.command = lambda s, o, prof=None, info=None: [sys.executable, "-c", "import os,signal; os.kill(os.getpid(), signal.SIGKILL)"]
    out = n.tick()
    assert not out["ok"] and "Interrupted" in out["skipped"][0]
    assert str(src) not in n.data["items"] and n.peek(10)[0]   # still queued for the next pass


def test_old_restart_failures_are_forgotten_on_load(tmp_path):
    import json
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"items": {"/x.mkv": {"failed": "ffmpeg failed (255): [aac] Qavg: 1"},
                                           "/y.mkv": {"failed": "not smaller enough"}}, "runs": []}))
    n = mn.MediaNormalizer(state, {"roots": [str(tmp_path)], "movie_roots": [str(tmp_path / "M")]})
    assert "/x.mkv" not in n.data["items"] and "/y.mkv" in n.data["items"]


def test_gpu_command_keeps_every_track_and_uses_vaapi(tmp_path):
    n, root = _setup(tmp_path, {"hwaccel": "vaapi"})
    src = _video(root)
    info = {"height": 1080, "pix_fmt": "yuv420p10le"}
    cmd = n.hw_command(src, root / "o.mkv", n.profile(src), info, True)
    assert "h264_vaapi" in cmd and "-hwaccel" in cmd and "libx264" not in cmd
    assert "0:a?" in cmd and "0:s?" in cmd and "0:t?" in cmd and cmd[-1] == str(root / "o.mkv")
    up = n.hw_command(src, root / "o.mkv", n.profile(src), info, False)
    assert "-vaapi_device" in up and any("hwupload" in c for c in up)
    film = tmp_path / "Movies" / "F"; film.mkdir(parents=True)
    f = _video(film, "F.mkv")
    fc = n.hw_command(f, film / "o.mkv", n.profile(f), {"height": 2160, "pix_fmt": "yuv420p10le", "transfer": "smpte2084"}, True)
    assert "hevc_vaapi" in fc and "main10" in fc and any("format=p010" in c for c in fc)
