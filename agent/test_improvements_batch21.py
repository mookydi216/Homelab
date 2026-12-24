"""Tests for the twenty-first batch of TestMode-only improvements. Run: python test_improvements_batch21.py"""
from __future__ import annotations

import deps
import retro_catalog
import ringcam
import security


# --------------------------------------------------------------------------- ringcam
def test_ringcam_event_camera_helpers():
    assert ringcam.event_word("ding") == "doorbell"
    assert ringcam.event_word("motion") == "motion"
    assert ringcam.event_word("weird") == "weird"
    line = ringcam.camera_line({"name": "Front", "location": "Porch", "recording": True, "battery": 80})
    assert "Front" in line and "Porch" in line and "recording" in line and "80% battery" in line
    assert "idle" in ringcam.camera_line({"name": "Back"})
    el = ringcam.event_line({"kind": "ding", "name": "Front", "t": 0})
    assert "doorbell" in el and "Front" in el
    s = ringcam.cameras_summary([{"recording": True, "has_snapshot": True}, {"recording": False}])
    assert s["total"] == 2 and s["recording"] == 1 and s["snapshots"] == 1
    assert "2 cameras, 1 recording" == s["text"]
    assert ringcam.wifi_bars(-55) == "strong"
    assert ringcam.wifi_bars(-75) == "weak"
    assert ringcam.wifi_bars(None) == "unknown"


# --------------------------------------------------------------------------- deps
def test_deps_layers_graph_helpers():
    assert deps.layer_line(["db", "api"], 0) == "layer 1: api, db"
    assert deps.layer_line([]) == "layer 1: (empty)"
    g = {"api": {"db"}, "db": set()}
    text = deps.graph_text(g)
    assert "api -> db" in text and "db" in text
    assert deps.graph_text({}) == "no dependencies"
    assert "because db" in deps.cascade_line({"x": "api slow", "because": ["db"]})
    s = deps.cascade_summary([{"because": ["db"]}, {"because": ["db", "cache"]}])
    assert s["held"] == 2 and s["causes"] == ["cache", "db"] and "hidden by cache, db" in s["text"]
    assert deps.cascade_summary([])["text"] == "no hidden alerts"
    assert deps.needs_text("api", {"db", "cache"}) == "api needs cache, db"
    assert deps.needs_text("db", set()) == "db has no dependencies"


# --------------------------------------------------------------------------- retro_catalog
def test_retro_catalog_helpers():
    assert retro_catalog.art_word("ready") == "has art"
    assert retro_catalog.art_word("") == "unknown"
    line = retro_catalog.game_line({"title": "Mario", "system": "nes", "size": 2 * 1024 * 1024})
    assert "Mario" in line and "nes" in line and "2.0 MB" in line
    bl = retro_catalog.bios_line({"name": "PS1", "have": 1, "total": 2, "missing": ["scph.bin"]})
    assert "PS1" in bl and "1/2" in bl and "scph.bin" in bl
    s = retro_catalog.catalog_summary([{"games": 10}, {"games": 5}])
    assert s == {"systems": 2, "games": 15, "text": "2 systems, 15 games"}
    assert "1 system" in retro_catalog.catalog_summary([{"games": 3}])["text"]
    assert "queued" in retro_catalog.queue_line({"device": "phone", "system": "nes", "rom": "mario.zip"})
    assert "done" in retro_catalog.queue_line({"device": "phone", "system": "nes", "rom": "mario.zip", "done": True})


# --------------------------------------------------------------------------- security
def test_security_device_helpers():
    assert security.role_word("manager") == "manager"
    assert security.role_word("") == "unknown"
    line = security.known_device_line({"id": "abc", "role": "user", "label": "Desk", "online": True})
    assert "abc" in line and "user" in line and "Desk" in line and "online" in line
    assert "locked" in security.lockdown_text({"locked": True, "reason": "lost phone"})
    assert security.lockdown_text({}) == "not locked"
    s = security.device_summary([
        {"role": "manager"}, {"role": "user", "disabled": True}, {"role": "user"}
    ])
    assert s["total"] == 3 and s["managers"] == 1 and s["enabled"] == 2
    assert "1 manager" in s["text"]
    bl = security.blocked_line({"name": "Phone", "fails": 2})
    assert "Phone" in bl and "2 failed attempts" in bl


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            print(f"  FAIL {fn.__name__}: {type(e).__name__}: {e}")
            raise
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} improvement tests passed")
