import hardware_advisor as ha


def test_advice_from_numbers(tmp_path):
    hist = [{"mem_free_pct": 8.0, "fast_free_gb": 10.0, "hdd_free_gb": 650.0}] * 120
    adv = ha.advise(hist, [{"dev": "sdb", "speed_mbit": 480.0, "rotational": True}], 70.0)
    parts = [a["part"] for a in adv]
    assert parts[0].startswith("USB 3") and any("RAM" in p for p in parts) and any("NVMe" in p for p in parts) and not any("second large" in p for p in parts)
    assert ha.advise(hist, [{"dev": "sdb", "speed_mbit": 480.0, "rotational": True}], 3.0)[0]["part"].startswith("More RAM")   # no wait -> no cable advice
    assert ha.advise(hist[:5], [], 0) == []                                                                                   # too little history
    f = tmp_path / "io"; f.write_text("some avg10=1.00 avg60=2.00 avg300=33.50 total=1\nfull avg10=0 avg60=0 avg300=0 total=0\n")
    assert ha.io_pressure(str(f)) == 33.5
