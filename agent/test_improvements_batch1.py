"""Tests for the first batch of TestMode-only improvements. Run: python test_improvements_batch1.py"""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
from pathlib import Path

import converter
import download_sorter
import file_manager as fm
import gaming_pc
import media_library
import quick_notes
import tunnel_guard
import vm


def test_vm_cli_and_custom_cloud_init():
    d = Path(tempfile.mkdtemp())
    v = vm.LinuxVM(d / "vm", hostname="My Test VM!", health_text="my vm is up")
    assert v.user_data().startswith("#cloud-config")
    assert "hostname: my-test-vm" in v.user_data()
    assert "echo \"my vm is up\"" in v.user_data()
    assert "local-hostname: my-test-vm" in v.meta_data()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert vm.main(["status", "--folder", str(d / "vm"), "--hostname", "My Test VM!", "--json"]) == 0
    s = json.loads(out.getvalue())
    assert s["hostname"] == "my-test-vm" and "port_conflicts" in s
    assert set(s["port_conflicts"]) == {"vnc", "ssh", "web"}


def test_vm_reset_keeps_the_old_disk():
    d = Path(tempfile.mkdtemp())
    v = vm.LinuxVM(d / "vm")
    v.folder.mkdir(parents=True)
    v.disk.write_bytes(b"old disk")
    v.seed_iso.write_bytes(b"seed")
    real = vm.LinuxVM.install
    vm.LinuxVM.install = lambda self, timeout=300, download=None: {"stage": "ready", "ready": True, "progress": 100, "error": ""}
    try:
        r = v.reset()
        assert r["ready"] is True
        assert any(p.name.startswith("old-") for p in v.folder.glob("old-*.qcow2"))
        assert not v.seed_iso.exists()
    finally:
        vm.LinuxVM.install = real


def test_file_manager_hash_duplicates_and_name_search():
    d = Path(tempfile.mkdtemp())
    (d / "a.txt").write_bytes(b"hello")
    (d / "sub").mkdir()
    (d / "sub" / "copy.txt").write_bytes(b"hello")
    (d / "sub" / "other.md").write_bytes(b"other")
    roots = [fm.Root("r", "Root", d)]
    f = fm.FileManager(lambda: roots)
    h = f.file_hash("r", "a.txt")
    assert h["algo"] == "sha256" and len(h["hash"]) == 64 and h["size"] == 5
    assert f.file_hash("r", "a.txt", "md5")["hash"] == "5d41402abc4b2a76b9719d911017c592"
    dup = f.duplicates("r")
    assert dup["scanned"] == 3 and len(dup["groups"]) == 1 and dup["wasted"] == 5
    assert [x["path"] for x in dup["groups"][0]["files"]] == ["a.txt", "sub/copy.txt"]
    hits = f.search("r", "COPY")
    assert [x["path"] for x in hits["hits"]] == ["sub/copy.txt"]
    assert fm.kind_of("subs.srt") == "document" and fm.kind_of("subs.vtt") == "document"


def test_converter_new_audio_formats_and_ops():
    assert converter.category("aiff") == "audio" and converter.category("alac") == "audio"
    assert "aiff" in converter.AUDIO_OUT and "alac" in converter.AUDIO_OUT
    assert converter.Converter._audio_codec("aiff", {}) == ["-c:a", "pcm_s16be"]
    assert converter.Converter._audio_codec("alac", {}) == ["-c:a", "alac"]
    have = {"ffmpeg": True}
    ops = [t.get("op") for t in converter.targets("mp3", have)]
    assert "normalize" in ops and "trim" in ops


def test_download_sorter_more_hints_and_languages():
    assert download_sorter.looks_like_audiobook([Path("Fantasy Book 2.m4a")]) is True
    assert download_sorter.looks_like_audiobook([Path("Book Club Box Set.m4a")]) is True
    assert download_sorter._sub_lang("film.de.srt") == "de"
    assert download_sorter._sub_lang("film.italian.srt") == "it"
    assert download_sorter._sub_lang("film.nl.srt") == "nl"


def test_tunnel_video_switch_and_summary():
    old = set(tunnel_guard.allowed)
    try:
        tunnel_guard.set_allowed(["books", "documents"])
        assert tunnel_guard.summary()["mode"] == "standard"
        before = set(tunnel_guard.allowed)
        tunnel_guard.toggle_videos()
        assert "videos" in tunnel_guard.allowed
        assert set(tunnel_guard.allowed) - {"videos"} == before  # nothing else changed
        assert tunnel_guard.summary()["mode"] == "custom"
        tunnel_guard.toggle_videos()
        assert tunnel_guard.allowed == before
    finally:
        tunnel_guard.set_allowed(old)


def test_gaming_pc_ai_reason():
    d = Path(tempfile.mkdtemp())
    pc = gaming_pc.GamingPC(d / "pc.json")
    pc.cfg.update({"host": "192.168.1.9", "token": "t", "route_ai": False})
    pc.live = {"online": True, "helper": {"gpu": {"name": "RTX"}, "services": {"ollama": True}}, "checked": 1, "error": ""}
    s = pc.status()
    assert s["active_compute"] == "local-server" and "switched" in s["ai_reason"]
    pc.cfg["route_ai"] = True
    s = pc.status()
    assert s["active_compute"] == "gaming-pc" and "graphics card" in s["ai_reason"]


def test_media_library_recent():
    d = Path(tempfile.mkdtemp())
    (d / "old.pdf").write_bytes(b"a")
    (d / "new.pdf").write_bytes(b"b")
    import os
    os.utime(d / "old.pdf", (1_000_000, 1_000_000))
    os.utime(d / "new.pdf", (2_000_000, 2_000_000))
    lib = media_library.Library({"books": [str(d)]})
    r = lib.recent("books", 1)
    assert r["total"] == 2 and r["count"] == 1 and r["items"][0]["name"] == "new.pdf"


def test_quick_notes_lifecycle():
    n = quick_notes.Notes(Path(tempfile.mkdtemp()) / "notes")
    a = n.add("Shopping", "Milk and bread", "home, Errands")
    assert a["title"] == "Shopping" and a["tags"] == ["home", "errands"]
    b = n.add("Idea", "A new shelf", ["home", "ideas"])
    assert len(n.list()["notes"]) == 2
    assert [x["title"] for x in n.list(query="milk")["notes"]] == ["Shopping"]
    assert {x["title"] for x in n.list(tag="home")["notes"]} == {"Shopping", "Idea"}
    assert n.tags()[0] == {"tag": "home", "count": 2}
    n.edit(a["id"], title="Shopping list", body="Milk, bread, tea")
    assert n.get(a["id"])["title"] == "Shopping list"
    n.delete(b["id"])
    assert len(n.list()["notes"]) == 1 and len(n.trashed()) == 1
    n.restore(b["id"])
    assert len(n.list()["notes"]) == 2
    n.delete(b["id"])
    n.purge(b["id"])
    assert n.trashed() == []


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
