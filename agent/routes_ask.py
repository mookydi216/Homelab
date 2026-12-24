"""Ask your documents (docs_rag.py): Paperless documents and the owner's notes, answered by the local model. Manager devices
only. Off until the owner switches on "Ask your documents" in AI features (feature "docs_chat", runs on this server with
llama3.2:3b by default); nothing is embedded or asked while it is off.

  POST /v1/ask {q, wait?: seconds (default 20, max 60)}
        -> {id, state: queued|running|done|failed, q, answer, sources: [SOURCE], error, t, where?, ms?}
           (state "done" when the answer came within `wait`; otherwise ask again with GET)
  GET  /v1/ask/{id}                 the same job
  GET  /v1/ask/index                {feature: {on, where, model}, documents: {paperless: n, note: n}, pieces, state: {running, last, error, added, removed}}
  POST /v1/ask/reindex              bring the index up to date now -> {started}
SOURCE = {n, title, kind: paperless|note, snippet, score, id + download (paperless) | path + root "notes" (note)}
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
from typing import Any

from fastapi import Depends, HTTPException

import docs_rag
from routes_web_ui import NOTES_DIR, owner_accounts
from server_app import CFG, CONFIG_PATH, app, manager_auth
from smart import ai, integrations

_cfg = CFG.get("ask") or {}
OLLAMA = str((CFG.get("local_ai") or {}).get("url") or "http://127.0.0.1:11434")
index = docs_rag.Index(CONFIG_PATH.parent / "docs-rag.db", docs_rag.Ollama(OLLAMA, str(_cfg.get("embed_model", "nomic-embed-text"))).embed)
jobs = docs_rag.Jobs()
EVERY = float(_cfg.get("reindex_minutes", 30)) * 60
_busy = threading.Lock()


def feature() -> dict[str, Any]:
    f = ai.compute.feature("docs_chat")
    return {k: f[k] for k in ("on", "where", "model")}


def reindex() -> dict[str, Any]:
    if not _busy.acquire(blocking=False):
        return index.state
    index.state.update(running=True, error="")
    try:
        added = removed = 0
        c = integrations.get("paperless")
        if c:
            import paperless
            r = index.sync("paperless", docs_rag.paperless_docs(paperless.Paperless(c["url"], c.get("token", ""))))
            added, removed = added + r["added"], removed + r["removed"]
        owners = sorted(owner_accounts())  # the owner's own account notes (one notes box since the N1 merge)
        r = index.sync("note", docs_rag.note_docs(NOTES_DIR, owners))
        index.state.update(added=added + r["added"], removed=removed + r["removed"], last=int(time.time()))
    except Exception as e:  # noqa: BLE001
        index.state["error"] = str(e)[:200]
    finally:
        index.state["running"] = False
        _busy.release()
    return index.state


def _loop() -> None:
    time.sleep(120)
    while True:
        if feature()["on"]:
            reindex()
        time.sleep(EVERY)


if os.environ.get("HOMELAB_FILES_INDEX", "1") != "0":  # (tests switch background work off)
    threading.Thread(target=_loop, name="docs-rag", daemon=True).start()


def _work(q: str) -> dict[str, Any]:
    if not index.counts()["pieces"]:
        reindex()
    return docs_rag.answer(index, q, lambda messages: ai.chat("docs_chat", messages, 600))


@app.post("/v1/ask", dependencies=[Depends(manager_auth)])
async def ask(body: dict[str, Any]) -> Any:  # noqa: ANN401
    q = str(body.get("q", "")).strip()
    if not q:
        raise HTTPException(400, "ask a question")
    if not feature()["on"]:
        raise HTTPException(403, "Ask your documents is switched off (Settings > AI features)")
    job = jobs.start(q[:1000], _work)
    deadline = time.time() + max(0, min(float(body.get("wait", 20) or 0), 60))
    while job["state"] in ("queued", "running") and time.time() < deadline:
        await asyncio.sleep(0.5)
    return job


@app.get("/v1/ask/index", dependencies=[Depends(manager_auth)])
async def ask_index() -> Any:  # noqa: ANN401
    return {"feature": feature(), **await asyncio.to_thread(index.counts), "state": index.state}


@app.post("/v1/ask/reindex", dependencies=[Depends(manager_auth)])
async def ask_reindex() -> Any:  # noqa: ANN401
    if not feature()["on"]:
        raise HTTPException(403, "Ask your documents is switched off (Settings > AI features)")
    started = not index.state["running"]
    if started:
        threading.Thread(target=reindex, daemon=True).start()
    return {"started": started}


@app.get("/v1/ask/{jid}", dependencies=[Depends(manager_auth)])
async def ask_job(jid: str) -> Any:  # noqa: ANN401
    j = jobs.jobs.get(jid)
    if j is None:
        raise HTTPException(404, "no such question (answers are kept for the last 50)")
    return j
