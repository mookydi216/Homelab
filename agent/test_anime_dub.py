"""2026-11-30 owner: find/download English-dub anime. Pure filter tests. Run: python test_anime_dub.py"""
import anime_audio


def test_dub_titles_are_recognised_without_catching_subtitles():
    assert anime_audio.is_english_dub("[Group] Show - 01 [English Dub][1080p]")
    assert anime_audio.is_english_dub("Show S01E01 (Dual Audio)")
    assert anime_audio.is_english_dub("Show - 01 [EngDub]")
    assert anime_audio.is_english_dub("Show - 01 Dubbed")
    assert not anime_audio.is_english_dub("Show - 01 [English subs]")
    assert not anime_audio.is_english_dub("Show - 01 [Subbed]")
    assert not anime_audio.is_english_dub("")


def test_dubbed_first_keeps_every_row():
    rows = [{"title": "Show subbed", "seeders": 90}, {"title": "Show English Dub", "seeders": 2},
            {"title": "Show dual audio", "seeders": 1}]
    got = anime_audio.dubbed_first(rows)
    assert [r["title"] for r in got][:2] == ["Show English Dub", "Show dual audio"]
    assert len(got) == 3 and rows[0]["title"] == "Show subbed"   # input is not mutated


class _FakeSonarr:
    base = "http://sonarr-test"

    def __init__(self):
        self.cfs, self.profiles, self.posts = [], [{"id": 4, "name": "HD-1080p", "items": [], "cutoff": 9}], []

    def call(self, path, body=None, method=None, headers=None):
        if path == "/customformat" and body is None:
            return self.cfs
        if path == "/customformat":
            self.posts.append(path)
            cf = {**body, "id": 7}
            self.cfs.append(cf)
            return cf
        if path == "/qualityprofile" and body is None:
            return self.profiles
        if path == "/qualityprofile":
            self.posts.append(path)
            prof = {**body, "id": 9}
            self.profiles.append(prof)
            return prof
        if path == "/tag":
            return [{"id": 1, "label": "anime-dub"}]
        return {}


def test_dub_profile_is_made_once_and_prefers_dub_releases():
    import arr
    a = arr.Arr.__new__(arr.Arr)
    a.app, a.http = "sonarr", _FakeSonarr()
    assert a._dub_profile_id() == 9
    assert a._dub_profile_id() == 9                      # reused, not created again
    assert a.http.posts == ["/customformat", "/qualityprofile"]
    prof = a.http.profiles[-1]
    assert prof["formatItems"] == [{"format": 7, "name": arr.Arr.DUB_FORMAT, "score": 100}]
    assert prof["minFormatScore"] == 0 and prof["cutoffFormatScore"] == 100 and prof["upgradeAllowed"] is True
    import re
    rx = re.compile(a.http.cfs[0]["specifications"][0]["fields"][0]["value"])
    assert rx.search("[SubsPlease] Show - 01 (1080p) [Dual Audio]") and rx.search("Show S01 1080p English Dub")
    assert not rx.search("Show S01 1080p English Subtitles")


def test_radarr_never_gets_a_dub_profile():
    import arr
    a = arr.Arr.__new__(arr.Arr)
    a.app, a.http = "radarr", _FakeSonarr()
    assert a._dub_profile_id() is None
