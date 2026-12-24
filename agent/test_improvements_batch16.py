"""Tests for the sixteenth batch of TestMode-only improvements. Run: python test_improvements_batch16.py"""
from __future__ import annotations

import cloud
import library
import media
import video


# --------------------------------------------------------------------------- video
def test_video_job_status_helpers():
    assert video.job_word("running") == "Converting"
    assert video.job_word("done") == "Done"
    assert video.job_word("failed") == "Failed"
    assert video.job_word("weird") == "Weird"
    line = video.job_line({"state": "running", "progress": 0.42, "dst": "/films/clip 1080p.mp4"})
    assert "Converting" in line and "42%" in line and "clip 1080p.mp4" in line
    fail = video.job_line({"state": "failed", "progress": 0.1, "error": "ffmpeg blew up"})
    assert "Failed" in line or "Failed" in fail
    assert "ffmpeg blew up" in fail
    s = video.jobs_summary([{"state": "running"}, {"state": "running"}, {"state": "done"}, {"state": "failed"}])
    assert s == {"total": 4, "running": 2, "done": 1, "failed": 1, "text": "2 running, 1 done, 1 failed"}
    assert video.jobs_summary([])["text"] == "0 running, 0 done, 0 failed"
    assert video.quality_label(1080) == "1080p"
    assert video.quality_label(2160) == "4K"
    assert video.quality_label(640) == "640p"
    assert video.probe_line({"width": 1920, "height": 1080, "duration": 3725}) == "1920x1080 · 1:02:05"
    assert video.probe_line({"width": 640, "height": 480, "duration": 95}) == "640x480 · 1:35"


# --------------------------------------------------------------------------- cloud
def test_cloud_entry_summary_helpers():
    assert video.quality_label(0) == "0p"
    folder = {"name": "Photos", "dir": True, "size": 0}
    f1 = {"name": "a.jpg", "dir": False, "size": 2 * 1024 * 1024}
    f2 = {"name": "b.txt", "dir": False, "size": 500}
    assert cloud.entry_line(folder) == "[folder] Photos/"
    assert "a.jpg" in cloud.entry_line(f1) and "2.0 MB" in cloud.entry_line(f1)
    s = cloud.entries_summary([folder, f1, f2])
    assert s["total"] == 3 and s["files"] == 2 and s["folders"] == 1
    assert s["bytes"] == 2 * 1024 * 1024 + 500 and "2 files, 1 folder" == s["text"]
    order = cloud.folder_first([f1, folder, f2])
    assert order[0]["dir"] is True and order[1]["name"] == "a.jpg" and order[2]["name"] == "b.txt"
    gb = 1024 ** 3
    qt = cloud.quota_text(int(2.3 * gb), 10 * gb)
    assert "2.3 GB" in qt and "10.0 GB" in qt and "23%" in qt
    assert "no limit" in cloud.quota_text(500, 0)


def test_cloud_trash_line():
    now = 1_700_000_000
    line = cloud.trash_line({"token": "1700000000000_holiday.jpg", "when": now - 2 * 86400}, now=now)
    assert "holiday.jpg" in line and "2 days ago" in line
    assert "today" in cloud.trash_line({"token": "x_note.txt", "when": now - 60}, now=now)
    assert "unknown age" in cloud.trash_line({}, now=now)


# --------------------------------------------------------------------------- media
def test_media_format_info_ops_helpers():
    assert media.format_label("jpeg") == "JPEG"
    assert media.format_label(".png") == "PNG"
    assert media.format_label("webp") == "WebP"
    line = media.info_line({"width": 1920, "height": 1080, "format": "jpeg", "bytes": 3 * 1024 * 1024})
    assert "1920x1080" in line and "JPEG" in line and "3.0 MB" in line
    assert "KB" in media.info_line({"width": 100, "height": 100, "bytes": 2048})
    assert "2026:11:20" in media.exif_line({"exif": {"DateTimeOriginal": "2026:11:20 10:30:00", "Model": "Pixel"}})
    assert "Pixel" in media.exif_line({"exif": {"Model": "Pixel"}})
    assert media.exif_line({}) == ""
    ops = {"rotate": 90, "brightness": 1.2, "filter": "bw", "format": "webp"}
    s = media.ops_summary(ops)
    assert s["count"] == 4 and "rotate" in s["applied"] and "4 edits" == s["text"]
    assert media.ops_summary({})["text"] == "no edits"
    el = media.edit_line("holiday.jpg", ops)
    assert "holiday.jpg" in el and "rotate" in el
    assert "no edits" in media.edit_line("x.png", {})


# --------------------------------------------------------------------------- library
def test_library_gallery_status_helpers():
    assert library.cat_label("photo") == "photos"
    assert library.cat_label("screenshot") == "screenshots"
    assert library.cat_label("weird") == "weird"
    counts = {"all": 17, "photo": 12, "video": 3, "screenshot": 2}
    assert library.counts_text(counts) == "12 photos · 3 videos · 2 screenshots"
    assert library.counts_text({"all": 0, "photo": 0, "video": 0, "screenshot": 0}) == "no items"
    badges = library.badge_counts(counts)
    assert badges[0] == {"id": "all", "text": "All", "count": 17}
    assert badges[1]["id"] == "photo" and badges[1]["count"] == 12
    assert len(badges) == 4
    il = library.item_line({"name": "IMG_1.jpg", "cat": "photo", "size": 2 * 1024 * 1024})
    assert "IMG_1.jpg" in il and "photo" in il and "2.0 MB" in il
    items = [{"cat": "photo"}, {"cat": "photo"}, {"cat": "video"}]
    grouped = library.by_category(items)
    assert set(grouped) == {"photo", "video"} and len(grouped["photo"]) == 2
    assert set(library.by_category([])) == set()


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
