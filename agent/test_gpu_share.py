import gpu_share as g

LIGHT = {"game": True, "gpu_util": 40, "vram_free_mb": 6000, "power_w": 120, "power_limit_w": 250}


def test_no_game_and_light_game_allow():
    assert g.decide({"game": False})["allow"]
    d = g.decide(LIGHT)
    assert d["allow"] and d["caps"]["gpu_pct"] == 30


def test_every_limit_stops_a_running_job():
    for patch, word in (({"gpu_util": 95}, "GPU at"), ({"vram_free_mb": 500}, "video memory"), ({"power_w": 245}, "power"),
                        ({"frame_ms": 20, "frame_ms_base": 16}, "frame time")):
        d = g.decide({**LIGHT, **patch}, running=True)
        assert not d["allow"] and d["stop"] and word in d["why"]
    assert not g.decide({**LIGHT, "gpu_util": 95}, running=False)["stop"]


def test_heavy_game_blocks_start_and_manual_stop_wins():
    d = g.decide({**LIGHT, "gpu_util": 87})
    assert not d["allow"] and not d["stop"] and d["why"] == "heavy game"
    assert g.decide({"game": False}, running=True, manual_stop=True) == {"allow": False, "stop": True, "why": "stopped by you", "caps": g.CAPS}
