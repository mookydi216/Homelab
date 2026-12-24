"""Tests for the thirteenth batch of TestMode-only improvements. Run: python test_improvements_batch13.py"""
from __future__ import annotations

import arr
import presence
import torrents
import yt_download


# --------------------------------------------------------------------------- torrents
def test_torrents_speed_eta_state():
    assert torrents.speed_text(0) == "0 KiB/s"
    assert torrents.speed_text(820) == "820 KiB/s"
    assert torrents.speed_text(1434) == "1.4 MiB/s"
    assert torrents.eta_text(None) == "unknown"
    assert torrents.eta_text(0) == "0 s"
    assert torrents.eta_text(7500) == "2 h 5 min"
    assert torrents.eta_text(90) == "1 min 30 s"
    assert torrents.state_label("stalledUP") == "stalled (seeding)"
    assert torrents.state_label("uploading") == "seeding"
    assert torrents.state_label("forcedDL") == "downloading (forced)"
    assert torrents.state_label("") == "unknown"


def test_torrents_line_and_summary():
    t = {"name": "Film.mkv", "pct": 45.0, "state": "downloading", "dl_kib": 500, "done": False}
    line = torrents.torrent_line(t)
    assert "Film.mkv" in line and "45%" in line and "downloading" in line and "500 KiB/s" in line
    line2 = torrents.torrent_line({"name": "Book.epub", "progress": 1.0, "state": "uploading", "done": True})
    assert "100%" in line2 and "seeding" in line2
    rows = [
        {"done": False, "state": "downloading", "dl_kib": 100, "up_kib": 5},
        {"done": True, "state": "uploading", "up_kib": 50},
        {"done": True, "state": "stalledUP", "up_kib": 0},
        {"done": False, "state": "error", "dl_kib": 0},
    ]
    s = torrents.seeding_summary(rows)
    assert s["total"] == 4 and s["downloading"] == 2 and s["seeding"] == 2
    assert s["stalled"] == 1 and s["errors"] == 1 and s["dl_kib"] == 100 and s["up_kib"] == 55
    assert torrents.seeding_summary([])["total"] == 0


# --------------------------------------------------------------------------- yt_download
def test_yt_status_word_active():
    assert yt_download.status_word("queued") == "Waiting"
    assert yt_download.status_word("downloading") == "Downloading"
    assert yt_download.status_word("done") == "Done"
    assert yt_download.status_word("error") == "Failed"
    assert yt_download.status_word("weird") == "Weird"
    assert yt_download.is_active("queued") is True
    assert yt_download.is_active("processing") is True
    assert yt_download.is_active("done") is False
    assert yt_download.is_active("error") is False


def test_yt_job_line_summary_display_title():
    job = {"title": "A Video", "status": "downloading", "pct": 42.0}
    line = yt_download.job_line(job)
    assert "A Video" in line and "Downloading" in line and "42%" in line
    done = yt_download.job_line({"title": "Old", "status": "done", "pct": 100})
    assert "100%" not in done and "Done" in done
    failed = yt_download.job_line({"url": "http://x/y/z", "status": "error", "error": "no network"})
    assert "z" in failed and "Failed" in failed and "no network" in failed
    summ = yt_download.jobs_summary([{"status": "done"}, {"status": "queued"}, {"status": "error"}, {"status": "downloading"}])
    assert summ == {"total": 4, "done": 1, "active": 2, "failed": 1}
    assert yt_download.jobs_summary([]) == {"total": 0, "done": 0, "active": 0, "failed": 0}
    assert yt_download.display_title({"title": "Known"}) == "Known"
    assert yt_download.display_title({"url": "https://www.youtube.com/watch?v=abc123XYZ"}) == "abc123XYZ"
    assert yt_download.display_title({"url": "https://youtu.be/short987"}) == "short987"
    assert yt_download.display_title({}) == "video"


# --------------------------------------------------------------------------- arr
def test_arr_app_labels_kind():
    assert arr.app_label("radarr") == "Movies (Radarr)"
    assert arr.app_label("lazylibrarian") == "Books (Easy Librarian)"
    assert arr.app_label("weird") == "Weird"
    assert arr.app_kind("sonarr") == "series"
    assert arr.app_kind("radarr") == "movie"
    assert arr.app_kind("prowlarr") == "indexers"


def test_arrItem_queue_status_lines():
    assert arr.item_line({"title": "Film", "year": 2020, "has_file": True}) == "Film (2020) - on disk"
    assert "wanted" in arr.item_line({"title": "Show", "has_file": False})
    assert arr.queue_line({"title": "Movie", "progress": 55.5, "state": "downloading"}) == "Movie - 56% - downloading"
    st = arr.status_line({"app": "radarr", "version": "5.0", "queue": 3, "issues": [{"type": "x"}]})
    assert "Movies (Radarr)" in st and "v5.0" in st and "3 in queue" in st and "issue" in st
    pw = arr.status_line({"app": "prowlarr", "indexers": 4, "indexers_enabled": 3})
    assert "3/4 indexers" in pw


# --------------------------------------------------------------------------- presence
def test_presence_state_rules_words():
    assert presence.state_word("home") == "Home"
    assert presence.state_word("away") == "Away"
    assert presence.state_word("unknown") == "Not known yet"
    assert presence.when_label("arrive") == "When you get home"
    assert presence.when_label("leave") == "When you leave home"
    rules = [{"when": "arrive", "on": True}, {"when": "arrive", "on": False}, {"when": "leave", "on": True}]
    assert len(presence.rules_for(rules, "arrive")) == 2
    assert len(presence.rules_for(rules, "leave")) == 1
    s = presence.rules_summary(rules)
    assert s == {"total": 3, "on": 2, "off": 1, "arrive": 1, "leave": 1, "text": "2 of 3 rules on"}
    assert presence.rules_summary([])["text"] == "0 of 0 rules on"


def test_presence_view_line():
    view = {"state": "home", "armed": {"on": True},
            "devices": [{"state": "home", "fresh": True}, {"state": "away", "fresh": True}, {"state": "home", "fresh": False}]}
    line = presence.view_line(view)
    assert "Household: Home" in line and "armed" in line and "1/2 phone(s) home" in line
    assert "armed" not in presence.view_line({"state": "away", "devices": []})
    assert presence.view_line({}).startswith("Household: Not known yet")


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
