import pytest

import firmware_hub as fh


def test_describe_and_command():
    ports = [{"device": "/dev/ttyS0", "vid": None}, {"device": "/dev/ttyACM0", "vid": 0x303A, "pid": 0x1001, "description": "LilyGo T3S3"},
             {"device": "/dev/ttyUSB0", "vid": 0x1A86, "pid": 0x7523, "description": "CH340"}, {"device": "/dev/ttyACM1", "vid": 0x239A, "pid": 0x8029}]
    d = fh.describe(ports, {"/dev/ttyACM0"})
    assert [x["device"] for x in d] == ["/dev/ttyACM0", "/dev/ttyUSB0", "/dev/ttyACM1"]
    assert d[0]["busy"] and "leave it alone" in d[0]["next"] and d[1]["next"].startswith("Identify the chip") and d[2]["family"] == "nrf52"
    assert fh.chip_id_cmd("/dev/ttyUSB0", "/x/esptool.py")[-1] == "chip_id"
    for bad in ("/dev/sda", "/dev/ttyUSB0/../sda", "/etc/passwd"):
        with pytest.raises(ValueError):
            fh.chip_id_cmd(bad, "/x")
