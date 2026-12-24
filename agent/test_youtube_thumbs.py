"""Task 10 (2026-11-22): YouTube rows get real thumbnails through the library cover route.
Run with the agent's venv python: python test_youtube_thumbs.py"""
from __future__ import annotations

import io
import os
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
(TMP / "config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\n')
os.environ["HOMELAB_AGENT_CONFIG"] = str(TMP / "config.toml")
os.environ["HOMELAB_ACCESS"] = str(TMP / "access.json")
os.environ["HOMELAB_SECURITY"] = str(TMP / "security.json")
os.environ["HOMELAB_PROFILES"] = str(TMP / "profiles.json")
os.environ["HOMELAB_CLOUD"] = str(TMP / "cloud")

from PIL import Image  # noqa: E402
import server_app as agent  # noqa: E402
agent.load_routes()
import routes_library as rl  # noqa: E402
import yt_download  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

VIDEO_ID = "dQw4w9WgXcQ"
VIDEO = TMP / "Some video [dQw4w9WgXcQ].mp4"
VIDEO.write_bytes(b"not really a video")


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise SystemExit(f"FAIL: {msg}")
    print(f"  ok  {msg}")


def jpeg() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (160, 90), (18, 42, 77)).save(out, "JPEG")
    return out.getvalue()


RAW = jpeg()
urls: list[str] = []


class FakeReply:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, n=-1):
        return RAW if n < 0 else RAW[:n]


def fake_urlopen(url, *a, **kw):
    urls.append(url)
    return FakeReply()


yt_download.urllib.request.urlopen = fake_urlopen

check(yt_download.youtube_id(VIDEO.name) == VIDEO_ID, "the 11-character id comes from the filename brackets")
check(not VIDEO.with_suffix(".jpg").exists(), "an old download starts with no thumbnail")
saved = yt_download.thumbnail_for(VIDEO)
check(saved == VIDEO.with_suffix(".jpg") and saved.is_file(), "the YouTube thumbnail is saved beside the video")
check(urls == [f"https://i.ytimg.com/vi/{VIDEO_ID}/hqdefault.jpg"], "the server fetches the public image once")
check(yt_download.thumbnail_for(VIDEO) == saved and len(urls) == 1, "the saved file is reused, not fetched again")

rl.library.find = lambda kind, iid: VIDEO if kind == "youtube" else None
c = TestClient(agent.app)
r = c.get("/v1/library/youtube/0123456789abcdef/cover", headers={"authorization": "Bearer testtoken"})
check(r.status_code == 200, "the library cover route serves a YouTube thumbnail")
check(r.headers.get("content-type", "").startswith("image/jpeg") and r.content[:2] == b"\xff\xd8",
      "the thumbnail comes back as a small JPEG")
print("youtube thumbnail tests passed")
