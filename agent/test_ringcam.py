"""Ring cameras via ring-mqtt (ringcam.py): discovery names, motion/ding events, alerts, clips, snapshots.

Run: python test_ringcam.py   (or pytest)
"""

from __future__ import annotations

import json
import os
import time
import tempfile
from pathlib import Path

import ringcam

DEV = "3c8d2079e123"
DISC = json.dumps({"name": "Ding", "device": {"name": "Front Door", "mdl": "Video Doorbell 4", "mf": "Ring"}})


def make(tmp: Path, now: list[float], runs: list[list[str]], code: int = 0) -> ringcam.RingCams:
    def runner(cmd: list[str], timeout: float) -> int:
        runs.append(cmd)
        if code == 0:
            Path(cmd[-1]).write_bytes(b"mp4")
        return code

    return ringcam.RingCams(tmp, rtsp_user="rtsp", rtsp_pass="p@ss", runner=runner, now=lambda: now[0], background=False)


def test_discovery_events_alerts_and_clip() -> None:
    with tempfile.TemporaryDirectory() as d:
        now, runs = [time.time()], []
        r = make(Path(d), now, runs)
        r.on_message(f"homeassistant/binary_sensor/loc1/{DEV}_ding/config", DISC)
        r.on_message("homeassistant/light/x/zz_light/config", json.dumps({"device": {"name": "Not Ring", "mf": "Ikea"}}))
        r.on_message(f"ring/loc1/camera/{DEV}/info/state", json.dumps({"batteryLevel": 80, "wirelessSignal": -50}))
        [cam] = r.cameras()
        assert cam["name"] == "Front Door" and cam["doorbell"] and cam["battery"] == 80 and cam["wifi"] == -50
        r.on_message(f"ring/loc1/camera/{DEV}/ding/state", "ON")
        r.on_message(f"ring/loc1/camera/{DEV}/ding/state", "ON")  # still on: not a second event
        assert len(r.events) == 1
        ev = r.events[0]
        assert ev["clip"] and r.clip_path(ev["clip"]) is not None
        assert runs[0][runs[0].index("-i") + 1] == f"rtsp://rtsp:p%40ss@127.0.0.1:8554/{DEV}_live"
        [al] = r.alerts()
        assert al["id"].startswith("ring:") and "rang at Front Door" in al["x"]
        now[0] += 3600
        assert r.alerts() == []
        r.on_message(f"ring/loc1/camera/{DEV}/ding/state", "OFF")
        r.update_settings({"motion_alerts": False})
        r.on_message(f"ring/loc1/camera/{DEV}/motion/state", "ON")
        assert len(r.events) == 2 and r.alerts() == []
        # events survive a restart
        again = ringcam.RingCams(Path(d), background=False)
        assert len(again.events) == 2 and again.settings["motion_alerts"] is False


def test_failed_recording_and_no_record() -> None:
    with tempfile.TemporaryDirectory() as d:
        now, runs = [time.time()], []
        r = make(Path(d), now, runs, code=1)
        r.on_message(f"ring/loc1/camera/{DEV}/motion/state", "ON")
        assert r.events[0]["clip"] is None and r.events[0]["clip_error"] == "ffmpeg exit 1"
        r.update_settings({"no_record": [DEV]})
        r.on_message(f"ring/loc1/camera/{DEV}/motion/state", "OFF")
        r.on_message(f"ring/loc1/camera/{DEV}/motion/state", "ON")
        assert len(runs) == 1 and len(r.events) == 2


def test_clip_paths_snapshots_and_prune() -> None:
    with tempfile.TemporaryDirectory() as d:
        now, runs = [time.time()], []
        r = make(Path(d), now, runs)
        rel = r.record(DEV)
        assert r.clip_path(rel) and r.clips()[0]["clip"] == rel
        for bad in ("../x/20260101-000000-ding.mp4", f"{DEV}/../../settings.json", f"{DEV}/x.mp4", "a/b/c"):
            assert r.clip_path(bad) is None
        try:
            r.record("../etc")
        except ValueError:
            pass
        else:
            raise AssertionError("bad id accepted")
        r.on_raw(f"ring/loc1/camera/{DEV}/snapshot/image", b"\xff\xd8jpegdata")
        r.on_raw(f"ring/loc1/camera/{DEV}/snapshot/image", b"not a jpeg")
        assert (Path(d) / "snapshots" / f"{DEV}.jpg").read_bytes() == b"\xff\xd8jpegdata"
        old = r.clip_path(rel)
        os.utime(old, (now[0] - 20 * 86400, now[0] - 20 * 86400))
        assert r.prune() == 1 and r.clips() == []
        assert r.live_url(DEV, "100.1.2.3").startswith("rtsp://rtsp:p%40ss@100.1.2.3:8554/")


if __name__ == "__main__":
    fns = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} ringcam tests passed")
