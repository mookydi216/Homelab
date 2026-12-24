"""Tests for the second batch of TestMode-only improvements. Run: python test_improvements_batch2.py"""
from __future__ import annotations

import os
import tempfile
import time
import types
from pathlib import Path

import converter
import download_sorter
import file_manager as fm
import gaming_pc
import media_library
import quick_notes
import reminders
import system_health
import tunnel_guard
import vm


def test_notes_pin_and_markdown_export():
    n = quick_notes.Notes(Path(tempfile.mkdtemp()) / "notes")
    a = n.add("Old", "first", "work")
    b = n.add("New", "second", "home")
    assert n.list()["notes"][0]["id"] == b["id"]
    n.pin(a["id"])
    assert n.list()["notes"][0]["id"] == a["id"]
    assert n.get(a["id"])["pinned"] is True
    n.pin(a["id"], False)
    assert n.get(a["id"])["pinned"] is False
    assert {x["id"] for x in n.list()["notes"]} == {a["id"], b["id"]}
    md = n.export(a["id"])
    assert md.startswith("# Old\n") and "#work" in md
    all_md = n.export_all()
    assert "# Old" in all_md and "# New" in all_md and "---" in all_md


def test_vm_snapshot_config_and_wait_ready():
    d = Path(tempfile.mkdtemp())
    v = vm.LinuxVM(d / "vm", port=5911, memory=4096, cpus=4, disk_gb=32, hostname="vm-one")
    v.folder.mkdir(parents=True)
    v.disk.write_bytes(b"disk")
    s = v.snapshot("before reset")
    assert s["snapshot"].startswith("snap-before-reset-") and (v.folder / s["snapshot"]).exists()
    c = v.config_view()
    assert c["memory_mb"] == 4096 and c["cpus"] == 4 and c["disk_gb"] == 32 and c["hostname"] == "vm-one"
    real = vm.LinuxVM.check
    vm.LinuxVM.check = lambda self: {"ready": True, "detail": "up"}
    try:
        assert v.wait_ready(timeout=2, interval=0.1)["ready"] is True
    finally:
        vm.LinuxVM.check = real


def test_file_text_compare_and_kind_filter():
    d = Path(tempfile.mkdtemp())
    (d / "a.txt").write_text("hello", encoding="utf-8")
    (d / "b.txt").write_text("hello", encoding="utf-8")
    (d / "c.txt").write_text("hellX", encoding="utf-8")
    (d / "pic.jpg").write_bytes(b"x")
    f = fm.FileManager(lambda: [fm.Root("r", "R", d)])
    assert f.read_text("r", "a.txt")["text"] == "hello"
    assert f.write_text("r", "new.md", "# Hi")["size"] == 4
    assert (d / "new.md").read_text(encoding="utf-8") == "# Hi"
    assert f.compare("r", "a.txt", "r", "b.txt")["equal"] is True
    diff = f.compare("r", "a.txt", "r", "c.txt")
    assert diff["equal"] is False and diff["first_diff"] == 4
    assert [e["name"] for e in f.list("r", kind="image")["entries"]] == ["pic.jpg"]
    assert len(f.list("r", kind="document")["entries"]) == 4


def test_converter_fade_and_rotate_commands():
    have = {"ffmpeg": True}
    assert "fade" in [t.get("op") for t in converter.targets("mp3", have)]
    assert "rotate" in [t.get("op") for t in converter.targets("mp4", have)]
    info = {"duration": 30.0, "streams": []}
    c = converter.Converter.__new__(converter.Converter)
    c._probe = lambda src: info
    cmds: list[list[str]] = []
    c._exec = lambda j, cmd, *a: cmds.append(cmd)
    j = types.SimpleNamespace(op="fade", to="mp3", options={"fade_in": 1, "fade_out": 2}, stage="")
    c._ffmpeg_audio(j, Path("."), Path("in.mp3"), Path("out.mp3"))
    joined = " ".join(cmds[-1])
    assert "afade=t=in:st=0:d=1" in joined and "afade=t=out:st=28.0:d=2" in joined
    j = types.SimpleNamespace(op="rotate", to="mp4", options={"rotate": 90}, stage="")
    c._ffmpeg_video(j, Path("."), Path("in.mp4"), Path("out.mp4"))
    assert "transpose=1" in " ".join(cmds[-1])


def test_tv_episode_parser():
    assert download_sorter.guess_episode("Show.Name.S02E05.1080p.mkv") == {"show": "Show Name", "season": 2, "episode": 5}
    assert download_sorter.guess_episode("Another Show - 1x04.mp4") is None  # only the common SxxExx form is claimed
    assert download_sorter.guess_episode("Film (2024).mkv") is None


def test_tunnel_rules_snapshot_restore():
    old = tunnel_guard.snapshot()
    try:
        tunnel_guard.set_allowed(["books"])
        saved = tunnel_guard.snapshot()
        tunnel_guard.set_allowed(["videos", "big"])
        tunnel_guard.restore(saved)
        assert tunnel_guard.allowed == {"books"}
    finally:
        tunnel_guard.restore(old)


def test_gaming_pc_sleep_reason():
    pc = gaming_pc.GamingPC(Path(tempfile.mkdtemp()) / "pc.json")
    assert "switched off" in pc.sleep_reason()["reason"]
    pc.cfg.update({"auto_sleep": True, "idle_minutes": 1})
    pc.live["online"] = True
    pc.quiet_since = pc.now() - 120
    assert pc.sleep_reason()["eligible"] is True
    pc.live["helper"] = {"games": ["A game"]}
    assert "A game" in pc.sleep_reason()["reason"]


def test_media_library_find_and_stats():
    d = Path(tempfile.mkdtemp())
    (d / "Dune Part One.epub").write_bytes(b"a" * 100)
    (d / "Dune Messiah.epub").write_bytes(b"b" * 50)
    (d / "Other.pdf").write_bytes(b"c")
    lib = media_library.Library({"books": [str(d)]})
    hits = lib.find_by_name("books", "dune part")
    assert [x["name"] for x in hits["items"]] == ["Dune Part One.epub"]
    st = lib.stats("books")
    assert st["items"] == 3 and st["bytes"] == 151 and st["by_ext"]["epub"]["count"] == 2


def test_system_health_snapshot(monkeypatch=None):
    d = Path(tempfile.mkdtemp())
    class U:
        total, free, used = 1000, 100, 900
    import shutil
    real = shutil.disk_usage
    shutil.disk_usage = lambda p: U()
    try:
        s = system_health.snapshot(paths=[d], ports=[], warn_disk=90)
        assert s["ok"] is False and s["disk"][str(d)]["percent"] == 90.0
        assert "90" in s["warnings"][0]
        assert system_health.snapshot(paths=[d], ports=[], warn_disk=95)["ok"] is True
    finally:
        shutil.disk_usage = real


def test_reminder_times_are_local():
    old = os.environ.get("TZ")
    os.environ["TZ"] = "Europe/Lisbon"
    time.tzset()
    try:
        assert reminders.parse_due("2027-07-01 09:30") == 1814430600.0      # 08:30 UTC: summer time
    finally:
        os.environ.pop("TZ") if old is None else os.environ.update(TZ=old)
        time.tzset()


def test_reminders_lifecycle():
    r = reminders.Reminders(Path(tempfile.mkdtemp()) / "reminders.json")
    now = time.time()
    a = r.add("Take medicine", "10m", "health, home")
    b = r.add("Pay bill", "2020-01-01", "home")
    assert a["due"] > now and b["due"] < now
    assert [x["id"] for x in r.due(now)] == [b["id"]]
    assert [x["text"] for x in r.list(tag="health")["reminders"]] == ["Take medicine"]
    r.snooze(b["id"], 5)
    assert b["id"] not in [x["id"] for x in r.due(now)]
    s = r.summary()
    assert s["open"] == 2 and s["done"] == 0 and s["total"] == 2
    r.complete(b["id"])
    assert r.summary()["done"] == 1
    r.delete(a["id"])
    assert r.summary()["total"] == 1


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
