"""Tests for the pure surround math: geometry, delay/gain, objects, calibration and DSP plan.
Run: python test_surround_link.py
"""
from __future__ import annotations

import math
from unittest.mock import patch

import surround_link as sl


def test_distance_and_angles():
    assert abs(sl.distance([0, 0, 0], [3, 4, 0]) - 5.0) < 1e-9
    assert abs(sl.distance({"x": 0, "y": 0, "z": 0}, {"x": 0, "y": 0, "z": 12}) - 12.0) < 1e-9
    spk = [{"id": "l", "role": "L", "position": [-2, -2, 1.2]},
           {"id": "r", "role": "R", "position": [2, -2, 1.2]}]
    m = sl.speaker_metrics([0, 0, 1.2], spk)
    assert len(m) == 2
    assert m[0]["azimuth_deg"] < 0 and m[1]["azimuth_deg"] > 0
    assert m[0]["distance_m"] == m[1]["distance_m"]
    assert m[0]["delay_ms"] == m[1]["delay_ms"] == 0
    print("  ok  distance + L/R azimuth")


def test_layout_and_delay_aligns_far_speaker():
    spk = sl.layout_positions("5.1")
    assert [s["role"] for s in spk[:6]] == ["L", "R", "C", "LFE", "SL", "SR"]
    # move R much farther; it should get 0 extra delay and L should be delayed so both arrive together
    spk[1]["position"] = [12, -2, 1.2]
    m = sl.speaker_metrics([0, 0, 1.2], spk)
    by = {x["role"]: x for x in m}
    assert by["R"]["delay_ms"] == 0
    assert by["L"]["delay_ms"] > 0
    assert by["L"]["gain_db"] > by["R"]["gain_db"]   # near speaker is louder, so it is turned down more
    print("  ok  layout seed + far/near delay + gain")


def test_object_absorption():
    spk = [{"id": "l", "role": "L", "position": [-2, -2, 1.2]}]
    clear = sl.speaker_metrics([0, 0, 1.2], spk)
    curtain = [{"id": "c", "position": [-1, -1, 1.2], "size": [2, 0.1, 2], "absorption": 6}]
    with_obj = sl.speaker_metrics([0, 0, 1.2], spk, curtain)
    assert with_obj[0]["absorption_db"] > 0
    assert with_obj[0]["gain_db"] < clear[0]["gain_db"]
    print("  ok  object absorption lowers gain")


def test_calibration_from_phone_measurements():
    spk = sl.layout_positions("stereo")
    result = sl.fit_from_measurements(
        [{"speaker": "l", "arrival_ms": 5.83, "level_db": -3}, {"speaker": "r", "distance_m": 2.0, "level_db": 1}],
        [0, 0, 1.2], spk)
    assert result["count"] == 2
    by = {m["id"]: m for m in result["metrics"]}
    assert abs(by["l"]["measured_distance_m"] - 2.0) < 0.05   # 5.83ms * 343 = 2.0m
    assert by["l"]["measured"] is True
    assert "plan" not in result  # plan built by route
    plan = sl.dsp_filter(result["metrics"])
    assert plan["channels"] == 2 and "adelay" in plan["filter"] and "volume" in plan["filter"]
    print("  ok  chirp arrival -> distance + measured gain + DSP filter")


def test_chirp_and_capabilities():
    samples = sl.chirp(0.01, rate=8000)
    assert len(samples) == 80 and all(-1.01 <= s <= 1.01 for s in samples)
    caps = sl.capabilities()
    assert "ffmpeg" in caps and "audio_outputs" in caps and caps["audio_outputs"]["backend"]
    print("  ok  chirp generation + honest capability report")


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
    print(f"\n{len(fns)}/{len(fns)} surround link tests passed")
