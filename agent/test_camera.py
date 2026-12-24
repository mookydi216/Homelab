"""camera.py with a fake gphoto2: file list parsing, commands built, JPEG checks."""
import camera

LIST = """There are 3 files in folder '/store_00010001/DCIM/100NIKON'.
#1     DSC_0001.JPG               rd   5231 KB image/jpeg 1760000000
#2     DSC_0002.NEF               rd  24 MB image/x-nikon-nef 1760000010
#3     DSC_0003.JPG               -d      812 KB image/jpeg
"""


def fake(log, replies):
    def run(argv, timeout):
        log.append(argv)
        for key, rep in replies.items():
            if key in argv:
                return rep
        return 0, b""
    return run


def test_parse_files():
    f = camera.parse_files(LIST)
    assert [x["id"] for x in f] == [1, 2, 3] and f[0]["size"] == 5231 * 1024 and f[1]["mime"] == "image/x-nikon-nef"
    assert f[1]["size"] == 24 * 1024 * 1024 and f[2]["t"] == 0


def test_commands_use_the_camera_address():
    log = []
    c = camera.Camera("10.0.0.5", fake(log, {"--list-files": (0, LIST.encode()), "--capture-preview": (0, b"\xff\xd8jpg"),
                                              "--get-thumbnail": (1, b"err")}))
    assert len(c.files()) == 3 and c.preview() == b"\xff\xd8jpg" and c.thumbnail(1) is None
    assert all(a[1:3] == ["--port", "ptpip:10.0.0.5"] for a in log)
    assert c.capture() and c.autofocus() and c.focus("near", 9)
    assert ["--set-config", "manualfocusdrive=Near 3"] == log[-1][3:5]


def test_bad_focus_direction_and_status():
    c = camera.Camera("1.2.3.4", fake([], {"--summary": (0, b"Camera summary:\nModel: D5500\n")}))
    assert c.status() == {"installed": True, "connected": True, "model": "D5500", "hint": ""}
    try:
        c.focus("sideways")
        assert False
    except ValueError:
        pass
    off = camera.Camera("1.2.3.4", fake([], {"--summary": (1, b"")}))
    assert off.status()["connected"] is False and "Wi-Fi" in off.status()["hint"]
