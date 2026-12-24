"""Documents into Paperless by themselves + an AI summary of each (doc_ai.py). Manager devices only. Loaded by routes_paperless.

  GET  /v1/paperless/ai                 {line: "AI is reading 3 documents", reading, summaries: {state: n}, imports: {state: n},
                                         files_checked, summary_on, import_on, current, import_error, summary_error, last}
  POST /v1/paperless/ai/run             look for new documents / summarise now -> {started}
  GET  /v1/paperless/doc/{id}           {id, title, created, added, file_name, correspondent, document_type, tags: [names], pages?,
                                         summary, summary_state: queued|running|done|failed|skipped|"", summary_where, suggest,
                                         source: {root, path}|null, download}
  POST /v1/paperless/doc/{id}/summarize make the summary again -> {queued: true}
The recent / search lists of routes_paperless carry `summary` and `summary_state` per document (from doc-ai.db, no AI call).

Switches: the summary is the AI feature "doc_summary" (Settings > AI features; "auto" = the gaming PC's GPU when it is on, this
server otherwise). The import is `[docs_ai] import = true` in config.toml (default on); `[docs_ai] roots = ["cloud:owner",
"downloads"]` names the file roots to take documents from (default: the owner accounts' clouds, Downloads and configured folders;
never the Paperless inbox, notes, books, music, films, projects or retro); `language` = the summaries' language (English).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sqlite3
import subprocess
import threading
import time
from typing import Any, Iterator

from fastapi import Depends, HTTPException

import background
import doc_ai
import routes_paperless
from server_app import CFG, CONFIG_PATH, app, manager_auth, profiles
from smart import ai, integrations

_cfg = dict(CFG.get("docs_ai") or {})
EVERY = float(_cfg.get("every_seconds", 60))
ROOT_KINDS = ("cloud", "downloads", "folder")
EXTS = sorted(doc_ai.DOC_EXT | doc_ai.TEXT_EXT | doc_ai.IMAGE_EXT)
_kick = threading.Event()
_rag = {"due": 0.0}


def _paperless() -> Any:  # noqa: ANN401
    c = integrations.get("paperless")
    if not c:
        return None
    import paperless
    return paperless.Paperless(c["url"], c.get("token", ""))


def _owner_accounts() -> set[str]:
    return {p["name"] for p in profiles.list() if "manage" in (p.get("perms") or [])}


def _roots() -> dict[str, str]:
    """root id -> its name, for the roots documents are taken from."""
    import routes_files
    want = _cfg.get("roots")
    owners = _owner_accounts()
    out = {}
    for r in routes_files.files.roots():
        if want:
            if r.id in want:
                out[r.id] = r.name
        elif r.kind in ROOT_KINDS and (r.kind != "cloud" or r.account in owners):
            out[r.id] = r.name
    return out


def _candidates() -> Iterator[dict[str, Any]]:
    """Files in the index that might be documents, newest first (so a new upload goes before the backfill)."""
    import routes_files
    roots = _roots()
    if not roots:
        return
    like = " OR ".join("lname LIKE ?" for _ in EXTS)
    c = sqlite3.connect(routes_files.index.db, timeout=30)
    try:
        rows = c.execute(f"SELECT root, rel, size, mtime FROM files WHERE dir = 0 AND root IN ({','.join('?' * len(roots))}) AND ({like}) "
                         "ORDER BY mtime DESC", [*roots, *("%" + e for e in EXTS)]).fetchall()
    finally:
        c.close()
    for root, rel, size, mtime in rows:
        yield {"root": root, "root_name": roots[root], "path": rel, "size": size, "mtime": mtime}


def _resolve(root: str, rel: str) -> Any:  # noqa: ANN401
    import routes_files
    return routes_files.files.file(root, rel)


def _summary_on() -> bool:
    return bool(ai.compute.feature("doc_summary")["on"])


def _after_change() -> None:
    _rag["due"] = time.time() + 120  # bring "Ask your documents" up to date a little later (after a few summaries, not each)


pipe = doc_ai.DocAI(CONFIG_PATH.parent / "doc-ai.db", paperless=_paperless, candidates=_candidates, resolve=_resolve,
                    chat=lambda m: ai.chat("doc_summary", m, 400), summary_on=_summary_on,
                    import_on=lambda: bool(_cfg.get("import", True)), lang=str(_cfg.get("language", "English")),
                    after_change=_after_change)


def _low_priority() -> None:
    """This thread only: nice 10 and idle I/O (the disk is slow; the owner's own use goes first)."""
    tid = threading.get_native_id()
    try:
        os.setpriority(os.PRIO_PROCESS, tid, 10)
    except (OSError, AttributeError):
        pass
    try:
        subprocess.run(["ionice", "-c", "3", "-p", str(tid)], capture_output=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        pass


def _loop() -> None:
    _low_priority()
    _kick.wait(90)
    while True:
        _kick.clear()
        busy = False
        try:
            r = pipe.round()
            busy = bool(r.get("summarized") or (r.get("import") or {}).get("sent") or (r.get("import") or {}).get("checked"))
        except Exception as e:  # noqa: BLE001 - keep going
            pipe.state["summary_error"] = str(e)[:200]
        if _rag["due"] and time.time() >= _rag["due"]:
            _rag["due"] = 0.0
            try:
                import routes_ask
                if routes_ask.feature()["on"]:
                    routes_ask.reindex()
            except Exception:  # noqa: BLE001
                pass
        _kick.wait(10 if busy else EVERY)


if os.environ.get("HOMELAB_FILES_INDEX", "1") != "0":  # (tests switch background work off)
    background.start(_loop, "doc-ai")  # review START-04: starts after the server listens


def annotate(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`summary` + `summary_state` on each Paperless row (recent / search)."""
    try:
        got = pipe.summaries(r.get("id") for r in rows)
    except Exception:  # noqa: BLE001
        return rows
    for r in rows:
        s = got.get(r.get("id")) or {}
        r["summary"] = s.get("summary", "")
        r["summary_state"] = s.get("state", "")
    return rows


@app.get("/v1/paperless/ai", dependencies=[Depends(manager_auth)])
async def docai_status() -> Any:  # noqa: ANN401
    return await asyncio.to_thread(pipe.status)


@app.post("/v1/paperless/ai/run", dependencies=[Depends(manager_auth)])
async def docai_run() -> Any:  # noqa: ANN401
    _kick.set()
    return {"started": True}


def _detail(did: int) -> dict[str, Any]:
    pl = routes_paperless.client()
    ops = doc_ai.PaperlessOps(pl)
    d = ops.doc(did)

    def name(kind: str, i: Any) -> str:  # noqa: ANN401
        if not i:
            return ""
        try:
            return str(pl.http.call(f"/api/{kind}/{int(i)}/").get("name", ""))
        except Exception:  # noqa: BLE001
            return ""
    s = pipe.summaries([did]).get(did) or {}
    summary = s.get("summary", "")
    if not summary:  # made before this server kept them, or written by hand: the custom field / our note
        for n in d.get("notes") or []:
            if str(n.get("note", "")).startswith(doc_ai.NOTE_HEAD):
                summary = str(n["note"])[len(doc_ai.NOTE_HEAD):].strip()
    with contextlib.closing(sqlite3.connect(pipe.db, timeout=30)) as c:
        src = c.execute("SELECT root, rel FROM imports WHERE doc_id = ? AND status = 'done'", (did,)).fetchone()
    return {"id": d.get("id"), "title": d.get("title", ""), "created": d.get("created_date") or d.get("created", ""),
            "added": d.get("added", ""), "file_name": d.get("original_file_name") or "", "pages": d.get("page_count"),
            "correspondent": name("correspondents", d.get("correspondent")), "document_type": name("document_types", d.get("document_type")),
            "tags": [x for x in (name("tags", t) for t in d.get("tags") or []) if x], "summary": summary,
            "summary_state": s.get("state", ""), "summary_where": s.get("where", ""), "summary_error": s.get("error", ""),
            "suggest": s.get("suggest"), "notes": len(d.get("notes") or []),
            "source": {"root": src[0], "path": src[1]} if src else None, "download": f"/v1/paperless/doc/{did}/download"}


@app.get("/v1/paperless/doc/{doc_id}", dependencies=[Depends(manager_auth)])
async def docai_detail(doc_id: int) -> Any:  # noqa: ANN401
    return await routes_paperless._call(_detail, doc_id)


@app.post("/v1/paperless/doc/{doc_id}/summarize", dependencies=[Depends(manager_auth)])
async def docai_again(doc_id: int) -> Any:  # noqa: ANN401
    if not _summary_on():
        raise HTTPException(403, "Document summaries are switched off (Settings > AI features)")
    await asyncio.to_thread(pipe.again, doc_id)
    _kick.set()
    return {"queued": True}
