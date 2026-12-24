"""Tests for screen_recall - run: pytest -q test_screen_recall.py"""

from __future__ import annotations

import io

from PIL import Image

import screen_recall as sr


def _jpeg(color: int, box: int = 0) -> bytes:
    img = Image.new("RGB", (320, 180), (color, color, color))
    if box:
        img.paste((255, 0, 0), (0, 0, box, box))
    buf = io.BytesIO()
    img.save(buf, "JPEG")
    return buf.getvalue()


class Screen:
    def __init__(self) -> None:
        self.version, self.pic, self.on = 1, _jpeg(10), True

    def grab(self, target, since):
        return None if since == self.version else (self.version, self.pic)


def _recall(tmp_path, scr, clock, caption=None):
    r = sr.Recall(tmp_path, scr.grab, lambda t: scr.on, caption, clock=clock, log=lambda m: None)
    r.busy = lambda: False
    return r


def test_keeps_only_visible_changes(tmp_path) -> None:
    now = [1_800_000_000.0]
    scr = Screen()
    r = _recall(tmp_path, scr, lambda: now[0])
    r.save_settings({"targets": ["pc"]})
    assert r.capture_once() == 1                     # first picture
    now[0] += 20
    assert r.capture_once() == 0                     # same version: nothing
    scr.version, scr.pic = 2, _jpeg(10, box=4)       # a tiny change (cursor)
    now[0] += 20
    assert r.capture_once() == 0
    scr.version, scr.pic = 3, _jpeg(200)             # a new window
    now[0] += 20
    assert r.capture_once() == 1
    import time
    assert len(r.timeline(time.strftime("%Y-%m-%d", time.localtime(now[0])))) == 2


def test_pause_forget_captions_and_search(tmp_path) -> None:
    now = [1_800_000_000.0]
    scr = Screen()
    r = _recall(tmp_path, scr, lambda: now[0], caption=lambda b: "A browser showing the Dune trailer")
    r.save_settings({"targets": ["pc"]})
    r.pause(10)
    assert r.capture_once() == 0
    now[0] += 601
    assert r.capture_once() == 1
    assert r.caption_some(5) == 1
    hits = r.search("dune trailer")
    assert len(hits) == 1 and r.image(hits[0]["id"]) is not None
    assert r.forget(1) == 1 and r.search("dune") == []


def test_prune_drops_old_pictures_keeps_text(tmp_path) -> None:
    now = [1_800_000_000.0]
    scr = Screen()
    r = _recall(tmp_path, scr, lambda: now[0], caption=lambda b: "terminal with a build log")
    r.save_settings({"targets": ["pc"]})
    r.capture_once()
    r.caption_some(1)
    now[0] += 31 * 86400
    assert r.prune()["pictures"] == 1
    hit = r.search("build log")[0]
    assert hit["has_image"] is False and r.image(hit["id"]) is None


def test_screen_off_is_skipped(tmp_path) -> None:
    now = [1_800_000_000.0]
    scr = Screen()
    scr.on = False
    r = _recall(tmp_path, scr, lambda: now[0])
    assert r.capture_once() == 0


def test_phone_upload_with_app_name(tmp_path) -> None:
    now = [1_800_000_000.0]
    r = _recall(tmp_path, Screen(), lambda: now[0])
    sid = r.add_external("phone", now[0] - 30, _jpeg(80), "WhatsApp")
    assert sid > 0 and r.image(sid) is not None
    assert r.add_external("phone", now[0] - 30, _jpeg(80), "WhatsApp") == 0      # same moment twice
    import time
    rows = r.timeline(time.strftime("%Y-%m-%d", time.localtime(now[0])), "phone")
    assert rows[0]["app"] == "WhatsApp" and rows[0]["target"] == "phone"
    r.busy = lambda: False
    r.caption = lambda b: "a chat"
    r.caption_some(1)
    assert r.search("whatsapp")[0]["id"] == sid                                 # app names are searchable
    import pytest
    with pytest.raises(Exception):
        r.add_external("phone", now[0], b"not a picture", "")


def test_only_screens_in_use_are_photographed(tmp_path) -> None:
    now = [1_800_000_000.0]
    scr = Screen()
    in_use = {"gaming": False}
    r = sr.Recall(tmp_path, scr.grab, lambda t: True, None, clock=lambda: now[0], log=lambda m: None, used=lambda t: in_use.get(t, True))
    r.busy = lambda: False
    r.save_settings({"targets": ["gaming"]})
    assert r.capture_once() == 0                     # idle gaming PC: not looked at at all
    in_use["gaming"] = True
    now[0] += 20
    assert r.capture_once() == 1                     # someone sits down: first picture
    scr.version, scr.pic = 2, _jpeg(14)              # a faint change (clock, cursor) ...
    now[0] += 400                                    # ... even after 5+ minutes: no heartbeat shot
    assert r.capture_once() == 0
    scr.version, scr.pic = 3, _jpeg(220)
    now[0] += 20
    assert r.capture_once() == 1
    r.save_settings({"only_when_used": False})       # the old behaviour is one switch away
    in_use["gaming"] = False
    scr.version, scr.pic = 4, _jpeg(100)
    now[0] += 20
    assert r.capture_once() == 1
