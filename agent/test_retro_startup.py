import io
import tempfile

from PIL import Image

import retro_startup


def pic(color=(200, 30, 30), size=(4000, 3000), fmt="PNG", **kw):
    b = io.BytesIO()
    Image.new("RGB", size, color).save(b, fmt, **kw)
    return b.getvalue()


def test_add_read_remove():
    s = retro_startup.StartupPictures(tempfile.mkdtemp())
    assert s.list() == []
    a = s.add(pic(), "  My\nphoto  ")
    assert a["name"] == "My photo" and max(a["w"], a["h"]) == 1920
    assert s.add(pic(), "again")["id"] == a["id"] and len(s.list()) == 1
    assert s.read(a["id"])[:2] == b"\xff\xd8"
    assert s.read("../list.json") is None and s.read("0" * 16) is None
    assert s.remove(a["id"]) and not s.remove(a["id"]) and s.list() == []


def test_private_details_do_not_travel():
    ex = Image.Exif()
    ex[0x0110] = "SecretCamera"
    s = retro_startup.StartupPictures(tempfile.mkdtemp())
    assert b"SecretCamera" not in s.read(s.add(pic(fmt="JPEG", exif=ex))["id"])


def test_refuses_rubbish_and_a_full_list(monkeypatch):
    s = retro_startup.StartupPictures(tempfile.mkdtemp())
    for bad in (b"", b"hello", pic()[:200]):
        try:
            s.add(bad)
        except ValueError:
            continue
        raise AssertionError("accepted")
    monkeypatch.setattr(retro_startup, "MAX", 1)
    s.add(pic((1, 2, 3), (64, 48)))
    try:
        s.add(pic((3, 2, 1), (64, 48)))
    except ValueError as e:
        assert "most" in str(e)
    else:
        raise AssertionError


class Patch:
    """The one thing of pytest this file needs, so it also runs as a plain script like the other tests."""

    def setattr(self, where, name, value):
        setattr(where, name, value)


if __name__ == "__main__":
    test_add_read_remove()
    test_private_details_do_not_travel()
    test_refuses_rubbish_and_a_full_list(Patch())
    print("startup pictures ok")
