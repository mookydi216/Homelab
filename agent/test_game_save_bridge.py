"""Tests for the Steam Cloud cycle in game_save_bridge - run: pytest -q test_game_save_bridge.py"""

from __future__ import annotations

import game_save_bridge as gb


def test_due_every_three_hours_or_after_a_handheld_save() -> None:
    st: dict = {}
    assert gb.cloud_due("stardewvalley", st, 20_000)                       # never ran
    st["_cloud"]["stardewvalley"]["last"] = 20_000
    assert not gb.cloud_due("stardewvalley", st, 20_000 + 3600)
    st["_cloud"]["stardewvalley"]["push_at"] = 20_000 + 600
    assert gb.cloud_due("stardewvalley", st, 20_000 + 700)
    assert gb.cloud_due("stardewvalley", {"_cloud": {"stardewvalley": {"last": 0}}}, gb.CYCLE_S + 1)


def test_cycle_skips_when_someone_plays_or_steam_is_off(monkeypatch) -> None:
    calls: list = []
    run = lambda *a, **k: calls.append(a)   # noqa: E731
    monkeypatch.setattr(gb, "steam_running", lambda: True)
    monkeypatch.setattr(gb, "steam_installed", lambda appid: True)
    monkeypatch.setattr(gb, "game_running", lambda g: False)
    monkeypatch.setattr(gb, "pc_playing", lambda: True)
    st: dict = {}
    assert gb.cloud_cycle("stardewvalley", st, run, now=50_000) == "" and calls == []
    monkeypatch.setattr(gb, "pc_playing", lambda: False)
    monkeypatch.setattr(gb, "steam_running", lambda: False)
    assert gb.cloud_cycle("stardewvalley", st, run, now=50_000) == "" and calls == []
    assert gb.cloud_cycle("unknown-game", st, run, now=50_000) == ""


def test_installed_reads_the_steam_manifest(tmp_path, monkeypatch) -> None:
    apps = tmp_path / "steamapps"
    apps.mkdir()
    (apps / "appmanifest_413150.acf").write_text('"AppState"\n{\n\t"StateFlags"\t\t"1026"\n}\n')
    monkeypatch.setattr(gb, "STEAM_DIR", tmp_path)
    assert not gb.steam_installed(413150)                                 # still downloading
    (apps / "appmanifest_413150.acf").write_text('"AppState"\n{\n\t"StateFlags"\t\t"4"\n}\n')
    assert gb.steam_installed(413150)
