"""Jellyfin through its API key: server info, libraries, newest items, who is watching, scan - and the playback bridge
for the phone's own player (libraries, items with images, resume points, a stream it can play, progress reports).
Jellyfin 10.9+ / 12 routes (user-scoped calls take `userId` as a parameter); the server's first administrator is the
user whose watched / resume state is shared with the app."""

from __future__ import annotations

import re
from typing import Any

from integrations import Http


def auth_headers(api_key: str) -> dict[str, str]:
    """Jellyfin 10.11+ wants its own Authorization header (the old X-Emby-Token is kept for older servers)."""
    return {"Authorization": f'MediaBrowser Client="Homelab", Device="Homelab server", DeviceId="homelab-agent", Version="1", Token="{api_key}"',
            "X-Emby-Token": api_key}


def intro_range(chapters: list[dict[str, Any]]) -> dict[str, float] | None:
    """Jellyfin's Intro chapter (10.9+) as seconds; a named Opening chapter works on older servers."""
    for c in chapters or []:
        if not (str(c.get("Type") or "").lower() == "intro" or
                re.search(r"(?i)\b(intro|opening)\b", str(c.get("Name") or ""))):
            continue
        start = int(c.get("StartTicks") or 0) / 10_000_000
        end = int(c.get("EndTicks") or 0) / 10_000_000
        if end > start >= 0:
            return {"start": start, "end": end}
    return None


class Jellyfin:
    def __init__(self, url: str, api_key: str, http: Http | None = None, timeout: float = 60) -> None:
        # API-07: interactive browsing uses a short deadline; other management calls keep the old generous one.
        self.http = http or Http(url, auth_headers(api_key), timeout=timeout)
        self.url = url
        self._user: str = ""

    def info(self) -> dict[str, Any]:
        i = self.http.call("/System/Info")
        return {"name": i.get("ServerName", ""), "version": i.get("Version", ""), "os": i.get("OperatingSystem", ""),
                "restart": bool(i.get("HasPendingRestart")), "update": bool(i.get("HasUpdateAvailable"))}

    def _user_id(self) -> str:
        if not self._user:
            users = self.http.call("/Users")
            admin = next((u for u in users if (u.get("Policy") or {}).get("IsAdministrator")), users[0] if users else {})
            self._user = admin.get("Id", "")
        return self._user

    def libraries(self) -> list[dict[str, Any]]:
        return [{"id": v.get("ItemId", ""), "name": v.get("Name", ""), "type": v.get("CollectionType", ""), "paths": v.get("Locations", [])}
                for v in self.http.call("/Library/VirtualFolders")]

    def counts(self) -> dict[str, int]:
        c = self.http.call("/Items/Counts")
        return {"movies": c.get("MovieCount", 0), "series": c.get("SeriesCount", 0), "episodes": c.get("EpisodeCount", 0),
                "songs": c.get("SongCount", 0), "albums": c.get("AlbumCount", 0)}

    def latest(self, limit: int = 12) -> list[dict[str, Any]]:
        uid = self._user_id()
        items = self.http.call(f"/Items/Latest?userId={uid}&limit={int(limit)}&fields=Overview") if uid else []
        return [{"id": i.get("Id", ""), "name": i.get("Name", ""), "type": i.get("Type", ""), "year": i.get("ProductionYear"),
                 "image": f"/Items/{i.get('Id', '')}/Images/Primary?maxWidth=300"} for i in items or []]

    def now_playing(self) -> list[dict[str, Any]]:
        out = []
        for s in self.http.call("/Sessions"):
            it = s.get("NowPlayingItem")
            if it:
                ps = s.get("PlayState") or {}
                out.append({"user": s.get("UserName", ""), "device": s.get("DeviceName", ""), "title": it.get("Name", ""),
                            "series": it.get("SeriesName", ""), "paused": bool(ps.get("IsPaused")),
                            "transcoding": bool(s.get("TranscodingInfo")), "pos": (ps.get("PositionTicks") or 0) // 10_000_000,
                            "len": (it.get("RunTimeTicks") or 0) // 10_000_000})
        return out

    def search(self, q: str, limit: int = 20) -> list[dict[str, Any]]:
        from urllib.parse import quote
        uid = self._user_id()
        r = self.http.call(f"/Items?userId={uid}&searchTerm={quote(q[:80])}&recursive=true&limit={int(limit)}&includeItemTypes=Movie,Series,Episode,Audio,MusicAlbum")
        return [{"id": i.get("Id", ""), "name": i.get("Name", ""), "type": i.get("Type", ""), "year": i.get("ProductionYear")} for i in r.get("Items", [])]

    # ---- the playback bridge -------------------------------------------------------------------------------------
    def item_row(self, i: dict[str, Any]) -> dict[str, Any]:
        ud = i.get("UserData") or {}
        ticks = i.get("RunTimeTicks") or 0
        return {"id": i.get("Id", ""), "name": i.get("Name", ""), "type": i.get("Type", ""), "year": i.get("ProductionYear"),
                "overview": (i.get("Overview") or "")[:600], "runtime_s": ticks // 10_000_000 if ticks else None,
                "series": i.get("SeriesName"), "series_id": i.get("SeriesId") or "", "season": i.get("ParentIndexNumber"), "episode": i.get("IndexNumber"),
                "is_folder": bool(i.get("IsFolder")), "child_count": i.get("ChildCount"),
                "resume_s": (ud.get("PlaybackPositionTicks") or 0) // 10_000_000, "played": bool(ud.get("Played")),
                "played_pct": ud.get("PlayedPercentage"), "favorite": bool(ud.get("IsFavorite")),
                "image": f"/v1/jellyfin/image/{i.get('Id', '')}" if (i.get("ImageTags") or {}).get("Primary") else None,
                "backdrop": f"/v1/jellyfin/image/{i.get('Id', '')}?type=Backdrop" if i.get("BackdropImageTags") else None,
                # list rows carry these too, so the phone can build Netflix-style genre / top-rated rows (2026-11-22)
                "genres": (i.get("Genres") or [])[:4], "community_rating": i.get("CommunityRating"),
                "rating": i.get("OfficialRating"), "added": i.get("DateCreated"),
                "size": int(((i.get("MediaSources") or [{}])[0] or {}).get("Size") or 0)}

    def views(self) -> list[dict[str, Any]]:
        r = self.http.call(f"/UserViews?userId={self._user_id()}")
        return [{"id": v.get("Id", ""), "name": v.get("Name", ""), "type": v.get("CollectionType", ""),
                 "image": f"/v1/jellyfin/image/{v.get('Id', '')}" if (v.get("ImageTags") or {}).get("Primary") else None} for v in r.get("Items", [])]

    def items(self, parent: str = "", types: str = "", q: str = "", start: int = 0, limit: int = 50, sort: str = "SortName",
              desc: bool = False, recursive: bool = True) -> dict[str, Any]:
        from urllib.parse import urlencode
        params = {"userId": self._user_id(), "startIndex": max(0, int(start)), "limit": max(1, min(int(limit), 200)), "recursive": str(recursive).lower(),
                  "fields": "Overview,PrimaryImageAspectRatio,ChildCount,Genres,CommunityRating,OfficialRating,DateCreated", "sortBy": sort or "SortName", "sortOrder": "Descending" if desc else "Ascending",
                  "enableUserData": "true"}
        if parent:
            params["parentId"] = parent
            if not types and not q:
                # Browsing (owner, 2026-11-16: episodes showed loose next to their series): a library's top level lists
                # films and series only; inside a series its seasons, inside a season its episodes (one level each).
                kind = str(self.http.call(f"/Items/{parent}?userId={params['userId']}").get("Type", ""))
                if kind in ("CollectionFolder", "UserView"):
                    types = "Movie,Series"
                elif kind in ("Series", "Season", "Folder", "BoxSet"):
                    params["recursive"] = "false"
        if types:
            params["includeItemTypes"] = types
        if q:
            params["searchTerm"] = q[:80]
        r = self.http.call("/Items?" + urlencode(params))
        return {"items": [self.item_row(i) for i in r.get("Items", [])], "total": r.get("TotalRecordCount", 0), "start": params["startIndex"]}

    def resume(self, limit: int = 20) -> list[dict[str, Any]]:
        r = self.http.call(f"/UserItems/Resume?userId={self._user_id()}&limit={int(limit)}&mediaTypes=Video&fields=Overview")
        return [self.item_row(i) for i in r.get("Items", [])]

    def item(self, iid: str) -> dict[str, Any]:
        i = self.http.call(f"/Items/{iid}?userId={self._user_id()}")
        out = self.item_row(i)
        streams = ((i.get("MediaSources") or [{}])[0].get("MediaStreams") or []) if i.get("MediaSources") else (i.get("MediaStreams") or [])
        out.update(genres=i.get("Genres") or [], rating=i.get("OfficialRating"), community_rating=i.get("CommunityRating"),
                   audio=[{"index": m.get("Index"), "lang": m.get("Language"), "title": m.get("DisplayTitle")} for m in streams if m.get("Type") == "Audio"],
                   subtitles=[{"index": m.get("Index"), "lang": m.get("Language"), "title": m.get("DisplayTitle"), "external": bool(m.get("IsExternal"))}
                              for m in streams if m.get("Type") == "Subtitle"],
                    intro=intro_range(i.get("Chapters") or []))
        return out

    def next_episode(self, iid: str) -> dict[str, Any] | None:
        """The episode after this one in Jellyfin's own series order (owner 2026-11-29: Next episode everywhere),
        or None for a film / the last episode. Missing (virtual) episodes are skipped."""
        uid = self._user_id()
        i = self.http.call(f"/Items/{iid}?userId={uid}")
        sid = i.get("SeriesId")
        if i.get("Type") != "Episode" or not sid:
            return None
        r = self.http.call(f"/Shows/{sid}/Episodes?userId={uid}&startItemId={iid}&limit=6&isMissing=false"
                           "&fields=Overview")
        rows = [e for e in r.get("Items", []) if e.get("Id") != iid and e.get("LocationType") != "Virtual"]
        return self.item_row(rows[0]) if rows else None

    PROFILE = {"MaxStreamingBitrate": 40_000_000, "MaxStaticBitrate": 100_000_000,
               "DirectPlayProfiles": [{"Container": "mp4,m4v,mkv,webm,mov", "Type": "Video", "VideoCodec": "h264,hevc,vp9,av1",
                                       "AudioCodec": "aac,mp3,opus,ac3,eac3,flac,vorbis"}],
               "TranscodingProfiles": [{"Container": "mp4", "Type": "Video", "Protocol": "http", "VideoCodec": "h264", "AudioCodec": "aac",
                                        "Context": "Streaming", "MaxAudioChannels": "2"}],
               "SubtitleProfiles": [{"Format": "vtt", "Method": "External"}, {"Format": "srt", "Method": "External"}]}

    @classmethod
    def profile(cls, max_bitrate: int = 0, video_codecs: list[str] | None = None, audio_codecs: list[str] | None = None,
                transcode: bool = False) -> dict[str, Any]:
        """The device profile for one play request. The phone (2.66+) sends the codecs it can really decode, so a film is
        direct-played whenever that phone can and transcoded only when it must; `transcode` = it could not decode the
        direct stream after all (no direct play this time). Without them, the generic profile above."""
        def clean(v: list[str] | None) -> str:
            return ",".join(dict.fromkeys(c for c in (re.sub(r"[^a-z0-9_]", "", str(x).lower()) for x in (v or [])[:24]) if c))
        out: dict[str, Any] = {**cls.PROFILE}
        if max_bitrate:
            out["MaxStreamingBitrate"] = int(max_bitrate)
            out["MaxStaticBitrate"] = min(int(max_bitrate), out["MaxStaticBitrate"])
        vc, ac = clean(video_codecs), clean(audio_codecs)
        if vc or ac:
            dp = dict(cls.PROFILE["DirectPlayProfiles"][0])
            if vc:
                dp["VideoCodec"] = vc
            if ac:
                dp["AudioCodec"] = ac
            out["DirectPlayProfiles"] = [dp]
        if transcode:
            out["DirectPlayProfiles"] = []
        return out

    def playback(self, iid: str, start_s: int = 0, max_bitrate: int = 0, audio: int | None = None, subtitle: int | None = None,
                 video_codecs: list[str] | None = None, audio_codecs: list[str] | None = None, transcode: bool = False) -> dict[str, Any]:
        """How the phone can play it: {method: direct|transcode, path (Jellyfin URL path, query included), container,
        media_source_id, play_session, start_s, duration_s, subtitles: [{index, lang, title, path}]}"""
        body: dict[str, Any] = {"UserId": self._user_id(), "DeviceProfile": self.profile(max_bitrate, video_codecs, audio_codecs, transcode),
                                "StartTimeTicks": int(start_s) * 10_000_000, "AutoOpenLiveStream": True}
        if transcode:
            body.update(EnableDirectPlay=False, EnableDirectStream=False)
        if audio is not None:
            body["AudioStreamIndex"] = int(audio)
        if subtitle is not None:
            body["SubtitleStreamIndex"] = int(subtitle)
        r = self.http.call(f"/Items/{iid}/PlaybackInfo?userId={self._user_id()}", body, "POST")
        ms = (r.get("MediaSources") or [{}])[0]
        msid, ps = ms.get("Id", ""), r.get("PlaySessionId", "")
        if (not transcode and (ms.get("SupportsDirectPlay") or ms.get("SupportsDirectStream"))) or not ms.get("TranscodingUrl"):
            method, container = "direct", (ms.get("Container") or "mkv").split(",")[0]
            path = f"/Videos/{iid}/stream?static=true&mediaSourceId={msid}&playSessionId={ps}"
        else:
            method, container = "transcode", ms.get("TranscodingContainer") or "mp4"
            path = ms["TranscodingUrl"]
            path = path if path.startswith("/") else "/" + path
        subs = []
        for m in ms.get("MediaStreams") or []:
            if m.get("Type") == "Subtitle" and (m.get("IsExternal") or m.get("IsTextSubtitleStream")):
                subs.append({"index": m.get("Index"), "lang": m.get("Language"), "title": m.get("DisplayTitle"),
                             "path": f"/Videos/{iid}/{msid}/Subtitles/{m.get('Index')}/Stream.vtt"})
        ticks = ms.get("RunTimeTicks") or 0
        return {"method": method, "path": path, "container": container, "media_source_id": msid, "play_session": ps,
                "start_s": int(start_s), "duration_s": ticks // 10_000_000 if ticks else None, "size": int(ms.get("Size") or 0),
                "subtitles": subs}

    def original(self, iid: str) -> dict[str, Any]:
        """2026-12-08 (owner: episodes failed with "Jellyfin wants to transcode this file"): the item's ORIGINAL file as a
        static stream - what a phone copy needs, whatever Jellyfin would do for live playback. {path, container, size}"""
        r = self.http.call(f"/Items/{iid}/PlaybackInfo?userId={self._user_id()}", {"UserId": self._user_id()}, "POST")
        ms = (r.get("MediaSources") or [{}])[0]
        msid = ms.get("Id") or iid
        return {"method": "direct", "path": f"/Videos/{iid}/stream?static=true&mediaSourceId={msid}",
                "container": (ms.get("Container") or "mkv").split(",")[0], "size": int(ms.get("Size") or 0)}

    def download_chunk(self, path: str, offset: int, length: int) -> tuple[bytes, int]:
        """One range of a direct-play stream, for the phone's offline copy. Returns (bytes, total size)."""
        import urllib.request
        req = urllib.request.Request(self.url + path, headers={**self.http.headers, "Range": f"bytes={offset}-{offset + max(0, length) - 1}",
                                                              "Accept": "*/*"})
        with urllib.request.urlopen(req, timeout=120) as r:  # noqa: S310 - the owner chose this server
            data = r.read(max(0, length))
            cr = r.headers.get("Content-Range", "")
            total = int(cr.rsplit("/", 1)[1]) if "/" in cr and cr.rsplit("/", 1)[1].isdigit() else 0
            if not total and r.headers.get("Content-Length"):
                total = int(r.headers["Content-Length"]) + offset
            return data, total

    def report(self, event: str, iid: str, position_s: float, paused: bool = False, media_source_id: str = "", play_session: str = "") -> None:
        """start | progress | stop - so Jellyfin keeps the resume point and marks it watched at the end."""
        path = {"start": "/Sessions/Playing", "progress": "/Sessions/Playing/Progress", "stop": "/Sessions/Playing/Stopped"}[event]
        body = {"ItemId": iid, "PositionTicks": int(float(position_s) * 10_000_000), "IsPaused": bool(paused), "CanSeek": True,
                "PlayMethod": "DirectPlay"}
        if media_source_id:
            body["MediaSourceId"] = media_source_id
        if play_session:
            body["PlaySessionId"] = play_session
        self.http.call(path, body, "POST")

    # ---- other devices (TV, console): Jellyfin sessions can be commanded from the server ------------------------
    def devices(self) -> list[dict[str, Any]]:
        """Jellyfin clients that can play something: TV, console, phone - from /Sessions."""
        out = []
        for s in self.http.call("/Sessions") or []:
            label = f"{s.get('DeviceName') or ''} {s.get('Client') or ''}".lower()
            if any(k in label for k in ("tv", "chromecast", "roku", "fire tv", "tizen", "webos", "android tv", "appletv", "kodi")):
                kind = "tv"
            elif any(k in label for k in ("xbox", "playstation", "ps4", "ps5", "nintendo", "switch", "console")):
                kind = "console"
            else:
                kind = "other"
            now = s.get("NowPlayingItem") or {}
            state = s.get("PlayState") or {}
            out.append({"id": s.get("Id", ""), "device_id": s.get("DeviceId", ""), "name": str(s.get("DeviceName") or s.get("Client") or "Unknown device")[:100],
                        "client": str(s.get("Client") or "")[:60], "kind": kind, "user": str(s.get("UserName") or ""),
                        "playing": str(now.get("Name") or "")[:120], "paused": bool(state.get("IsPaused")),
                        "volume": state.get("VolumeLevel")})
        return out

    def play_on(self, session_id: str, item_id: str, start_s: int = 0) -> None:
        """Ask a Jellyfin client (TV / console) to play an item now: Jellyfin's PlayMedia remote command."""
        from urllib.parse import urlencode
        if not session_id or not item_id:
            raise ValueError("pick a device and something to play")
        q = urlencode({"itemIds": str(item_id), "playCommand": "PlayNow", "startPositionTicks": int(start_s) * 10_000_000})
        self.http.call(f"/Sessions/{session_id}/Playing?{q}", None, "POST")

    NAV = {"MoveUp", "MoveDown", "MoveLeft", "MoveRight", "Select", "Back", "GoHome", "ToggleContextMenu",
           "ToggleOsdMenu", "PageUp", "PageDown", "GoToSearch", "GoToSettings", "ToggleFullscreen", "DisplayContent"}

    def command(self, session_id: str, command: str, arguments: dict[str, Any] | None = None) -> None:
        """Pause, Unpause, Stop, VolumeUp, VolumeDown, Mute, Seek ... on a Jellyfin client."""
        allowed = {"Pause", "Unpause", "PlayPause", "Stop", "Play", "NextTrack", "PreviousTrack", "VolumeUp", "VolumeDown", "Mute", "Unmute", "Seek"}
        if command in self.NAV and session_id:
            # 2026-11-29 (owner: a digital remote for the TV): navigation is a Jellyfin "general command"
            self.http.call(f"/Sessions/{session_id}/Command", {"Name": command, "Arguments": arguments or {}}, "POST")
            return
        if command not in allowed or not session_id:
            raise ValueError("unknown TV command")
        self.http.call(f"/Sessions/{session_id}/RemoteCommand", {"Command": command, "Arguments": arguments or {}}, "POST")

    def set_volume(self, session_id: str, level: int) -> None:
        self.http.call(f"/Sessions/{session_id}/SetVolume?volume={max(0, min(int(level), 100))}", None, "POST")

    def set_played(self, iid: str, played: bool) -> None:
        self.http.call(f"/UserPlayedItems/{iid}?userId={self._user_id()}", {} if played else None, "POST" if played else "DELETE")

    def image(self, iid: str, kind: str = "Primary", width: int = 400) -> tuple[bytes, str]:
        kind = kind if kind in ("Primary", "Backdrop", "Thumb", "Logo") else "Primary"
        return self.http.raw(f"/Items/{iid}/Images/{kind}?maxWidth={max(64, min(int(width), 1920))}&quality=85")

    def scan(self) -> None:
        self.http.call("/Library/Refresh", {}, "POST")

    def overview(self) -> dict[str, Any]:
        out: dict[str, Any] = {"info": self.info()}
        for k, f in (("counts", self.counts), ("libraries", self.libraries), ("latest", self.latest), ("playing", self.now_playing)):
            try:
                out[k] = f()
            except Exception as e:  # noqa: BLE001 - one broken call should not hide the rest
                out[k] = [] if k != "counts" else {}
                out.setdefault("errors", []).append(f"{k}: {e}"[:100])
        return out


# --------------------------------------------------------------------------- status helpers
def media_word(kind: str) -> str:
    """A friendly word for a Jellyfin item type."""
    return {"Movie": "film", "Series": "series", "Episode": "episode", "Audio": "song",
            "MusicAlbum": "album", "MusicArtist": "artist"}.get(str(kind), str(kind or "item"))


def item_line(item: dict[str, Any]) -> str:
    """One line for a Jellyfin item: name, type and year."""
    i = item or {}
    line = f"{i.get('name') or '?'} - {media_word(i.get('type'))}"
    if i.get("year"):
        line += f" ({i['year']})"
    return line


def counts_text(counts: dict[str, int]) -> str:
    """A plain line of library counts for a status card."""
    c = counts or {}
    return (f"{int(c.get('movies') or 0)} films, {int(c.get('series') or 0)} series, "
            f"{int(c.get('episodes') or 0)} episodes, {int(c.get('songs') or 0)} songs")


def playing_line(session: dict[str, Any]) -> str:
    """One line for a now-playing session: who, what and play / pause / transcode state."""
    s = session or {}
    title = str(s.get("series") or s.get("title") or "?")[:50]
    bits = [str(s.get("user") or "?") + ": " + title]
    if s.get("paused"):
        bits.append("paused")
    if s.get("transcoding"):
        bits.append("transcoding")
    return " - ".join(bits)


def overview_summary(overview: dict[str, Any]) -> dict[str, Any]:
    """A status card for Jellyfin: item counts, watching and any call errors."""
    o = overview or {}
    counts = o.get("counts") or {}
    playing = o.get("playing") or []
    errors = o.get("errors") or []
    total = sum(int(v or 0) for v in counts.values() if isinstance(v, (int, float)))
    return {"items": total, "playing": len(playing), "errors": len(errors),
            "text": f"{total} items, {len(playing)} watching" + (f", {len(errors)} error{'s' if len(errors) != 1 else ''}" if errors else "")}
