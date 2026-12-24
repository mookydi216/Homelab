"""Tests for autosubs.py (ffmpeg, the PC's whisper server and Ollama are stood in for) - run: python test_autosubs.py"""
from __future__ import annotations

import tempfile
from pathlib import Path

import autosubs as asub

SEGS = [{"start": 1.0, "end": 2.5, "text": " Hello there. "}, {"start": 3.0, "end": 3.1, "text": "Bye."}, {"start": 4, "end": 5, "text": "  "}]


class PC:
    def __init__(self, on=True):
        self.on, self.used, self.woken = on, 0, 0
        self.cfg = {"mac": "aa:bb:cc:dd:ee:ff"}
        self.live = {"online": on}

    def whisper_url(self):
        return "http://pc:8000" if self.on else ""

    def ollama_url(self):
        return "http://pc:11434" if self.on else ""

    def mark_used(self):
        self.used += 1

    def wake(self):
        self.woken += 1


def _films():
    d = Path(tempfile.mkdtemp())
    a = d / "Up (2009)" / "Up (2009).mkv"
    b = d / "Cars (2006)" / "Cars (2006).mkv"
    for f in (a, b):
        f.parent.mkdir(parents=True)
        f.write_bytes(b"v")
    (b.parent / "Cars (2006).pt.srt").write_text("1")
    (b.parent / "Cars (2006).en.srt").write_text("1")
    return d, a, b


def _fake_chat(url, model, prompt):
    lines = [ln for ln in prompt.splitlines() if "| " in ln and ln[0].isdigit()]
    return "\n".join(ln.split("|")[0] + "| PT " + ln.split("| ", 1)[1] for ln in lines[:-1])  # drops the last line on purpose


def _subs(d, films, pc, **kw):
    calls = {"stt": [], "refresh": 0}

    def stt(url, audio, model):
        calls["stt"].append((url, audio.name, model))
        return {"language": "en", "segments": SEGS}

    def refresh():
        calls["refresh"] += 1
    s = asub.AutoSubs(d / "as.json", lambda: films, pc, {}, None, refresh,
                      extract=lambda v, out: out.write_bytes(b"x" * 2000), stt_pc=stt, chat=_fake_chat, **kw)
    return s, calls


def test_srt_and_lang_code():
    srt = asub.to_srt(SEGS)
    assert srt == "1\n00:00:01,000 --> 00:00:02,500\nHello there.\n\n2\n00:00:03,000 --> 00:00:03,300\nBye.\n"
    assert asub._ts(3725.5) == "01:02:05,500" and asub.lang_code("English") == "en" and asub.lang_code("pt") == "pt"


def test_translate_keeps_lines_the_model_drops():
    out = asub.translate(SEGS[:2], "en", "pt", lambda p: _fake_chat("", "", p))
    assert [s["text"] for s in out] == ["PT Hello there.", "Bye."] and out[0]["start"] == 1.0
    assert asub.translate(SEGS[:2], "en", "pt", lambda p: 1 / 0)[0]["text"] == " Hello there. "  # a failed batch keeps the original


def test_make_one_film_on_the_pc():
    d, a, b = _films()
    pc = PC()
    s, calls = _subs(d, [a, b], pc)
    s.add(a)
    r = s.tick()
    assert r["state"] == "done" and r["made"] == ["en", "pt"] and r["language"] == "en", r
    assert (a.parent / "Up (2009).en.srt").read_text().startswith("1\n00:00:01,000") and "PT Hello there." in (a.parent / "Up (2009).pt.srt").read_text()
    assert calls["stt"] == [("http://pc:8000", "sound.mp3", asub.DEFAULT_WHISPER_MODEL)] and calls["refresh"] == 1 and pc.used >= 2
    assert s.data["queue"] == [] and s.status()["recent"][0]["state"] == "done"
    assert s.tick() is None  # background pass is off: nothing else is taken


def test_waits_when_the_pc_is_off_and_cpu_fallback():
    d, a, _ = _films()
    pc = PC(on=False)
    s, calls = _subs(d, [a], pc, stt_cpu=lambda audio: {"language": "pt", "segments": SEGS})
    s.add(a)
    assert s.tick() is None and s.data["queue"] == [str(a)] and calls["stt"] == []  # waits, stays queued
    s.settings({"wake_pc": True})
    s.tick()
    assert pc.woken == 1
    s.settings({"cpu_fallback": True})
    r = s.tick()
    assert r["where"] == "cpu" and r["made"] == ["pt"] and "no translation to en" in r["error"] and r["state"] == "done"
    assert (a.parent / "Up (2009).pt.srt").exists() and not (a.parent / "Up (2009).en.srt").exists()


def test_background_pass_lets_the_download_try_first():
    d, a, b = _films()

    class Fetcher:
        enabled = True
        data = {"films": {}}
    s, _ = _subs(d, [a, b], PC())
    s.fetcher = Fetcher()
    s.settings({"enabled": True})
    assert s.candidates() == []  # not tried by subtitles.py yet
    Fetcher.data["films"][str(a)] = {"t": 1, "error": "no subtitles found"}
    assert s.candidates() == [a]
    r = s.tick()
    assert r["state"] == "done" and s.candidates() == []


def test_errors_are_recorded():
    d, a, _ = _films()
    s, _ = _subs(d, [a], PC())
    s.stt_pc = lambda url, audio, model: {"language": "en", "segments": []}
    s.add(a)
    r = s.tick()
    assert r["state"] == "failed" and "no speech" in r["error"] and s.running is None and s.data["queue"] == []


def test_no_english_lines_in_the_portuguese_file():
    d, a, _ = _films()
    s, _ = _subs(d, [a], PC())
    s.chat_fn = lambda url, model, prompt: 1 / 0          # the PC went to sleep after listening
    s.add(a)
    r = s.tick()
    assert r["made"] == ["en"] and "no translation to pt" in r["error"] and not (a.parent / "Up (2009).pt.srt").exists()


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
    print(f"ok - {len(fns)} tests")
