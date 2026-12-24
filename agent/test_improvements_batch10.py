"""Tests for the tenth batch of TestMode-only improvements. Run: python test_improvements_batch10.py"""
from __future__ import annotations

import alert_rules
import camera
import convert_link
import custom_sites


# --------------------------------------------------------------------------- alert rules
def test_alert_rules_urgent_quiet_channels():
    assert alert_rules.is_urgent("smart:sdb") is True
    assert alert_rules.is_urgent("freeze:sda") is True
    assert alert_rules.is_urgent("backup:late") is False
    assert alert_rules.is_urgent("") is False
    assert alert_rules.quiet_text({"on": False}) == "Quiet hours off"
    q = alert_rules.quiet_text({"on": True, "from": "22:00", "to": "07:00", "urgent": True})
    assert q == "Quiet 22:00-07:00 (urgent alerts still sent)"
    assert "all alerts held" in alert_rules.quiet_text({"on": True, "from": "23:00", "to": "06:00", "urgent": False})
    state = {"email": {"on": True}, "telegram": {"on": False}}
    c = alert_rules.channels(state)
    assert c["email"] is True and c["telegram"] is False and c["count"] == 1 and c["line"] == "email"
    assert alert_rules.channels({"email": {"on": False}, "telegram": {"on": False}})["line"] == "in-app only"


def test_alert_rules_delivery_limit_text():
    assert alert_rules.delivery_line([]) == "nothing sent yet"
    assert alert_rules.delivery_line([{"via": "email", "ok": True}]) == "last email sent"
    assert "failed" in alert_rules.delivery_line([{"via": "telegram", "ok": False, "detail": "no network"}])
    assert alert_rules.limit_text({"disk_percent": 88, "temp_c": 80}) == "Disks 88%, temperature 80 °C"
    assert alert_rules.limit_text({}) == "Disks 90%, temperature 85 °C"


# --------------------------------------------------------------------------- custom sites
def test_custom_sites_ext_host_helpers():
    assert custom_sites.is_book_ext("book.EPUB") is True
    assert custom_sites.is_book_ext("movie.mkv") is False
    assert custom_sites.is_book_ext("") is False
    site = {"name": "Books", "search_url": "https://example.org/s?q={q}",
            "hosts": ["CDN.Example.ORG", "cdn.example.org", ""]}
    assert custom_sites.host_of(site) == "example.org"
    assert custom_sites.all_hosts(site) == ["example.org", "cdn.example.org"]
    line = custom_sites.site_line(site)
    assert line.startswith("Books (example.org") and "results pattern" not in line
    site2 = {**site, "result_regex": "(a)(b)", "download_regex": "(c)"}
    assert "results pattern" in custom_sites.site_line(site2) and "download pattern" in custom_sites.site_line(site2)
    preview = custom_sites.search_preview(site, "Ada & Grace")
    assert preview == "https://example.org/s?q=Ada%20%26%20Grace"


# --------------------------------------------------------------------------- camera
def test_camera_size_jpeg_kind_filter_summary():
    assert camera.size_text(0) == "0 B"
    assert camera.size_text(2048) == "2.0 KB"
    assert camera.size_text(2.5 * 1024 * 1024) == "2.5 MB"
    assert camera.is_jpeg(b"\xff\xd8\xff\xe0data") is True
    assert camera.is_jpeg(b"RIFF....") is False
    assert camera.is_jpeg(None) is False
    assert camera.file_kind("image/jpeg") == "picture"
    assert camera.file_kind("video/mp4") == "movie"
    assert camera.file_kind("application/octet-stream") == "other"
    files = [
        {"id": 1, "name": "a.jpg", "size": 1024, "mime": "image/jpeg", "t": 100},
        {"id": 2, "name": "b.mov", "size": 2048, "mime": "video/quicktime", "t": 200},
        {"id": 3, "name": "c.jpg", "size": 512, "mime": "image/jpeg", "t": 300},
    ]
    pics = camera.filter_files(files, "picture")
    assert [f["id"] for f in pics] == [3, 1]
    assert [f["id"] for f in camera.filter_files(files, "movie")] == [2]
    assert len(camera.filter_files(files)) == 3
    s = camera.file_summary(files)
    assert s == {"total": 3, "pictures": 2, "movies": 1, "others": 0, "bytes": 3584}


# --------------------------------------------------------------------------- convert link
def test_convert_link_local_size_targets_stage():
    assert convert_link.is_local_format("png", "jpg") is True
    assert convert_link.is_local_format("JPEG", ".png") is True
    assert convert_link.is_local_format("pdf", "png") is False
    assert convert_link.is_local_format("png", "pdf") is False
    assert convert_link.size_limit_text(500 << 20) == "up to 500 MB"
    assert convert_link.parse_target("png|") == ("png", "")
    assert convert_link.parse_target("jpg|quality=80") == ("jpg", "quality=80")
    assert convert_link.parse_target("") == ("", "")
    assert convert_link.job_stage({"status": "done"}) == "Done"
    assert convert_link.job_stage({"status": "error"}) == "Failed"
    assert convert_link.job_stage({"status": "running", "stage": "converting"}) == "Converting"
    assert convert_link.job_stage({"status": "running", "progress": 0.45}) == "Running 45%"
    assert convert_link.job_stage({"status": "queued"}) == "Queued"
    assert convert_link.job_stage({}) == "Waiting"
    assert convert_link.parse_exts("PDF, .EPUB ,") == ["pdf", "epub"]
    assert convert_link.parse_exts("") == []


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
