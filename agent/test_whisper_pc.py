"""2026-12-02 (owner X7): speech to text uses the gaming PC's GPU whisper server when it answers, the server's CPU
otherwise; a compute node may carry per-feature service addresses (whisper :8000, Immich ML :3003).

Run: pytest -q test_whisper_pc.py
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import compute as compute_mod
import localai
import whisper_jobs


def test_pc_model_names():
    assert whisper_jobs.pc_model_name("small") == "Systran/faster-whisper-small"
    assert whisper_jobs.pc_model_name("large-v3") == "Systran/faster-whisper-large-v3"
    assert whisper_jobs.pc_model_name("Systran/faster-whisper-base") == "Systran/faster-whisper-base"


def test_transcribe_on_pc_writes_the_local_transcript_format(tmp_path):
    """A fake OpenAI-style whisper server: the job file gets the same JSON lines the local runner writes."""
    got = {}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n)
            got["path"] = self.path
            got["ctype"] = self.headers.get("Content-Type", "")
            got["size"] = n
            got["has_wav"] = b"RIFF" in body
            got["model"] = "Systran/faster-whisper-small" in body.decode("utf-8", "replace")
            out = {"language": "pt", "duration": 3.5, "text": "ola tudo bem",
                   "segments": [{"start": 0.0, "end": 1.5, "text": " ola"},
                                {"start": 1.5, "end": 3.5, "text": " tudo bem"}]}
            data = json.dumps(out).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):  # quiet
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        audio = tmp_path / "memo.wav"
        audio.write_bytes(b"RIFF" + b"\0" * 2000)
        out = tmp_path / "memo.jsonl"
        tr = whisper_jobs.transcribe_on_pc(f"http://127.0.0.1:{srv.server_port}", audio, out, "small")
        rows = [json.loads(line) for line in out.read_text().splitlines()]
        assert got["path"] == "/v1/audio/transcriptions"
        assert got["has_wav"] and got["size"] > 2000
        assert "multipart/form-data" in got["ctype"] and got["model"]
        assert rows[0] == {"language": "pt", "duration": 3.5}
        assert rows[1]["text"] == "ola" and rows[2]["end"] == 3.5
        assert rows[-1] == {"done": True}
        assert tr["language"] == "pt" and len(tr["segments"]) == 2 and tr["done"] is True
    finally:
        srv.shutdown()


def test_a_broken_pc_falls_back_to_this_server(tmp_path, monkeypatch):
    """The PC answers 500: the job is not lost, it runs here (the local runner is still picked)."""
    ran = []
    q = whisper_jobs.Queue(tmp_path / "q.json", lambda j, t: None, pc_whisper=lambda: "http://127.0.0.1:9")
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFF" + b"\0" * 1200)

    class P:  # stands in for the local process
        returncode = 0
        stderr = None

        def poll(self):
            return 0
    monkeypatch.setattr(whisper_jobs.subprocess, "Popen", lambda *a, **k: (ran.append(a), P())[1])
    monkeypatch.setattr(whisper_jobs, "read_transcript",
                        lambda p: {"language": "en", "duration": 1.0, "segments": [{"text": "x"}], "done": True})
    q.add("memo", "memo-1", str(audio), str(tmp_path / "o.jsonl"), "small")
    j = q.run_one()
    assert ran, "the local runner must get the job when the PC does not answer"
    assert j["where"] == "" and "pc_error" in j
    assert j["state"] == "done"


def test_where_now_uses_the_service_address(tmp_path, monkeypatch):
    """A compute node with a whisper service: stt talks to :8000, not to the node's Ollama URL."""
    c = compute_mod.Compute(tmp_path / "compute.json")
    c.save({"id": "gaming-pc", "name": "GAMEBROTHER", "url": "http://192.168.1.159:11434", "role": "heavy",
            "services": {"whisper": "http://192.168.1.159:8000", "immich_ml": "http://192.168.1.159:3003"}})
    assert c.state["nodes"]["gaming-pc"]["services"]["whisper"] == "http://192.168.1.159:8000"
    c.set_feature("stt", on=True, where="auto")
    ai = localai.LocalAI(c, {"url": "http://127.0.0.1:11434"})
    monkeypatch.setattr(c, "pick", lambda role, wait=0: "gaming-pc")
    places = ai.where_now("stt")
    assert places and places[0][1]["url"] == "http://192.168.1.159:8000"
    # a feature without a service entry keeps the node URL (Ollama) even when where=auto
    c.set_feature("docs_chat", on=True, where="auto")
    assert ai.where_now("docs_chat")[0][1]["url"] == "http://192.168.1.159:11434"


def test_services_rejects_junk(tmp_path):
    c = compute_mod.Compute(tmp_path / "compute.json")
    c.save({"id": "n1", "name": "PC", "url": "http://10.0.0.2:11434", "role": "heavy",
            "services": {"whisper": "not a url", "immich_ml": "http://10.0.0.2:3003", "evil": "http://x:1"}})
    svc = c.state["nodes"]["n1"]["services"]
    assert svc == {"immich_ml": "http://10.0.0.2:3003"}
