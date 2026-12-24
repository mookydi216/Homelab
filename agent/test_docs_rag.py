"""Tests for docs_rag.py with a word-bag stand-in for the embedding model - run: python test_docs_rag.py
(HOMELAB_REAL_OLLAMA=1 also embeds through the local Ollama.)"""
from __future__ import annotations

import os
import tempfile
import time
import zlib
from pathlib import Path

import numpy as np

import docs_rag

CALLS = []


def fake_embed(texts, query=False):
    CALLS.append(len(texts))
    out = np.zeros((len(texts), 256), dtype=np.float32)
    for i, t in enumerate(texts):
        for w in t.lower().split():
            out[i, zlib.crc32(w.strip(".,?!").encode()) % 256] += 1
    return out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-9)


DOCS = [{"ref": "1", "title": "Electricity bill October", "stamp": "a", "text": "EDP electricity invoice total due 84.20 euros by 2026-11-20."},
        {"ref": "2", "title": "Car insurance", "stamp": "a", "text": "Fidelidade car insurance policy number 55-123, renewal in March."}]


def test_chunks():
    text = ("Sentence number one. " * 120).strip()
    parts = docs_rag.chunks(text, 300, 50)
    assert len(parts) > 5 and all(len(p) <= 300 for p in parts) and parts[0].endswith(".")
    assert docs_rag.chunks("") == [] and docs_rag.chunks("short") == ["short"]


def test_incremental_sync_and_answer():
    idx = docs_rag.Index(Path(tempfile.mkdtemp()) / "r.db", fake_embed)
    assert idx.sync("paperless", DOCS) == {"added": 2, "removed": 0}
    n = len(CALLS)
    assert idx.sync("paperless", DOCS) == {"added": 0, "removed": 0} and len(CALLS) == n  # unchanged: nothing embedded again
    changed = [{**DOCS[0], "stamp": "b", "text": DOCS[0]["text"] + " Paid on 2026-11-15."}]
    assert idx.sync("paperless", changed) == {"added": 1, "removed": 1}  # doc 2 is gone from Paperless
    idx.sync("paperless", DOCS)
    hits = idx.search("how much is the electricity invoice")
    assert hits[0]["ref"] == "1" and hits[0]["title"] == "Electricity bill October"
    seen = {}

    def chat(messages):
        seen["m"] = messages
        return {"text": "84.20 euros [1]", "where": "this server", "ms": 5}
    out = docs_rag.answer(idx, "electricity invoice total?", chat, k=2)
    assert out["answer"] == "84.20 euros [1]" and out["sources"][0] == {"n": 1, "title": "Electricity bill October", "kind": "paperless",
                                                                         "snippet": out["sources"][0]["snippet"], "score": out["sources"][0]["score"],
                                                                         "id": 1, "download": "/v1/paperless/doc/1/download"}
    assert "[1] Electricity bill October" in seen["m"][1]["content"] and "ONLY" in seen["m"][0]["content"]
    assert idx.counts() == {"documents": {"paperless": 2}, "pieces": 2}


def test_notes_and_stop():
    d = Path(tempfile.mkdtemp())
    (d / "accounts" / "anna").mkdir(parents=True)
    (d / "wifi.md").write_text("# Wifi\nThe guest wifi password is in the drawer.")
    (d / "accounts" / "anna" / "secret.md").write_text("not the owner's")
    notes = list(docs_rag.note_docs(d))
    assert [n["ref"] for n in notes] == ["wifi.md"]
    idx = docs_rag.Index(d / "r.db", fake_embed)
    import threading
    stop = threading.Event()
    stop.set()
    assert idx.sync("note", notes, stop) == {"added": 0, "removed": 0}  # stopped: nothing dropped either
    idx.sync("note", notes)
    out = docs_rag.answer(idx, "guest wifi password", lambda m: {"text": "in the drawer"})
    assert out["sources"][0]["kind"] == "note" and out["sources"][0]["path"] == "wifi.md" and out["sources"][0]["root"] == "notes"



def test_owner_account_notes_and_paperless_notes():
    d = Path(tempfile.mkdtemp())
    (d / "accounts" / "owner").mkdir(parents=True)
    (d / "accounts" / "anna").mkdir(parents=True)
    (d / "accounts" / "owner" / "note-1.md").write_text("# Car insurance\nRenews in March.")
    (d / "accounts" / "anna" / "note-2.md").write_text("anna's")
    notes = list(docs_rag.note_docs(d, ["owner"]))
    assert [n["ref"] for n in notes] == ["accounts/owner/note-1.md"] and notes[0]["title"] == "Car insurance"

    class H:
        def call(self, path):
            assert "notes" in path
            return {"next": None, "results": [{"id": 3, "title": "Bill", "content": "OCR text", "modified": "m1",
                                               "notes": [{"id": 9, "note": "AI summary (Homelab):\n- What it is: a bill"}]}]}

    class PL:
        http = H()
    docs = list(docs_rag.paperless_docs(PL()))
    assert docs[0]["stamp"] == "m1|9" and docs[0]["text"].startswith("AI summary") and "OCR text" in docs[0]["text"]

def test_jobs_one_at_a_time():
    j = docs_rag.Jobs()
    a = j.start("q1", lambda q: (time.sleep(0.3), {"answer": q})[1])
    b = j.start("q2", lambda q: {"answer": q})
    for _ in range(50):
        if a["state"] == b["state"] == "done":
            break
        time.sleep(0.05)
    assert a["answer"] == "q1" and b["answer"] == "q2"
    f = j.start("q3", lambda q: 1 / 0)
    for _ in range(20):
        if f["state"] == "failed":
            break
        time.sleep(0.05)
    assert f["state"] == "failed" and "division" in f["error"]


def test_real_ollama_embedding():
    if not os.environ.get("HOMELAB_REAL_OLLAMA"):
        print("      (real Ollama embedding skipped; set HOMELAB_REAL_OLLAMA=1)")
        return
    v = docs_rag.Ollama("http://127.0.0.1:11434").embed(["the electricity bill", "a car insurance policy"])
    q = docs_rag.Ollama("http://127.0.0.1:11434").embed(["how much do I pay for power?"], True)[0]
    assert v.shape[0] == 2 and abs(float(np.linalg.norm(v[0])) - 1) < 1e-3 and float(v[0] @ q) > float(v[1] @ q)


def test_index_is_only_read_again_after_a_change():
    ix = docs_rag.Index(Path(tempfile.mkdtemp()) / "i.db", fake_embed)
    ix.sync("paperless", DOCS)
    ix.search("car insurance")
    held = ix._matrix
    ix.sync("paperless", DOCS)
    assert held is not None and ix._matrix is held
    ix.sync("paperless", DOCS[:1])
    assert [h["ref"] for h in ix.search("car insurance")] == ["1"]
    ix._load()
    with ix._con() as c:
        c.execute("DELETE FROM chunks")     # changed while a question is being asked
    assert ix.search("electricity") == []


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} docs RAG tests passed")
