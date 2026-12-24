"""Tests for game_mode.py (tasklist and docker are stood in for) - run: python test_game_mode.py"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import game_mode as g

TMP = Path(tempfile.mkdtemp())


class Fake:
    def __init__(self) -> None:
        self.procs = '"explorer.exe","1","Console","1","150.000 K"\r\n"steam.exe","2","Console","1","600,000 K"\r\n'
        self.running = set(g.DEFAULT_STOP) | {"adguard", "jellyfin", "homeassistant"}
        self.calls: list[list[str]] = []
        self.t = 1_000_000.0

    def run(self, cmd: list[str], timeout: int) -> tuple[int, str]:
        self.calls.append(cmd)
        if cmd[0] == g.TASKLIST:
            return 0, self.procs
        if cmd[:2] == ["docker", "ps"]:
            return 0, "\n".join(sorted(self.running))
        if cmd[:2] == ["docker", "stop"]:
            self.running -= set(cmd[4:])
            return 0, ""
        if cmd[:2] == ["docker", "start"]:
            self.running |= set(cmd[2:])
            return 0, ""
        return 1, "?"

    def game(self, name: str = "KSP_x64.exe", kb: str = "5.123.456 K") -> None:
        self.procs += f'"{name}","99","Console","1","{kb}"\r\n'

    def quit(self) -> None:
        self.procs = self.procs.split('"KSP_x64.exe"')[0]


class OnWsl(g.GameMode):
    available = True  # tasklist.exe "exists"


def make(f: Fake, cfg: dict | None = None) -> g.GameMode:
    (TMP / "idx.json").write_text(json.dumps({"names": ["ksp_x64.exe", "noita.exe"], "at": f.t}))
    (TMP / "st.json").unlink(missing_ok=True)
    return OnWsl(cfg or {}, TMP / "st.json", TMP / "idx.json", run=f.run, now=lambda: f.t, log=lambda m: None)


def test_parse_tasklist_locales():
    out = g.parse_tasklist('"A.exe","1","Console","1","1.024 K"\r\n"b.EXE","2","Console","1","2,048,000 K"\r\n')
    assert out == {"a.exe": 1, "b.exe": 2000}


def test_pause_after_two_polls_and_resume_after_delay():
    f = Fake()
    gm = make(f)
    gm.tick()
    assert not gm.state["held"]
    f.game()
    gm.tick()
    assert not gm.state["held"], "one sighting is not enough"
    gm.tick()
    assert gm.state["held"] == g.DEFAULT_STOP and not (f.running & set(g.DEFAULT_STOP))
    assert {"adguard", "jellyfin", "homeassistant"} <= f.running, "essentials keep running"
    assert g.HELD == set(g.DEFAULT_STOP)
    stop = next(c for c in f.calls if c[:2] == ["docker", "stop"])
    assert stop[2:4] == ["-t", "30"]
    f.quit()
    f.t += 120
    gm.tick()
    assert gm.state["held"], "waits resume_after_min"
    f.t += 240
    gm.tick()
    assert not gm.state["held"] and set(g.DEFAULT_STOP) <= f.running and not g.HELD
    start = next(c for c in f.calls if c[:2] == ["docker", "start"])
    assert start[2] == "romm-db" and start[-1] == "immich_server", "databases first"


def test_playing_ends_when_the_game_does():
    import game_mode_state
    f, old = Fake(), game_mode_state.CONFIG_PATH
    gm = make(f)
    gm.state_path = TMP / "game-mode.json"
    game_mode_state.CONFIG_PATH = TMP / "config.toml"
    try:
        f.game()
        gm.tick()
        assert game_mode_state.playing()
        f.quit()
        f.t += 60
        gm.tick()
        assert not game_mode_state.playing() and gm.status()["last_game"] == "ksp_x64.exe"
    finally:
        game_mode_state.CONFIG_PATH = old


def test_small_or_unknown_processes_do_not_count():
    f = Fake()
    gm = make(f)
    f.game("noita.exe", "120,000 K")  # known game but tiny: a menu/launcher stub
    f.game("someapp.exe", "9.000.000 K")  # big but not a game
    for _ in range(3):
        gm.tick()
    assert not gm.state["held"]


def test_extra_processes_and_only_running_ones():
    f = Fake()
    f.running.discard("romm")
    gm = make(f, {"processes": ["retroarch"], "confirm_polls": 1})
    f.game("retroarch.exe", "80,000 K")
    gm.tick()
    assert "romm" not in gm.state["held"] and "romm-db" in gm.state["held"]
    f.procs = ""
    f.t += 600
    gm.tick()
    assert "romm" not in f.running, "never starts what it did not stop"


def test_modes_and_restart_survival():
    f = Fake()
    gm = make(f)
    gm.set_mode("on")
    assert gm.state["held"]
    gm2 = g.GameMode({}, TMP / "st.json", TMP / "idx.json", run=f.run, now=lambda: f.t, log=lambda m: None)
    assert gm2.state["held"] and gm2.state["mode"] == "on", "state survives an agent restart"
    gm.set_mode("off")
    assert not gm.state["held"] and set(g.DEFAULT_STOP) <= f.running
    try:
        gm.set_mode("turbo")
        raise AssertionError("bad mode accepted")
    except ValueError:
        pass


def test_scan_skips_helpers(tmp: Path = TMP / "games"):
    for rel in ("Kerbal Space Program/KSP_x64.exe", "Kerbal Space Program/UnityCrashHandler64.exe",
                "wallpaper_engine/wallpaper64.exe", "Game/_CommonRedist/vc_redist.x64.exe", "Game/Game.exe",
                "Game/unins000.exe", "Elite/EDLaunch.exe", "Avorion/bin/AvorionServer.exe"):
        p = tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"")
    assert g.scan_games([str(tmp)]) == ["edlaunch.exe", "game.exe", "ksp_x64.exe"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
