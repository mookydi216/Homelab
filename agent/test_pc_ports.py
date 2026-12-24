"""PortMaster catalogue browse + ready-to-run download (2026-12-21).

Covers the new path that pulls a self-contained port straight from PortMaster's catalogue (e.g. Celeste
Classic / Celeste 64), and the refusal for a port that needs the user's own game copy (e.g. Celeste full,
Binding of Isaac: Rebirth) - that one stays on the owned-game ~/Games/PC flow, never downloading assets.
"""
from __future__ import annotations

import json
import time
import subprocess
import types
import zipfile
from pathlib import Path
from typing import Any

import pc_ports
import pytest

import port_agent


def _cache(tmp_path: Path) -> Path:
    data = {
        "ports": {
            "cceleste.zip": {
                "attr": {"title": "Celeste Classic", "rtr": True, "runtime": [], "genres": ["platformer"]},
                "source": {"url": "https://github.com/PortsMaster/PortMaster-New/releases/download/a/cceleste.zip", "md5": ""},
            },
            "celeste.zip": {
                "attr": {"title": "Celeste", "rtr": False, "runtime": ["mono"], "inst": "Copy your own game into gamedata."},
                "source": {"url": "https://github.com/PortsMaster/PortMaster-New/releases/download/a/celeste.zip"},
            },
        },
        "utils": {},
    }
    c = tmp_path / "cat.json"
    c.write_text(json.dumps(data))
    return c


def test_catalog_list_filters_and_marks_ready(tmp_path: Path) -> None:
    cache, pm = _cache(tmp_path), tmp_path / "pm"
    rows = {r["title"]: r for r in pc_ports.catalog_list(cache, pm, q="celeste")}
    assert rows["Celeste Classic"]["ready"] is True
    assert rows["Celeste"]["ready"] is False
    assert rows["Celeste"]["inst"]  # instructions carried through so the UI can say "bring your own copy"
    ready = pc_ports.catalog_list(cache, pm, q="celeste", ready_only=True)
    assert [r["title"] for r in ready] == ["Celeste Classic"]


def test_stage_ready_downloads_self_contained_port(tmp_path: Path) -> None:
    cache, pm = _cache(tmp_path), tmp_path / "pm"
    pm.mkdir()

    def fake_dl(name: str, dest: Path) -> None:
        with zipfile.ZipFile(dest, "w") as z:
            z.writestr("cceleste/cceleste.sh", "#!/bin/sh\n")
            z.writestr("cceleste/data.bin", "x")

    pc_ports.stage_ready("cceleste.zip", pm, cache, download=fake_dl)
    assert (pm / "ports" / "cceleste" / "cceleste.sh").is_file()
    assert pc_ports.is_staged(pm, "cceleste.zip")
    assert pc_ports._jobs["cceleste.zip"]["state"] == "ready"


def test_stage_ready_refuses_port_that_needs_owned_copy(tmp_path: Path) -> None:
    cache, pm = _cache(tmp_path), tmp_path / "pm"
    pm.mkdir()
    pc_ports.stage_ready("celeste.zip", pm, cache, download=lambda n, d: None)
    j = pc_ports._jobs["celeste.zip"]
    assert j["state"] == "error" and "your own copy" in j["why"]
    assert not (pm / "ports" / "celeste").exists()


def _owned(tmp_path: Path, inst: str) -> tuple[Path, Path, Path]:
    """A made-up game with its port: (games folder, portmaster folder, catalogue)."""
    game = tmp_path / "games" / "Moss Kingdom"
    game.mkdir(parents=True)
    (game / "data.win").write_bytes(b"level data")
    (game / "theme.ogg").write_bytes(b"music")
    (game / "setup.exe").write_bytes(b"exe")
    cache = tmp_path / "cat.json"
    cache.write_text(json.dumps({"utils": {}, "ports": {"mosskingdom.zip": {
        "attr": {"title": "Moss Kingdom", "rtr": False, "inst": inst},
        "source": {"url": "https://github.com/PortsMaster/PortMaster-New/releases/download/a/mosskingdom.zip"}}}}))
    (tmp_path / "pm").mkdir()
    return tmp_path / "games", tmp_path / "pm", cache


def _port_zip(_name: str, dest: Path) -> None:
    with zipfile.ZipFile(dest, "w") as z:
        z.writestr("Moss Kingdom.sh", "#!/bin/sh\n")
        z.writestr("mosskingdom/README.md", "read me")


def _agent(monkeypatch: Any, act: Any) -> None:
    """OpenCode, but `act(port folder)` does the work and says the last line."""
    def run(argv: list[str], **_kw: Any) -> Any:
        if "models" in argv:
            return types.SimpleNamespace(stdout="opencode/big-pickle\nopencode/other-free\nopencode/paid\n", stderr="")
        port = Path(argv[argv.index("/work/port") - 1])
        return types.SimpleNamespace(stdout=act(port, argv), stderr="")
    monkeypatch.setattr(port_agent.shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setattr(port_agent, "binary", lambda: Path("/usr/bin/true"))
    monkeypatch.setattr(port_agent.place, "__defaults__", (run,))


def test_agent_places_files_and_only_the_games_files_stay(tmp_path: Path, monkeypatch: Any) -> None:
    games, pm, cache = _owned(tmp_path, "Copy data.win and the .ogg files into the assets folder.")

    def act(port: Path, _argv: list[str]) -> str:
        a = port / "mosskingdom" / "assets"
        a.mkdir()
        (a / "data.win").write_bytes(b"level data")
        (a / "theme.ogg").write_bytes(b"music")
        (a / "extra.sh").write_text("made up by the agent")
        (a / "link").symlink_to("/etc/passwd")
        (port / "Moss Kingdom.sh").write_text("changed")
        return "> build\n**DONE**"

    _agent(monkeypatch, act)
    assert pc_ports.ready_games(games, pm, cache) == {}
    pc_ports.stage("Moss Kingdom", games, pm, cache, _port_zip, {"enabled": True})
    assert pc_ports._jobs["Moss Kingdom"]["state"] == "ready"
    assets = pm / "ports" / "mosskingdom" / "assets"
    assert sorted(p.name for p in assets.iterdir()) == ["data.win", "theme.ogg"]
    assert (pm / "ports" / "Moss Kingdom.sh").read_text() == "#!/bin/sh\n"
    assert pc_ports.ready_games(games, pm, cache) == {"Moss Kingdom": "mosskingdom.zip"}
    assert pc_ports.status(games, pm, cache)[0]["staged"] is True
    assert not list(pm.glob("pcport-*"))


def test_agent_says_the_files_do_not_fit(tmp_path: Path, monkeypatch: Any) -> None:
    games, pm, cache = _owned(tmp_path, "Requires the Linux version. Copy it into gamedata.")
    _agent(monkeypatch, lambda _p, _a: "FAILED: the port needs the Linux version")
    pc_ports.stage("Moss Kingdom", games, pm, cache, _port_zip, {"enabled": True})
    j = pc_ports._jobs["Moss Kingdom"]
    assert j["state"] == "error" and "Linux version" in j["why"]
    assert not (pm / "ports" / "mosskingdom").exists()


def test_no_model_answers(tmp_path: Path, monkeypatch: Any) -> None:
    games, pm, cache = _owned(tmp_path, "Copy data.win into the assets folder.")
    asked = []
    _agent(monkeypatch, lambda _p, a: asked.append(a[a.index("-m") + 1]) or "Error: Free usage limit reached.")
    pc_ports.stage("Moss Kingdom", games, pm, cache, _port_zip, {"enabled": True, "models": ["other-free"]})
    assert asked == ["opencode/other-free", "opencode/big-pickle"]   # never the paid one
    assert pc_ports._jobs["Moss Kingdom"]["state"] == "waiting"
    assert not (pm / "ports" / "mosskingdom").exists()


def test_without_the_agent_only_plain_gamedata_ports_work(tmp_path: Path) -> None:
    games, pm, cache = _owned(tmp_path, "Copy all game files into mosskingdom/gamedata.")
    pc_ports.stage("Moss Kingdom", games, pm, cache, _port_zip)
    assert (pm / "ports" / "mosskingdom" / "gamedata" / "data.win").is_file()
    assert (games / "Moss Kingdom" / "data.win").is_file()   # the owner's copy stays
    assert not pc_ports._plain("copy data.win into the assets folder", "mosskingdom")
    assert not pc_ports._plain("into mosskingdom/gamedata, music into mosskingdom/audio", "mosskingdom")


def test_a_port_from_before_the_agent_is_made_again_when_its_files_are_in_the_wrong_place(tmp_path: Path) -> None:
    (tmp_path / "ports/mosskingdom/gamedata/game").mkdir(parents=True)
    assert not pc_ports.has_game(tmp_path, "mosskingdom.zip", {}, "Copy Audio/ directly into the mosskingdom/ folder, alongside the engine.")
    assert pc_ports.has_game(tmp_path, "mosskingdom.zip", {}, "Copy everything into the mosskingdom/gamedata folder.")


def test_a_silent_model_is_stopped_and_a_working_one_is_not(tmp_path: Path) -> None:
    sh = ["/bin/sh", "-c"]
    start = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        port_agent.watched([*sh, "echo hello; exec sleep 60"], timeout=100, watch=[tmp_path], silence=4)
    assert time.monotonic() - start < 20
    busy = f"for i in 1 2 3 4 5 6 7 8 9 10 11 12; do echo x >> {tmp_path}/f; sleep 1; done; echo DONE"
    assert port_agent.watched([*sh, busy], timeout=100, watch=[tmp_path], silence=7).stdout.strip() == "DONE"
    with pytest.raises(subprocess.TimeoutExpired):
        port_agent.watched([*sh, "exec sleep 60"], timeout=1)
