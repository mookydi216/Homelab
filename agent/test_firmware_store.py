"""firmware_store: publish replaces the board's package, latest/chunk serve it, bad names are refused."""
import hashlib
import zipfile
from pathlib import Path

import pytest

import firmware_store as fw


def _pkg(d: Path, name: str, body: bytes = b"x") -> Path:
    p = d / name
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("manifest.json", '{"manifest": {}}')
        z.writestr("fw.bin", body)
    return p


def test_publish_latest_chunk(tmp_path):
    s = fw.FirmwareStore(tmp_path / "store")
    a = _pkg(tmp_path, "tracker-t1000-e-lp-firmware-tracker-t1000-e-lp-2.8.1.2611150000.zip", b"a")
    r = s.publish(a)
    assert r["board"] == "tracker-t1000-e-lp" and r["version"] == "2.8.1.2611150000"
    b = _pkg(tmp_path, "tracker-t1000-e-lp-firmware-tracker-t1000-e-lp-2.8.1.2611152351.zip", b"bb")
    s.publish(b)
    l = s.latest("tracker-t1000-e-lp")
    assert l["version"] == "2.8.1.2611152351" and l["sha256"] == hashlib.sha256(b.read_bytes()).hexdigest()
    data = b"".join(s.chunk("tracker-t1000-e-lp", o, 100) for o in range(0, l["size"], 100))
    assert hashlib.sha256(data).hexdigest() == l["sha256"]
    assert len(list((tmp_path / "store" / "tracker-t1000-e-lp").glob("*.zip"))) == 1


def test_refuses_bad_input(tmp_path):
    s = fw.FirmwareStore(tmp_path)
    with pytest.raises(fw.FirmwareError):
        s.latest("../etc")
    bad = tmp_path / "x.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("a", "b")
    with pytest.raises(fw.FirmwareError):
        s.publish(bad)
    assert s.latest("tracker-t1000-e-lp")["has_firmware"] is False
