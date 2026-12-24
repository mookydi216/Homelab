"""Tests for intro_finder - run: pytest -q test_intro_finder.py (synthetic fingerprints, no ffmpeg)."""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np

import intro_finder as f

FR = f.FRAME_S


def _noise(n: int, seed: int) -> np.ndarray:
    return np.random.default_rng(seed).integers(1, 2**32 - 1, size=n, dtype=np.uint64).astype(np.uint32)


def _episode(opening: np.ndarray, at_s: float, total_s: float, seed: int, flip: int = 0) -> np.ndarray:
    ep = _noise(int(total_s / FR), seed)
    k = int(at_s / FR)
    song = opening.copy()
    if flip:  # a few bits differ (encoding noise) and a short dialogue gap over the song
        song[::3] ^= np.uint32(0b101)  # real encodes keep most values exact: those are the anchors
        song[100:110] = _noise(10, seed + 99)
    ep[k:k + len(song)] = song
    return ep


OPENING = _noise(int(89 / FR), 1)


def test_match_finds_opening_at_different_offsets() -> None:
    a = _episode(OPENING, 63.0, 300, 2)
    b = _episode(OPENING, 118.0, 300, 3, flip=1)
    m = f.match(a, b)
    assert m is not None
    assert abs(m[0] - 63.0) < 0.5 and abs(m[1] - 152.0) < 0.5
    assert abs(m[2] - 118.0) < 0.5 and abs(m[3] - 207.0) < 0.5


def test_no_match_between_unrelated_episodes() -> None:
    assert f.match(_noise(2400, 5), _noise(2400, 6)) is None


def test_short_jingle_is_not_an_intro() -> None:
    jingle = _noise(int(6 / FR), 7)
    assert f.match(_episode(jingle, 10, 300, 8), _episode(jingle, 40, 300, 9)) is None


def test_season_marks_found_and_none() -> None:
    fps = [_episode(OPENING, s, 300, 10 + i) for i, s in enumerate((0.0, 62.0, 118.0))] + [_noise(2400, 20)]
    res = f.season_intros(fps)
    assert abs(res[0][0] - 0.0) < 0.5 and abs(res[1][0] - 62.0) < 0.5 and abs(res[2][0] - 118.0) < 0.5
    assert res[3] is False  # compared with two neighbours and nothing matched: no intro
    assert f.season_intros([_noise(2400, 30)]) == [None]


def test_pick_prefers_the_agreed_segment() -> None:
    assert f.pick([(60.0, 150.0), (61.0, 151.0), (200.0, 260.0)]) == (60.0, 150.0)
    assert f.pick([]) is None


class _Http:
    def __init__(self, eps: list[dict]) -> None:
        self.eps = eps

    def call(self, path: str) -> dict:
        if path.startswith("/Shows/"):
            return {"Items": self.eps}
        if path.startswith("/Items/"):
            iid = path.split("/")[2].split("?")[0]
            return {"Type": "Episode", "SeasonId": "s1", "SeriesId": "show", "SeriesName": "Show", "SeasonName": "S1",
                    "Id": iid}
        if path.startswith("/Items?"):
            return {"Items": [dict(e, SeasonId="s1", SeriesId="show") for e in self.eps]}
        raise AssertionError(path)


class _Jf:
    def __init__(self, eps: list[dict]) -> None:
        self.http = _Http(eps)

    def _user_id(self) -> str:
        return "u"


def _finder(tmp_path: Path, fps: dict[str, np.ndarray], clock=time.time) -> f.IntroFinder:
    eps = [{"Id": k, "Path": f"/media/tv/{k}.mkv", "IndexNumber": n, "ParentIndexNumber": 1, "RunTimeTicks": 1440 * 10**7}
           for n, k in enumerate(fps, 1)]
    calls: list[str] = []

    def fake_fp(path: Path, seconds: float) -> np.ndarray:
        calls.append(path.stem)
        return fps[path.stem]
    for k in fps:
        (tmp_path / f"{k}.mkv").write_bytes(b"x")
    finder = f.IntroFinder(tmp_path / "intros.json", tmp_path / "fp", lambda: _Jf(eps),
                           lambda p: tmp_path / Path(p).name, log=lambda m: None, fingerprinter=fake_fp, clock=clock)
    finder.calls = calls  # type: ignore[attr-defined]
    return finder


def test_request_processes_season_and_caches(tmp_path: Path) -> None:
    fps = {f"e{i}": _episode(OPENING, s, 300, 40 + i) for i, s in enumerate((0.0, 62.0, 118.0))}
    finder = _finder(tmp_path, fps)
    assert finder.lookup("e1") is None
    finder.request("e1")
    assert finder.step() is True
    got = finder.lookup("e1")
    assert got and abs(got["start"] - 62.0) < 0.5 and abs(got["end"] - 151.0) < 0.7
    assert finder.status()["with_intro"] == 3
    # Saved and cached: a new finder reads the result and needs no ffmpeg run for known episodes.
    again = _finder(tmp_path, fps)
    assert again.lookup("e2")["start"] > 117
    again.state["items"].clear()
    again.process_season("s1", "show")
    assert again.calls == []  # type: ignore[attr-defined]


def test_sweep_only_at_night_and_once_a_day(tmp_path: Path) -> None:
    fps = {f"e{i}": _episode(OPENING, 0.0, 300, 60 + i) for i in range(3)}
    noon = time.mktime((2026, 11, 30, 12, 0, 0, 0, 0, -1))
    finder = _finder(tmp_path, fps, clock=lambda: noon)
    assert finder.step() is False and finder.status()["episodes"] == 0
    night = noon + 15 * 3600  # 03:00 next day
    finder.clock = lambda: night
    assert finder.step() is True and finder.status()["with_intro"] == 3
    assert finder.step() is False and finder.state["sweep_day"] == "2026-12-01"


def test_tail_window_and_season_credits() -> None:
    assert f.tail_window(1400) == 350.0 and f.tail_window(3600) == 360.0
    song = _noise(int(60 / FR), 7)
    tails = [_episode(song, 200.0, 300, 11), _episode(song, 150.0, 300, 12), _episode(song, 220.0, 300, 13)]
    out = f.season_credits(tails, [1400.0, 1400.0, 1400.0])
    assert all(isinstance(o, dict) for o in out)
    assert abs(out[0]["start"] - (1400 - len(tails[0]) * FR + 200.0)) < 1.0
    assert f.season_credits([_noise(200, 1), _noise(200, 2), _noise(200, 3)], [900.0] * 3) == [False, False, False]


def test_recap_matches_previous_episode_but_not_the_opening() -> None:
    scene = _noise(int(40 / FR), 21)
    prev = _episode(scene, 800.0, 1200, 22)
    head = _episode(scene, 5.0, 200, 23)
    r = f.find_recap(head, prev)
    assert r is not None and abs(r[0] - 5.0) < 1.0
    assert f.find_recap(head, prev, opening=(0.0, 60.0)) is None            # that stretch IS the opening
    assert f.find_recap(_noise(int(200 / FR), 31), prev) is None


def test_season_finds_credits_and_recap_and_keeps_them(tmp_path: Path) -> None:
    song = _noise(int(70 / FR), 77)                      # ending song
    scene = _noise(int(30 / FR), 78)                     # a scene replayed as a recap in episode 2
    fps = {f"e{i}": _episode(OPENING, 0.0, 300, 90 + i) for i in range(3)}
    fps["e1"][int(100 / FR):int(100 / FR) + len(scene)] = scene
    tails = {f"e{i}": _episode(song, 100.0 + 10 * i, 300, 120 + i) for i in range(3)}
    tails["e0"][int(150 / FR):int(150 / FR) + len(scene)] = scene
    finder = _finder(tmp_path, fps)
    finder.tail_fingerprinter = lambda path, seconds: tails[path.stem]
    finder.process_season("s1", "show")
    got = finder.lookup("e1")
    assert got["credits"]["end"] > got["credits"]["start"] > 1000          # in episode seconds (24 min episode)
    assert abs(got["recap"]["start"] - 100.0) < 1.5 and got["recap"]["end"] > 125
    assert "recap" not in finder.lookup("e0")
    again = _finder(tmp_path, fps)
    assert "credits" in again.lookup("e2")                                   # saved to intros.json
    off = _finder(tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path, fps)
    off.tail_fingerprinter = None
    off.state["items"].clear()
    off.process_season("s1", "show")
    assert "credits" not in off.lookup("e1")
