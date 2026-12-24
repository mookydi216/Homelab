"""Tests for the eleventh batch of TestMode-only improvements. Run: python test_improvements_batch11.py"""
from __future__ import annotations

import tempfile
from pathlib import Path

import autosubs
import compute


def _compute() -> compute.Compute:
    c = compute.Compute(Path(tempfile.mkdtemp()) / "compute.json")
    c.save({"name": "Big PC", "url": "http://192.168.1.50:11434", "model": "qwen2.5:32b",
            "mac": "aa:bb:cc:dd:ee:ff", "role": "heavy", "enabled": True, "wake": True})
    c.save({"name": "Helper", "url": "http://192.168.1.51:11434", "model": "llama3.2:3b",
            "role": "light", "enabled": True, "wake": False})
    c.save({"name": "Off PC", "url": "http://192.168.1.52:11434", "role": "heavy", "enabled": False})
    c.set_feature("ai_chat", on=True, where="pc", model="mistral:7b")
    return c


# --------------------------------------------------------------------------- compute
def test_compute_labels():
    assert compute.role_label("heavy") == "Big models (GPU PC)"
    assert compute.role_label("light") == "Small helper models"
    assert compute.role_label("") == "unknown"
    assert compute.where_label("auto") == "PC when on, else this server"
    assert compute.where_label("pc") == "the big PC"
    assert compute.where_label("server") == "this server"
    assert compute.where_label("") == "unknown"


def test_compute_node_feature_lines():
    node = {"name": "Big PC", "role": "heavy", "enabled": True, "model": "qwen2.5:32b"}
    line = compute.node_line(node)
    assert line.startswith("Big PC (") and "on" in line and "qwen2.5:32b" in line
    assert "off" in compute.node_line({**node, "enabled": False})
    f = {"on": True, "where": "server"}
    assert compute.feature_line("ai_chat", f).startswith("Ask the local AI (chat): on")
    assert "this server" in compute.feature_line("ai_chat", f)


def test_compute_status_helpers():
    c = _compute()
    assert len(c.enabled_ids()) == 2
    assert c.by_role("heavy") == ["big-pc"]
    assert c.by_role("light") == ["helper"]
    assert c.wakeable_ids() == ["big-pc"]
    lines = c.feature_lines()
    assert len(lines) == len(compute.FEATURES)
    assert any("Ask the local AI" in ln and "on" in ln for ln in lines)
    assert c.model_for("ai_chat") == "mistral:7b"  # feature's own model wins
    sl = c.status_lines()
    assert sl[0] == "Machines: 2 on, 3 total"
    assert any("Wake-on-LAN" in ln for ln in sl)
    assert any("AI features" in ln for ln in sl)


# --------------------------------------------------------------------------- autosubs helpers
def test_autosubs_lang_srt_helpers():
    assert autosubs.lang_name("en") == "English"
    assert autosubs.lang_name("pt").startswith("Portuguese")
    assert autosubs.lang_name("zz") == "zz"
    srt = ("1\n00:00:01,000 --> 00:00:03,500\nHello\n\n"
           "2\n00:00:04,000 --> 00:00:06,000\nWorld\n")
    assert autosubs.srt_line_count(srt) == 2
    assert autosubs.srt_line_count("") == 0
    assert autosubs.srt_last_time(srt) == 6.0
    assert autosubs.srt_last_time("") == 0.0
    assert autosubs.wanted_text(["en", "pt"]) == "English and Portuguese (from Portugal, not Brazil)"
    assert autosubs.wanted_text([]) == "none"
    assert autosubs.wanted_text(["en", "pt", "es"]).count(" and ") == 1


def test_autosubs_film_line():
    assert autosubs.film_line({"state": "done", "made": ["en", "pt"]}) == "done: en, pt"
    assert "boom" in autosubs.film_line({"state": "failed", "error": "boom happened"})


class _FakePC:
    def __init__(self, online: bool) -> None:
        self.live = {"online": online}

    def whisper_url(self) -> str:
        return ""

    def ollama_url(self) -> str:
        return ""

    def cfg(self) -> dict:
        return {}

    def mark_used(self) -> None:
        pass

    def wake(self) -> None:
        pass


def _autosubs() -> autosubs.AutoSubs:
    a = autosubs.AutoSubs(Path(tempfile.mkdtemp()) / "subs.json", lambda: [], _FakePC(True))
    # plain names (no separators) so str(Path(name)) matches the key on every OS
    a.data["queue"] = ["One.mkv", "Two.mkv"]
    a.data["films"] = {
        "A.mkv": {"state": "done", "made": ["en", "pt"], "t": 300, "error": ""},
        "B.mkv": {"state": "failed", "made": [], "t": 200, "error": "no speech"},
        "C.mkv": {"state": "done", "made": ["en"], "t": 100, "error": ""},
    }
    return a


def test_autosubs_status_helpers():
    a = _autosubs()
    s = a.summary()
    assert s["queued"] == 2 and s["done"] == 2 and s["failed"] == 1
    assert s["languages"] == ["en", "pt"] and s["running"] is None and s["pc_on"] is True
    fs = a.film_status(Path("A.mkv"))
    assert fs["state"] == "done" and fs["line"] == "done: en, pt"
    assert a.film_status(Path("New.mkv"))["state"] == "never"
    assert a.queue_titles() == ["One", "Two"]
    fl = a.failed_lines()
    assert len(fl) == 1 and "no speech" in fl[0]
    assert a.status_line() == "Subtitles: 2 waiting, PC on"
    a.running = {"film": "One.mkv", "title": "One", "step": "listening", "t": 1, "where": "pc"}
    assert "listening" in a.status_line() and "One" in a.status_line()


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
