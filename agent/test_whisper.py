"""Tests for whisper_jobs.py, book_align.py and the memo hand-over - run: python test_whisper.py
(Uses a fake transcriber script; set HOMELAB_REAL_WHISPER=1 to also run faster-whisper itself on a short clip.)"""
from __future__ import annotations

import json
import os
import struct
import sys
import tempfile
import time
import wave
from pathlib import Path

import book_align
import memos as memos_mod
import whisper_jobs

FAKE = '''
import json, sys, time, os
audio, out = sys.argv[1], sys.argv[2]
start = 0.0
if os.path.exists(out):
    for line in open(out):
        r = json.loads(line)
        if "end" in r: start = max(start, r["end"])
segs = [(0, 2, "ola isto e um teste"), (2, 4, "segunda frase aqui"), (4, 6, "e a ultima")]
with open(out, "a") as f:
    if start == 0: f.write(json.dumps({"language": "pt", "duration": 6.0}) + "\\n")
    for a, b, t in segs:
        if a < start: continue
        f.write(json.dumps({"start": a, "end": b, "text": t}) + "\\n"); f.flush()
        if os.environ.get("FAKE_SLOW"): time.sleep(1)
    f.write(json.dumps({"done": True}) + "\\n")
'''


def _queue(d: Path, done: list):
    script = d / "fake_run.py"
    script.write_text(FAKE)
    return whisper_jobs.Queue(d / "q.json", lambda j, tr: done.append((j, tr)), runner=[sys.executable, str(script)])


def test_queue_order_and_done():
    d = Path(tempfile.mkdtemp())
    done: list = []
    q = _queue(d, done)
    q.add("book", "book-1", "a.m4b", str(d / "b.jsonl"), "base")
    time.sleep(0.01)
    q.add("memo", "memo-1", "a.wav", str(d / "m.jsonl"), "small", memo="1")
    assert q.status()["queued"] == ["memo-1", "book-1"]  # memos first
    assert q.run_one()["id"] == "memo-1" and done[-1][1]["segments"][1]["text"] == "segunda frase aqui"
    assert q.run_one()["id"] == "book-1" and q.get("book-1")["state"] == "done" and q.get("book-1")["progress"] == 1.0
    assert q.run_one() is None
    assert whisper_jobs.Queue(d / "q.json", lambda j, tr: None).get("memo-1")["state"] == "done"  # kept across restarts


def test_resume_after_stop():
    d = Path(tempfile.mkdtemp())
    out = d / "b.jsonl"
    out.write_text(json.dumps({"language": "pt", "duration": 6.0}) + "\n" + json.dumps({"start": 0, "end": 2, "text": "ola isto e um teste"}) + "\n")
    done: list = []
    q = _queue(d, done)
    q.add("book", "book-1", "a.m4b", str(out), "base")
    q.run_one()
    tr = whisper_jobs.read_transcript(out)
    assert [s["start"] for s in tr["segments"]] == [0, 2, 4] and tr["done"]  # the first segment was not done twice
    # a job running when the server restarted is queued again
    q.jobs[0]["state"] = "running"
    q._save()
    assert whisper_jobs.Queue(d / "q.json", lambda j, tr: None).get("book-1")["state"] == "queued"


def test_stop_running_job():
    d = Path(tempfile.mkdtemp())
    os.environ["FAKE_SLOW"] = "1"
    try:
        import threading
        q = _queue(d, [])
        q.add("book", "book-2", "a.m4b", str(d / "x.jsonl"), "base")
        t = threading.Thread(target=q.run_one)
        t.start()
        time.sleep(1.5)
        assert q.stop("book-2")
        t.join(10)
        assert q.get("book-2")["state"] == "stopped"
    finally:
        os.environ.pop("FAKE_SLOW", None)


def test_a_chatty_transcriber_cannot_block_the_queue():
    d = Path(tempfile.mkdtemp())
    script = d / "fake_run.py"
    script.write_text("import sys\nsys.stderr.write('downloading 1%\\r' * 20000)\nsys.stderr.write('\\nboom at the end\\n')\nsys.exit(3)\n")
    q = whisper_jobs.Queue(d / "q.json", lambda j, tr: None, runner=[sys.executable, str(script)])
    q.add("memo", "memo-1", "a.wav", str(d / "m.jsonl"), "small")
    j = q.run_one()                                   # with a pipe nobody reads this waited for ever
    assert j["state"] == "failed" and j["error"] == "boom at the end"


def test_stopped_before_the_process_exists():
    d = Path(tempfile.mkdtemp())
    done: list = []
    q = _queue(d, done)
    q.pc_whisper = lambda: q.stop("book-3") and ""    # Stop arrives between "picked" and "started"
    (d / "a.m4b").write_bytes(b"x")
    q.add("book", "book-3", str(d / "a.m4b"), str(d / "x.jsonl"), "base")
    assert q.run_one()["state"] == "stopped" and not (d / "x.jsonl").exists() and done == []


def test_progress_reads_only_new_lines():
    f = Path(tempfile.mkdtemp()) / "t.jsonl"
    p = whisper_jobs._Progress(f)
    assert p.share() == 0.0
    f.write_text('{"language": "pt", "duration": 10.0}\n{"start": 0, "end": 2.5, "text": "a"}\n{"start": 2.5, "en')
    assert p.share() == 0.25
    with f.open("a") as h:
        h.write('d": 5.0, "text": "b"}\n')
    assert p.share() == 0.5 and p.pos == f.stat().st_size


def test_align():
    paras = ["Chapter One", "It was a bright cold day in April, and the clocks were striking thirteen.",
             "Winston Smith, his chin nuzzled into his breast in an effort to escape the vile wind, slipped quickly.",
             "The hallway smelt of boiled cabbage and old rag mats.", "Nobody heard this one at all because it was cut.",
             "At one end of it a coloured poster, too large for indoor display, had been tacked to the wall."]
    segs = [{"start": 0, "end": 2, "text": "Chapter one."},
            {"start": 2, "end": 8, "text": "It was a bright cold day in April and the clocks were striking 13."},
            {"start": 8, "end": 15, "text": "Winston Smith his chin nuzzled into his breast in an effort to escape the vial wind slipped quickly"},
            {"start": 15, "end": 19, "text": "The hallway smelled of boiled cabbage and old rag mats."},
            {"start": 19, "end": 26, "text": "At one end of it, a colored poster too large for indoor display had been tacked to the wall."}]
    al = book_align.align(paras, segs, 26.0, "en")
    pts = {p["p"]: p for p in al["points"]}
    assert al["matched"] >= 4 and pts[1]["t"] == 2.0 and pts[2]["t"] == 8.0 and abs(pts[5]["t"] - 19.0) < 0.01
    assert pts[4].get("interp") and 15.0 < pts[4]["t"] < 19.0  # not heard: placed in between
    assert book_align.time_to_paragraph(al, 10.0) == 2 and book_align.time_to_paragraph(al, 25.0) == 5
    assert book_align.norm_words("Ação, já!") == ["acao", "ja"]


def test_memo_completed_by_server_whisper():
    d = Path(tempfile.mkdtemp())
    m = memos_mod.Memos(d / "memos")

    def off(_wav):
        raise PermissionError("speech to text is switched off")
    memo = m.add("owner", b"RIFF" + b"\0" * 2000, "watch", off, d / "notes")
    assert memo["state"] == "pending" and m.waiting() == [memo]
    m.complete(memo["id"], "Comprar pão e leite amanhã", d / "notes", how="whisper small (pt)")
    assert memo["state"] == "done" and (d / "notes" / f"{memo['note']}.md").read_text().startswith("# Comprar pão e leite amanhã")
    assert m.waiting() == [] and m.search("PÃO leite")[0]["id"] == memo["id"] and m.search("bread") == []


def test_real_whisper_on_a_clip():
    if not os.environ.get("HOMELAB_REAL_WHISPER") or not whisper_jobs.available():
        print("      (real faster-whisper run skipped; set HOMELAB_REAL_WHISPER=1)")
        return
    d = Path(tempfile.mkdtemp())
    with wave.open(str(d / "s.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"".join(struct.pack("<h", 0) for _ in range(16000 * 2)))
    import subprocess
    r = subprocess.run([sys.executable, str(Path(whisper_jobs.__file__).parent / "whisper_run.py"), str(d / "s.wav"), str(d / "o.jsonl"), "--model", "tiny"],
                       capture_output=True, text=True, timeout=600)
    tr = whisper_jobs.read_transcript(d / "o.jsonl")
    assert r.returncode == 0 and tr["done"] and tr["language"] in ("pt", "en"), r.stderr[-500:]


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} whisper tests passed")
