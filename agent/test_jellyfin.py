"""Tests for the Jellyfin bridge (jellyfin.py) and the stream proxy tickets - run: python test_jellyfin.py"""
from __future__ import annotations

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import jellyfin as jf
import media_library

IID = "a" * 32


class FakeHttp:
    base = "http://jf:8096"

    def __init__(self, direct=True):
        self.calls, self.direct = [], direct

    def call(self, path, body=None, method=None, headers=None):
        self.calls.append((method or ("POST" if body is not None else "GET"), path, body))
        if path == "/Users":
            return [{"Id": "u1", "Policy": {"IsAdministrator": True}}]
        if path.startswith("/UserViews"):
            return {"Items": [{"Id": "v1", "Name": "Movies", "CollectionType": "movies", "ImageTags": {"Primary": "x"}}]}
        if path.startswith("/Items?"):
            return {"TotalRecordCount": 1, "Items": [{"Id": IID, "Name": "Up", "Type": "Movie", "ProductionYear": 2009, "RunTimeTicks": 57_000_000_000,
                                                       "UserData": {"PlaybackPositionTicks": 600_000_000, "Played": False}, "ImageTags": {"Primary": "t"}}]}
        if path.startswith("/UserItems/Resume"):
            return {"Items": [{"Id": IID, "Name": "Up", "Type": "Movie", "UserData": {"PlaybackPositionTicks": 600_000_000}}]}
        if path.startswith(f"/Items/{IID}/PlaybackInfo"):
            ms = {"Id": "ms1", "Container": "mkv", "RunTimeTicks": 57_000_000_000, "SupportsDirectPlay": self.direct,
                  "MediaStreams": [{"Type": "Subtitle", "Index": 3, "Language": "por", "DisplayTitle": "Portuguese", "IsExternal": True}]}
            if not self.direct:
                ms.update(TranscodingUrl="/videos/x/stream.mp4?Static=false&MediaSourceId=ms1", TranscodingContainer="mp4")
            return {"PlaySessionId": "ps1", "MediaSources": [ms]}
        if path.startswith(f"/Items/{IID}?"):
            return {"Id": IID, "Name": "Up", "Type": "Movie", "MediaSources": [{"MediaStreams": [
                {"Type": "Audio", "Index": 1, "Language": "eng", "DisplayTitle": "English"},
                {"Type": "Subtitle", "Index": 3, "Language": "por", "DisplayTitle": "Portuguese", "IsExternal": True}]}],
                "Chapters": [{"Name": "Intro", "Type": "Intro", "StartTicks": 900_000_000, "EndTicks": 1_450_000_000}]}
        return {}


def test_browse_and_item():
    h = FakeHttp()
    j = jf.Jellyfin("http://jf:8096", "k", h)
    assert j.views() == [{"id": "v1", "name": "Movies", "type": "movies", "image": "/v1/jellyfin/image/v1"}]
    it = j.items(parent="v1", types="Movie", limit=10)
    assert it["total"] == 1 and it["items"][0]["resume_s"] == 60 and it["items"][0]["runtime_s"] == 5700 and it["items"][0]["image"] == f"/v1/jellyfin/image/{IID}"
    assert "userId=u1" in h.calls[-1][1] and "parentId=v1" in h.calls[-1][1] and "/Users/" not in h.calls[-1][1]  # Jellyfin 12 routes
    assert j.resume()[0]["resume_s"] == 60
    d = j.item(IID)
    assert d["audio"][0]["lang"] == "eng" and d["subtitles"] == [{"index": 3, "lang": "por", "title": "Portuguese", "external": True}]
    assert d["intro"] == {"start": 90.0, "end": 145.0}   # Skip intro button reads this
    assert jf.intro_range([{"Name": "Recap"}]) is None


def test_playback_direct_and_transcode_and_report():
    h = FakeHttp()
    j = jf.Jellyfin("http://jf:8096", "k", h)
    pb = j.playback(IID, start_s=60)
    assert pb["method"] == "direct" and pb["path"].startswith(f"/Videos/{IID}/stream?static=true&mediaSourceId=ms1&playSessionId=ps1")
    assert pb["subtitles"][0]["path"] == f"/Videos/{IID}/ms1/Subtitles/3/Stream.vtt" and pb["duration_s"] == 5700
    assert h.calls[-1][2]["StartTimeTicks"] == 600_000_000
    j.playback(IID, audio=2, subtitle=-1)   # owner's dub / subtitles-off choices reach Jellyfin
    assert h.calls[-1][2]["AudioStreamIndex"] == 2 and h.calls[-1][2]["SubtitleStreamIndex"] == -1
    pb = jf.Jellyfin("http://jf:8096", "k", FakeHttp(direct=False)).playback(IID)
    assert pb["method"] == "transcode" and pb["container"] == "mp4" and pb["path"].startswith("/videos/x/stream.mp4")
    j.report("progress", IID, 125.5, paused=True, media_source_id="ms1", play_session="ps1")
    assert h.calls[-1] == ("POST", "/Sessions/Playing/Progress", {"ItemId": IID, "PositionTicks": 1_255_000_000, "IsPaused": True, "CanSeek": True,
                                                                 "PlayMethod": "DirectPlay", "MediaSourceId": "ms1", "PlaySessionId": "ps1"})
    j.set_played(IID, False)
    assert h.calls[-1][:2] == ("DELETE", f"/UserPlayedItems/{IID}?userId=u1")
    assert 'Token="k"' in jf.auth_headers("k")["Authorization"]


def test_profile_from_phone_codecs():
    p = jf.Jellyfin.profile()
    assert p == jf.Jellyfin.PROFILE
    p = jf.Jellyfin.profile(8_000_000, ["h264", "HEVC", "h264", "bad codec!"], ["aac", "opus"])
    dp = p["DirectPlayProfiles"][0]
    assert dp["VideoCodec"] == "h264,hevc,badcodec" and dp["AudioCodec"] == "aac,opus" and dp["Container"] == jf.Jellyfin.PROFILE["DirectPlayProfiles"][0]["Container"]
    assert p["MaxStreamingBitrate"] == 8_000_000 and p["MaxStaticBitrate"] == 8_000_000
    assert jf.Jellyfin.PROFILE["DirectPlayProfiles"][0]["VideoCodec"] == "h264,hevc,vp9,av1"   # the class profile is not changed
    assert jf.Jellyfin.profile(transcode=True)["DirectPlayProfiles"] == []
    h = FakeHttp()   # Jellyfin says direct play is fine, but the phone asked for a transcode: no TranscodingUrl -> still direct
    pb = jf.Jellyfin("http://jf:8096", "k", h).playback(IID, video_codecs=["h264"], audio_codecs=["aac"])
    assert h.calls[-1][2]["DeviceProfile"]["DirectPlayProfiles"][0]["VideoCodec"] == "h264" and pb["method"] == "direct"
    h = FakeHttp(direct=False)
    pb = jf.Jellyfin("http://jf:8096", "k", h).playback(IID, transcode=True)
    assert pb["method"] == "transcode" and h.calls[-1][2]["EnableDirectPlay"] is False


def test_ticket_proxies_a_remote_stream_with_range():
    seen = {}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802
            seen.update(auth=self.headers.get("Authorization"), rng=self.headers.get("Range"))
            body = bytes(range(256)) * 4
            if self.headers.get("Range") == "bytes=10-19":
                self.send_response(206)
                self.send_header("Content-Range", "bytes 10-19/1024")
                body = body[10:20]
            else:
                self.send_response(200)
            self.send_header("Content-Type", "video/x-matroska")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        import webui_server
        t = media_library.Tickets()
        tok = t.issue(Path("jellyfin-x.mkv"), "video/x-matroska", url=f"http://127.0.0.1:{srv.server_address[1]}/Videos/x/stream", headers={"Authorization": "MediaBrowser Token=\"k\""})
        ui = webui_server.WebUI.__new__(webui_server.WebUI)
        ui.tickets = t
        sent = []

        async def send(msg):
            sent.append(msg)

        async def go(headers):
            sent.clear()
            await ui._media({"headers": headers}, send, tok)
            start = sent[0]
            return start["status"], dict(start["headers"]), b"".join(m.get("body", b"") for m in sent[1:])
        status, head, body = asyncio.run(go([(b"range", b"bytes=10-19")]))
        assert status == 206 and body == bytes(range(10, 20)) and head[b"content-range"] == b"bytes 10-19/1024" and seen["rng"] == "bytes=10-19"
        assert seen["auth"] == 'MediaBrowser Token="k"'  # the key goes from the server, never to the phone
        status, head, body = asyncio.run(go([(b"cf-ray", b"1")]))  # through the free tunnel: videos are refused
        assert status == 403
    finally:
        srv.shutdown()


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} Jellyfin bridge tests passed")


class EpisodeHttp(FakeHttp):
    """Two episodes of one series; the second is the last playable one (a virtual 3rd is skipped)."""

    def call(self, path, body=None, method=None, headers=None):
        if path == "/Users":
            return [{"Id": "u1", "Policy": {"IsAdministrator": True}}]
        if path.startswith("/Items/e1?") or path.startswith("/Items/e2?"):
            return {"Id": path[7:9], "Type": "Episode", "SeriesId": "s1"}
        if path.startswith("/Items/m1?"):
            return {"Id": "m1", "Type": "Movie"}
        if path.startswith("/Shows/s1/Episodes"):
            rows = [{"Id": "e1", "Name": "One", "Type": "Episode", "IndexNumber": 1},
                    {"Id": "e2", "Name": "Two", "Type": "Episode", "IndexNumber": 2,
                     "UserData": {"PlaybackPositionTicks": 300_000_000}},
                    {"Id": "e3", "Name": "Three", "Type": "Episode", "IndexNumber": 3, "LocationType": "Virtual"}]
            start = path.split("startItemId=")[1].split("&")[0]
            return {"Items": rows[[r["Id"] for r in rows].index(start):]}
        return {}


def test_next_episode():
    j = jf.Jellyfin("http://jf:8096", "k", EpisodeHttp())
    n = j.next_episode("e1")
    assert n["id"] == "e2" and n["episode"] == 2 and n["resume_s"] == 30
    assert j.next_episode("e2") is None          # the only later row is a missing (virtual) episode
    assert j.next_episode("m1") is None          # films have no next


def test_remote_navigation_uses_general_command():
    h = FakeHttp()
    j = jf.Jellyfin("http://jf:8096", "k", h)
    j.command("sess1", "MoveUp")
    j.command("sess1", "Pause")
    assert ("POST", "/Sessions/sess1/Command", {"Name": "MoveUp", "Arguments": {}}) in h.calls
    assert any(c[1] == "/Sessions/sess1/RemoteCommand" and c[2]["Command"] == "Pause" for c in h.calls)
