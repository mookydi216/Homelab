"""Ask your documents: answers from the owner's own papers (Paperless-ngx's OCR text) and notes, by a local model.

Every document is cut into overlapping pieces of about 900 characters; each piece is turned into a vector by Ollama's
embedding model (nomic-embed-text) and kept in docs-rag.db. A question is embedded the same way, the closest pieces
(cosine similarity, numpy) go to the chat model with the question, and the answer comes back with the pieces it was given
as its sources. The index is brought up to date in the background: only documents that are new or changed are embedded
again, and pieces of documents that are gone are dropped. Nothing leaves this server.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

import numpy as np

CHUNK = 900
OVERLAP = 150
TOP_K = 6
SCHEMA = """
CREATE TABLE IF NOT EXISTS docs (kind TEXT, ref TEXT, title TEXT, stamp TEXT, PRIMARY KEY (kind, ref));
CREATE TABLE IF NOT EXISTS chunks (kind TEXT, ref TEXT, n INTEGER, text TEXT, vec BLOB, PRIMARY KEY (kind, ref, n));
"""
PROMPT = ("You answer questions using ONLY the owner's own documents below. Quote numbers, dates and names exactly as they appear. "
          "If the documents do not contain the answer, say you could not find it in the documents. Answer in the language of the question, "
          "briefly. Mention which document (by its number in brackets, e.g. [2]) each fact came from.")


def chunks(text: str, size: int = CHUNK, overlap: int = OVERLAP) -> list[str]:
    """Pieces of about `size` characters, cut at paragraph or sentence ends where possible, overlapping a little."""
    text = re.sub(r"[ \t]+", " ", text or "").strip()
    if not text:
        return []
    out, start = [], 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):
            cut = max(text.rfind("\n\n", start + size // 2, end), text.rfind(". ", start + size // 2, end))
            if cut > start:
                end = cut + 1
        piece = text[start:end].strip()
        if piece:
            out.append(piece)
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return out


class Ollama:
    def __init__(self, base: str, embed_model: str = "nomic-embed-text") -> None:
        self.base, self.model = base.rstrip("/"), embed_model

    def embed(self, texts: list[str], query: bool = False) -> np.ndarray:
        prefix = "search_query: " if query else "search_document: "
        body = json.dumps({"model": self.model, "input": [prefix + t for t in texts]}).encode()
        req = urllib.request.Request(self.base + "/api/embed", data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=300) as r:  # noqa: S310 - the configured local model server
            vecs = np.asarray(json.loads(r.read())["embeddings"], dtype=np.float32)
        return vecs / np.maximum(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-9)


class Index:
    def __init__(self, db: str | os.PathLike[str], embed: Callable[[list[str], bool], np.ndarray]) -> None:
        self.db, self.embed = str(db), embed
        self._lock = threading.Lock()
        self._matrix: tuple[np.ndarray, list[tuple[str, str, int]]] | None = None
        self.state: dict[str, Any] = {"running": False, "last": 0, "error": "", "added": 0, "removed": 0}
        with self._con() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def _con(self) -> Iterator[sqlite3.Connection]:
        c = sqlite3.connect(self.db, timeout=30)
        try:
            yield c
            c.commit()
        finally:
            c.close()

    def sync(self, kind: str, docs: Iterable[dict[str, Any]], stop: threading.Event | None = None) -> dict[str, int]:
        """docs = [{ref, title, stamp, text}] - every current document of this kind (others of the kind are dropped)."""
        added = removed = 0
        seen: set[str] = set()
        with self._lock, self._con() as c:
            have = {ref: stamp for ref, stamp in c.execute("SELECT ref, stamp FROM docs WHERE kind = ?", (kind,))}
            for d in docs:
                if stop is not None and stop.is_set():
                    break
                ref, stamp = str(d["ref"]), str(d.get("stamp", ""))
                seen.add(ref)
                if have.get(ref) == stamp:
                    continue
                pieces = chunks(f"{d.get('title', '')}\n\n{d.get('text', '')}")
                vecs = self.embed(pieces, False) if pieces else []   # slow: before the first write, which locks the database
                self._matrix = None
                c.execute("DELETE FROM chunks WHERE kind = ? AND ref = ?", (kind, ref))
                if pieces:
                    c.executemany("INSERT INTO chunks VALUES (?,?,?,?,?)", [(kind, ref, n, t, v.tobytes()) for n, (t, v) in enumerate(zip(pieces, vecs))])
                c.execute("INSERT OR REPLACE INTO docs VALUES (?,?,?,?)", (kind, ref, str(d.get("title", ""))[:200], stamp))
                c.commit()
                added += 1
            else:
                for ref in set(have) - seen:  # gone from the source (only after a complete pass)
                    c.execute("DELETE FROM chunks WHERE kind = ? AND ref = ?", (kind, ref))
                    c.execute("DELETE FROM docs WHERE kind = ? AND ref = ?", (kind, ref))
                    removed += 1
            if added or removed:
                c.commit()
                self._matrix = None
        return {"added": added, "removed": removed}

    def _load(self) -> tuple[np.ndarray, list[tuple[str, str, int]]]:
        if self._matrix is None:
            with self._con() as c:
                rows = c.execute("SELECT kind, ref, n, vec FROM chunks").fetchall()
            keys = [(k, r, n) for k, r, n, _ in rows]
            mat = np.vstack([np.frombuffer(v, dtype=np.float32) for *_, v in rows]) if rows else np.zeros((0, 1), dtype=np.float32)
            self._matrix = (mat, keys)
        return self._matrix

    def search(self, q: str, k: int = TOP_K) -> list[dict[str, Any]]:
        mat, keys = self._load()
        if not keys:
            return []
        qv = self.embed([q], True)[0]
        scores = mat @ qv
        best = np.argsort(-scores)[:k]
        out = []
        with self._con() as c:
            for i in best:
                kind, ref, n = keys[int(i)]
                piece = c.execute("SELECT text FROM chunks WHERE kind = ? AND ref = ? AND n = ?", (kind, ref, n)).fetchone()
                if piece is None:   # the document changed while this question was being asked
                    continue
                title = (c.execute("SELECT title FROM docs WHERE kind = ? AND ref = ?", (kind, ref)).fetchone() or [""])[0]
                out.append({"kind": kind, "ref": ref, "title": title, "text": piece[0], "score": round(float(scores[int(i)]), 3)})
        return out

    def counts(self) -> dict[str, Any]:
        with self._con() as c:
            docs = dict(c.execute("SELECT kind, count(*) FROM docs GROUP BY kind").fetchall())
            n = c.execute("SELECT count(*) FROM chunks").fetchone()[0]
        return {"documents": docs, "pieces": n}


def answer(index: Index, q: str, chat: Callable[[list[dict[str, Any]]], dict[str, Any]], k: int = TOP_K) -> dict[str, Any]:
    hits = index.search(q, k)
    if not hits:
        return {"answer": "There is nothing indexed to search yet.", "sources": []}
    ctx = "\n\n".join(f"[{i + 1}] {h['title']}\n{h['text']}" for i, h in enumerate(hits))
    out = chat([{"role": "system", "content": PROMPT}, {"role": "user", "content": f"Documents:\n{ctx}\n\nQuestion: {q}"}])
    sources = []
    for i, h in enumerate(hits):
        src = {"n": i + 1, "title": h["title"], "kind": h["kind"], "snippet": h["text"][:300], "score": h["score"]}
        if h["kind"] == "paperless":
            src.update(id=int(h["ref"]), download=f"/v1/paperless/doc/{h['ref']}/download")
        else:
            src.update(path=h["ref"], root="notes")
        sources.append(src)
    return {"answer": out.get("text", ""), "sources": sources, "where": out.get("where"), "ms": out.get("ms")}


def paperless_docs(pl: Any) -> Iterator[dict[str, Any]]:  # noqa: ANN401
    """Every Paperless document with its OCR text and its notes (the AI summary is one), page by page through the API.
    The stamp changes when the document or any of its notes does, so a new summary is embedded again."""
    page = 1
    while True:
        r = pl.http.call(f"/api/documents/?page={page}&page_size=50&ordering=id&fields=id,title,content,modified,notes")
        for d in r.get("results") or []:
            notes = [n for n in (d.get("notes") or []) if isinstance(n, dict) and str(n.get("note", "")).strip()]
            extra = "\n\n".join(str(n["note"]).strip() for n in notes)
            text = (extra + "\n\n" if extra else "") + (d.get("content") or "")
            stamp = str(d.get("modified", "")) + ("|" + ",".join(str(n.get("id", "")) for n in notes) if notes else "")
            yield {"ref": str(d["id"]), "title": d.get("title", ""), "stamp": stamp, "text": text}
        if not r.get("next"):
            return
        page += 1


def note_docs(folder: Path, accounts: Iterable[str] = ()) -> Iterator[dict[str, Any]]:
    """The owner's markdown notes. Notes of other accounts (notes/accounts/<name>/) are left out, except the `accounts`
    given (the owner's own sign-in account keeps its notes there)."""
    if not folder.is_dir():
        return
    mine = {f"accounts/{a}/" for a in accounts}
    for p in sorted(folder.rglob("*.md")):
        rel = p.relative_to(folder).as_posix()
        if (rel.startswith("accounts/") and not any(rel.startswith(m) for m in mine)) or "/." in "/" + rel:
            continue
        try:
            st = p.stat()
            text = p.read_text(encoding="utf-8", errors="replace")[:200_000]
            yield {"ref": rel, "title": _first_line(text) or p.stem, "stamp": f"{st.st_mtime_ns}:{st.st_size}", "text": text}
        except OSError:
            continue


def _first_line(text: str) -> str:
    """A note's title (notes are saved as note-<time>.md, so the file name says nothing)."""
    for line in text.splitlines():
        line = line.strip().lstrip("#").strip()
        if line and line != "---":
            return line[:120]
    return ""


class Jobs:
    """Questions answered in the background (a CPU-only model takes a while): {id, state, q, answer, sources, error, t}."""

    def __init__(self) -> None:
        self.jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._one = threading.Semaphore(1)  # one answer at a time on this CPU

    def start(self, q: str, work: Callable[[str], dict[str, Any]]) -> dict[str, Any]:
        jid = secrets.token_hex(6)
        job = {"id": jid, "state": "queued", "q": q, "answer": "", "sources": [], "error": "", "t": int(time.time())}
        with self._lock:
            self.jobs[jid] = job
            for old in sorted(self.jobs, key=lambda x: self.jobs[x]["t"])[:-50]:
                del self.jobs[old]

        def run() -> None:
            with self._one:
                job["state"] = "running"
                try:
                    job.update(work(q), state="done")
                except Exception as e:  # noqa: BLE001
                    job.update(state="failed", error=str(e)[:300])
        threading.Thread(target=run, daemon=True).start()
        return job
