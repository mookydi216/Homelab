"""2026-11-30 owner: Tor links stay in a server folder. Pure tests with a fake curl runner."""
from pathlib import Path
import tempfile
import time

import tor_downloads as td


class FakeCurl:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def __call__(self, *a, **k):
        self.calls.append(list(a))
        target = Path(a[a.index("-o") + 1])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"saved bytes")
        return type("R", (), {"stdout": "", "stderr": "bad link" if self.fail else "", "returncode": 1 if self.fail else 0})()


def test_paths_do_not_overwrite_and_names_are_safe():
    assert td.safe_name("https://example.com/a/b/My File %20.pdf") == "My File .pdf"
    d = Path(tempfile.mkdtemp())
    a = td.free_path(d, "film.mp4")
    a.write_bytes(b"old")
    assert td.free_path(d, "film.mp4").name == "film-1.mp4" and a.read_bytes() == b"old"
    assert td.proxy_hostport("socks5h://127.0.0.1:9150") == ("127.0.0.1", "9150")


def test_bookmarks_are_saved_in_the_folder_and_not_duplicated():
    d = Path(tempfile.mkdtemp())
    t = td.TorLinks(d, "socks5h://127.0.0.1:9150", runner=FakeCurl())
    b = t.bookmark("https://example.com/story", "A story")
    assert b["title"] == "A story" and (d / "bookmarks.json").is_file()
    assert len(t.bookmark("https://example.com/story", "A story")) == len(b)
    assert len(t.items()["bookmarks"]) == 1


def test_download_goes_to_files_not_a_media_root():
    d = Path(tempfile.mkdtemp())
    fake = FakeCurl()
    t = td.TorLinks(d, "socks5h://127.0.0.1:9150", runner=fake)
    j = t.download("https://example.com/folder/report.pdf")
    for _ in range(500):
        if t.status(j["id"])["state"] in ("done", "error"):
            break
        time.sleep(0.005)
    got = t.status(j["id"])
    assert got["state"] == "done" and got["path"].startswith(str(d / "files"))
    assert Path(got["path"]).read_bytes() == b"saved bytes"
    assert "--socks5-hostname" in fake.calls[0] and "127.0.0.1:9150" in fake.calls[0]


def test_private_links_are_refused_even_through_tor():
    d = Path(tempfile.mkdtemp())
    t = td.TorLinks(d, "socks5h://127.0.0.1:9150", runner=FakeCurl())
    for url in ("http://127.0.0.1:8791/", "http://192.168.1.1/", "ftp://example.com/x"):
        try:
            t.download(url)
            raise AssertionError(url)
        except ValueError:
            pass


def test_two_videos_called_watch_are_two_files():
    d = Path(tempfile.mkdtemp())

    def ytdlp(*a, **k):
        f = Path(a[a.index("-o") + 1].replace("%(ext)s", "mp4"))
        if not f.exists():                             # like yt-dlp: "has already been downloaded"
            f.write_bytes(a[-1].encode())
        return type("R", (), {"stdout": "", "stderr": "", "returncode": 0})()
    t = td.TorLinks(d, "socks5h://127.0.0.1:9150", runner=ytdlp)
    for v in ("aaa", "bbb"):
        job = {"url": f"https://youtube.com/watch?v={v}", "kind": "video", "title": "watch", "_dev": ""}
        t._work(job)
        assert job["state"] == "done" and Path(job["path"]).read_bytes().endswith(v.encode()), job


def test_a_failed_download_leaves_nothing():
    d = Path(tempfile.mkdtemp())
    t = td.TorLinks(d, "socks5h://127.0.0.1:9150", runner=FakeCurl(fail=True))
    job = {"url": "https://example.com/a.zip", "kind": "file", "title": "a.zip", "_dev": ""}
    t._work(job)
    assert job["state"] == "error" and not list((d / "files").iterdir())
