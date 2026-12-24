"""Documents into Paperless by themselves, and a short AI summary of each one (owner request 2026-11-13).

Two jobs, both slow and gentle (one thing at a time, from a low-priority thread):

1. Import. Every document the owner adds to the Homelab storage (the owner's cloud folders incl. the phone sync, the
   Downloads root, other configured folders) is SENT to Paperless through its API (`post_document`), never moved and
   never copied onto the disk again, so the original stays where it is. The file index (files-index.db) is the watcher:
   it already notices new files (a rescan every 10 min, at once for uploads through the file manager), so finding new
   documents costs one SQL query, not a walk over the disk. What counts as a document is decided conservatively by
   `judge`: PDF / Word / ODT / RTF anywhere; plain text, and photos only when the folder or the name says "scan",
   "documents", "receipt", "CamScanner" etc.; never books (book folders, "Anna's Archive", PDFs over 60 pages). Every file
   is hashed (SHA-256) and each content goes to Paperless once (Paperless also refuses an MD5 duplicate). A document that
   made it in is tagged "Homelab import" plus its source folder.

2. Summary. Each Paperless document (also the ones added in Paperless itself or from the phone's share menu) gets a 3-5
   line plain-language summary from the local model (feature "doc_summary"; the big PC's GPU first when it is on, the
   server's llama3.2:3b otherwise - the compute/localai routing decides). The summary is stored in Paperless as a note
   and in the custom field "Summary", and kept here for the app. When Paperless left the title as the file name, or no
   correspondent / document type is set, the model's suggestion fills that in; tags are only ever existing tags.

State: doc-ai.db (imports by SHA-256, files already looked at, summaries).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

IMPORT_TAG = "Homelab import"
SUMMARY_FIELD = "Summary"
NOTE_HEAD = "AI summary (Homelab):"
MIN_SIZE, MAX_SIZE = 1024, 60 * 1024 * 1024
MAX_PAGES = 60  # longer PDFs are almost always books or manuals, not paperwork
TEXT_CHARS = 5000  # how much of the OCR text the model reads (a small CPU model: keep the prompt short)

DOC_EXT = {".pdf", ".doc", ".docx", ".odt", ".rtf"}
TEXT_EXT = {".txt"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"}
DOC_DIRS = {"scan", "scans", "scanned", "scanner", "camscanner", "adobe scan", "genius scan", "documents", "documentos", "document",
            "documento", "docs", "papers", "papeis", "papéis", "paperwork", "receipts", "recibos", "invoices", "faturas", "facturas",
            "bills", "contas", "contracts", "contratos", "certificados", "certificates", "letters", "cartas", "impostos", "taxes",
            "financas", "finanças", "seguros", "insurance", "saude", "saúde", "medical"}
DOC_NAME = re.compile(r"^(scan|scanned|camscanner|cam ?scanner|doc|documento|document|fatura|factura|recibo|receipt|invoice|contrato|"
                      r"contract|declara[cç][aã]o|certificado|adobe scan)([\s_\-.0-9(]|$)|camscanner|adobe scan", re.I)
BOOK_DIRS = {"books", "livros", "ebooks", "e-books", "comics", "audiobooks", "library", "calibre"}
BOOK_NAME = re.compile(r"anna[’'`]?s archive|libgen|z-library|zlibrary|\bisbn\b", re.I)
SKIP_TOP = {"paperless"}  # the Paperless inbox itself (Paperless reads that folder on its own)
TYPES = ("invoice", "receipt", "letter", "contract", "bank statement", "payslip", "tax", "insurance", "medical", "bill",
         "certificate", "form", "manual", "report", "other")
AUTO_TITLE = re.compile(r"^(img|image|scan|scanned|doc|document|camscanner|photo|pxl|dsc|screenshot|file|untitled)?[\s_\-]*[\d\s_\-.:()]{4,}$", re.I)

SCHEMA = """
CREATE TABLE IF NOT EXISTS seen (root TEXT, rel TEXT, size INTEGER, mtime INTEGER, sha TEXT, verdict TEXT, PRIMARY KEY (root, rel));
CREATE TABLE IF NOT EXISTS imports (sha TEXT PRIMARY KEY, root TEXT, rel TEXT, status TEXT, task TEXT, doc_id INTEGER, reason TEXT,
  tags TEXT, t INTEGER);
CREATE TABLE IF NOT EXISTS summaries (doc_id INTEGER PRIMARY KEY, status TEXT, summary TEXT, suggest TEXT, src TEXT, ms INTEGER,
  note_id INTEGER, error TEXT, tries INTEGER DEFAULT 0, t INTEGER);
"""

PROMPT = """You summarise one document for its owner, in plain simple {lang}. Reply in exactly this format and nothing else:
SUMMARY:
- What it is: <one line>
- From: <who sent or issued it>
- Key dates and amounts: <dates, totals, reference numbers; "none" if there are none>
- Deadline: <what must be done by when, or "none">
TITLE: <a short title, at most 8 words>
CORRESPONDENT: <the sender organisation or person, or none>
TYPE: <one of: {types}>
TAGS: <up to 3 short keywords, comma separated>
Use only facts written in the document. Copy numbers, dates and names exactly."""


# ---------------------------------------------------------------------------------------------------- what to import
def judge(rel: str, size: int, pages: int | None = None) -> tuple[bool, str]:
    """(import it?, why) for a file at `rel` (path inside its root, '/' separated) of `size` bytes."""
    parts = [p.lower() for p in rel.split("/") if p]
    if not parts:
        return False, "no name"
    name, folders = parts[-1], parts[:-1]
    ext = os.path.splitext(name)[1]
    if folders and folders[0] in SKIP_TOP:
        return False, "Paperless inbox"
    if any(p.startswith(".") for p in parts) or ".trash" in parts:
        return False, "hidden"
    if ext not in DOC_EXT | TEXT_EXT | IMAGE_EXT:
        return False, "not a document type"
    if any(f in BOOK_DIRS for f in folders) or BOOK_NAME.search(name):
        return False, "looks like a book"
    if size < MIN_SIZE:
        return False, "too small"
    if size > MAX_SIZE:
        return False, "too big"
    doc_like = any(f in DOC_DIRS for f in folders) or bool(DOC_NAME.search(name))
    if ext in IMAGE_EXT and not doc_like:
        return False, "a photo, not a scan"
    if ext in TEXT_EXT and not doc_like:
        return False, "a text file outside a documents folder"
    if pages is not None and pages > MAX_PAGES:
        return False, f"{pages} pages (a book?)"
    return True, "document"


_COUNT = re.compile(rb"/Count\s+(\d{1,6})")
_PAGE = re.compile(rb"/Type\s*/Page(?![s\w])")


def hash_and_pages(path: Path) -> tuple[str, int | None]:
    """SHA-256 of the file and, for a PDF, its page count (the page tree's /Count, else the page objects; None = unknown)."""
    h = hashlib.sha256()
    is_pdf = path.suffix.lower() == ".pdf"
    count, objs, tail = 0, 0, b""
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
            if is_pdf:
                buf = tail + chunk
                count = max([count] + [int(m) for m in _COUNT.findall(buf)])
                objs += len(_PAGE.findall(chunk))
                tail = chunk[-64:]
    pages = (count or objs or None) if is_pdf else None
    return h.hexdigest(), pages


def source_tag(root_name: str, rel: str) -> str:
    """The tag for where a document came from: its folder's name, or the root's name for a file at the top."""
    parts = [p for p in rel.split("/") if p]
    return (parts[-2] if len(parts) > 1 else root_name)[:60]


# ---------------------------------------------------------------------------------------------------- the model's answer
def prompt(doc: dict[str, Any], lang: str = "English") -> list[dict[str, str]]:
    text = re.sub(r"[ \t]+", " ", str(doc.get("content") or "")).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)[:TEXT_CHARS]
    head = f"File name: {doc.get('original_file_name') or ''}\nTitle in Paperless: {doc.get('title') or ''}\n"
    return [{"role": "system", "content": PROMPT.format(lang=lang, types=", ".join(TYPES))},
            {"role": "user", "content": f"{head}\nDocument text:\n{text}"}]


def _none(v: str) -> str:
    v = v.strip().strip("*\"' ").strip()
    return "" if v.lower() in ("", "none", "n/a", "na", "unknown", "-", "not mentioned", "not specified", "nenhum", "desconhecido") else v


def parse(text: str) -> dict[str, Any]:
    """{summary, title, correspondent, type, tags} from the model's reply (lenient: small models wander)."""
    out: dict[str, Any] = {"summary": "", "title": "", "correspondent": "", "type": "", "tags": []}
    lines, cur = [], None
    for raw in str(text or "").replace("\r", "").split("\n"):
        line = raw.strip().strip("*").strip()
        m = re.match(r"^(SUMMARY|TITLE|CORRESPONDENT|TYPE|TAGS)\s*:\s*(.*)$", line, re.I)
        if m:
            cur = m.group(1).lower()
            val = m.group(2).strip()
            if cur == "summary":
                if val:
                    lines.append(val)
            elif cur == "title":
                out["title"] = _none(val)[:120]
            elif cur == "correspondent":
                out["correspondent"] = _none(val)[:80]
            elif cur == "type":
                t = _none(val).lower().rstrip(".")
                out["type"] = t if t in TYPES else ""
            elif cur == "tags":
                out["tags"] = [x for x in (_none(t)[:40] for t in re.split(r"[,;]", val)) if x][:3]
            continue
        if cur == "summary" and line:
            lines.append(line)
    if not lines and not any(out[k] for k in ("title", "correspondent", "type")):
        lines = [x.strip() for x in str(text or "").strip().split("\n") if x.strip()]
    clean = []
    for x in lines[:6]:
        x = re.sub(r"^[-•*]\s*", "", x).strip()
        if x:
            clean.append("- " + x[:300])
    out["summary"] = "\n".join(clean[:5])
    return out


def auto_title(title: str, file_name: str) -> bool:
    """True when the title is just the file name (or a camera/scanner name like IMG_2024...), so a better one may replace it."""
    t = (title or "").strip()
    stem = os.path.splitext(file_name or "")[0].strip()
    return not t or t == stem or bool(AUTO_TITLE.match(t))


# ---------------------------------------------------------------------------------------------------- Paperless helpers
class PaperlessOps:
    """The few Paperless calls the pipeline needs, on top of paperless.Paperless (its `http`)."""

    def __init__(self, pl: Any) -> None:  # noqa: ANN401 - paperless.Paperless
        self.pl, self.http = pl, pl.http
        self._names: dict[str, dict[str, int]] = {}

    def _all(self, kind: str) -> dict[str, int]:
        if kind not in self._names:
            got, page = {}, 1
            while True:
                r = self.http.call(f"/api/{kind}/?page={page}&page_size=100")
                for x in r.get("results") or []:
                    got[str(x.get("name", "")).lower()] = int(x["id"])
                if not r.get("next"):
                    break
                page += 1
            self._names[kind] = got
        return self._names[kind]

    def find(self, kind: str, name: str) -> int | None:
        return self._all(kind).get(name.strip().lower())

    def ensure(self, kind: str, name: str) -> int:
        """The id of the tag / correspondent / document type with this name, made (no auto-matching) when missing."""
        got = self.find(kind, name)
        if got is not None:
            return got
        r = self.http.call(f"/api/{kind}/", {"name": name.strip()[:120], "matching_algorithm": 0})
        self._all(kind)[name.strip().lower()] = int(r["id"])
        return int(r["id"])

    def summary_field(self) -> int:
        got = self.find("custom_fields", SUMMARY_FIELD)
        if got is not None:
            return got
        r = self.http.call("/api/custom_fields/", {"name": SUMMARY_FIELD, "data_type": "longtext"})
        self._all("custom_fields")[SUMMARY_FIELD.lower()] = int(r["id"])
        return int(r["id"])

    def task(self, uuid: str) -> dict[str, Any] | None:
        r = self.http.call(f"/api/tasks/?task_id={uuid}")
        rows = r if isinstance(r, list) else (r.get("results") or [])
        return rows[0] if rows else None

    def doc(self, did: int) -> dict[str, Any]:
        return self.http.call(f"/api/documents/{int(did)}/")

    def patch(self, did: int, body: dict[str, Any]) -> Any:  # noqa: ANN401
        return self.http.call(f"/api/documents/{int(did)}/", body, "PATCH")

    def add_note(self, did: int, text: str) -> int | None:
        r = self.http.call(f"/api/documents/{int(did)}/notes/", {"note": text})
        notes = r if isinstance(r, list) else []
        mine = [n for n in notes if str(n.get("note", "")) == text]
        return int(mine[-1]["id"]) if mine else None

    def delete_note(self, did: int, nid: int) -> None:
        self.http.call(f"/api/documents/{int(did)}/notes/?id={int(nid)}", method="DELETE")

    def ids(self) -> list[int]:
        out, page = [], 1
        while True:
            r = self.http.call(f"/api/documents/?page={page}&page_size=100&ordering=-id&fields=id")
            out += [int(d["id"]) for d in r.get("results") or []]
            if not r.get("next"):
                return out
            page += 1


def dup_of(result: str) -> int | None:
    """The document id in Paperless's "... duplicate of <title> (#12)" message."""
    m = re.search(r"duplicate.*?#(\d+)", result or "", re.I | re.S)
    return int(m.group(1)) if m else None


# ---------------------------------------------------------------------------------------------------- the pipeline
class DocAI:
    def __init__(self, db: str | os.PathLike[str], *, paperless: Callable[[], Any], candidates: Callable[[], Iterable[dict[str, Any]]],
                 resolve: Callable[[str, str], Path], chat: Callable[[list[dict[str, str]]], dict[str, Any]],
                 summary_on: Callable[[], bool], import_on: Callable[[], bool] = lambda: True, lang: str = "English",
                 after_change: Callable[[], None] = lambda: None) -> None:
        """paperless() -> paperless.Paperless or None (not connected); candidates() -> index rows {root, root_name, path, size, mtime};
        resolve(root, rel) -> the file on disk; chat(messages) -> {text, where, ms} (raises localai.Disabled / Unavailable)."""
        self.db = str(db)
        self.paperless, self.candidates, self.resolve, self.chat = paperless, candidates, resolve, chat
        self.summary_on, self.import_on, self.lang, self.after_change = summary_on, import_on, lang, after_change
        self._lock = threading.Lock()
        self.state: dict[str, Any] = {"import_error": "", "summary_error": "", "current": "", "last": 0, "ai_wait_until": 0}
        with self._con() as c:
            c.executescript(SCHEMA)
            c.execute("UPDATE summaries SET status = 'queued' WHERE status = 'running'")   # the agent stopped in the middle of one

    @contextmanager
    def _con(self) -> Iterator[sqlite3.Connection]:
        c = sqlite3.connect(self.db, timeout=30)
        try:
            c.execute("PRAGMA journal_mode=WAL")
            yield c
            c.commit()
        finally:
            c.close()

    def _ops(self) -> PaperlessOps | None:
        pl = self.paperless()
        return PaperlessOps(pl) if pl is not None else None

    # ------------------------------------------------------------------ import
    def import_step(self, ops: PaperlessOps, max_hash: int = 20) -> dict[str, int]:
        """Check the one document on its way in; when none is, send the next new one. Looks at up to `max_hash` new files."""
        out = {"checked": 0, "sent": 0, "done": 0}
        with self._con() as c:
            sent = c.execute("SELECT sha, task, root, rel, tags, t FROM imports WHERE status = 'sent'").fetchall()
        for sha, task, root, rel, tags, t in sent:
            info = ops.task(task)
            st = str((info or {}).get("status", "")).upper()
            if st == "SUCCESS":
                did = int(str(info.get("related_document") or 0) or 0) or None
                if did:
                    self._tag(ops, did, json.loads(tags or "[]"))
                self._set_import(sha, "done", doc_id=did)
                out["done"] += 1
            elif st in ("FAILURE", "REVOKED"):
                res = str(info.get("result") or "")
                d = dup_of(res)
                self._set_import(sha, "dup" if d or "duplicate" in res.lower() else "failed", doc_id=d, reason=res[:300])
            elif info is None and time.time() - t > 3600:
                self._set_import(sha, "failed", reason="Paperless lost the task")
            else:
                return out  # still being read: one at a time
        with self._con() as c:
            seen = {(root, rel): (size, mtime) for root, rel, size, mtime in c.execute("SELECT root, rel, size, mtime FROM seen")}
        for row in self.candidates():
            if out["checked"] >= max_hash:
                break
            root, rel, size, mtime = row["root"], row["path"], int(row["size"]), int(row["mtime"])
            if not judge(rel, size)[0]:
                continue  # (cheap: by name and size only; nothing is read)
            if seen.get((root, rel)) == (size, mtime):
                continue
            out["checked"] += 1
            try:
                path = self.resolve(root, rel)
                sha, pages = hash_and_pages(path)
            except OSError as e:
                self._seen(root, rel, size, mtime, "", f"unreadable: {e}"[:200])
                continue
            ok, why = judge(rel, size, pages)
            self._seen(root, rel, size, mtime, sha, why)
            if not ok:
                continue
            with self._con() as c:
                if c.execute("SELECT 1 FROM imports WHERE sha = ?", (sha,)).fetchone():
                    continue  # this content is already in (or on its way), from another folder or an earlier copy
            tags = [IMPORT_TAG, source_tag(row.get("root_name") or root, rel)]
            try:
                r = ops.pl.upload(Path(rel).name, path.read_bytes())
            except Exception as e:  # noqa: BLE001
                self.state["import_error"] = str(e)[:200]
                if isinstance(e, urllib.error.HTTPError) and e.code in (400, 413, 415):
                    # Paperless is up and does not want this very file: asking again would keep every other document waiting
                    self._add_import(sha, root, rel, "failed", tags, reason=f"Paperless refused it ({e.code})")
                    continue
                # Paperless is down: try again next round
                with self._con() as c:
                    c.execute("DELETE FROM seen WHERE root = ? AND rel = ?", (root, rel))
                return out
            self._add_import(sha, root, rel, "sent", tags, task=r["task"])
            self.state["import_error"] = ""
            out["sent"] += 1
            return out
        return out

    def _tag(self, ops: PaperlessOps, did: int, names: list[str]) -> None:
        try:
            doc = ops.doc(did)
            have = set(doc.get("tags") or [])
            want = have | {ops.ensure("tags", n) for n in names if n}
            if want != have:
                ops.patch(did, {"tags": sorted(want)})
        except Exception as e:  # noqa: BLE001 - the document is in; a missing tag is not worth failing over
            self.state["import_error"] = f"tagging #{did}: {e}"[:200]

    def _seen(self, root: str, rel: str, size: int, mtime: int, sha: str, verdict: str) -> None:
        with self._con() as c:
            c.execute("INSERT OR REPLACE INTO seen VALUES (?,?,?,?,?,?)", (root, rel, size, mtime, sha, verdict))

    def _add_import(self, sha: str, root: str, rel: str, status: str, tags: list[str], task: str = "", reason: str = "") -> None:
        with self._con() as c:
            c.execute("INSERT OR REPLACE INTO imports VALUES (?,?,?,?,?,?,?,?,?)",
                      (sha, root, rel, status, task, None, reason, json.dumps(tags), int(time.time())))

    def _set_import(self, sha: str, status: str, doc_id: int | None = None, reason: str = "") -> None:
        with self._con() as c:
            c.execute("UPDATE imports SET status = ?, doc_id = coalesce(?, doc_id), reason = ? WHERE sha = ?", (status, doc_id, reason, sha))

    # ------------------------------------------------------------------ summaries
    def queue_new(self, ops: PaperlessOps) -> int:
        ids = ops.ids()
        with self._con() as c:
            have = {d for (d,) in c.execute("SELECT doc_id FROM summaries")}
            new = [d for d in ids if d not in have]
            c.executemany("INSERT OR IGNORE INTO summaries (doc_id, status, t) VALUES (?, 'queued', ?)", [(d, int(time.time())) for d in new])
            gone = have - set(ids)
            for d in gone:
                c.execute("DELETE FROM summaries WHERE doc_id = ?", (d,))
        return len(new)

    def again(self, did: int) -> None:
        with self._con() as c:
            c.execute("INSERT INTO summaries (doc_id, status, t) VALUES (?, 'queued', ?) ON CONFLICT(doc_id) DO UPDATE SET status = 'queued', "
                      "tries = 0, error = '', t = excluded.t", (int(did), int(time.time())))

    def summary_step(self, ops: PaperlessOps) -> bool:
        """Summarise the next queued document (newest first). False when there was nothing to do (or the AI is away)."""
        if time.time() < self.state["ai_wait_until"]:
            return False
        with self._con() as c:
            row = c.execute("SELECT doc_id, note_id, tries FROM summaries WHERE status = 'queued' ORDER BY doc_id DESC LIMIT 1").fetchone()
        if not row:
            return False
        did, old_note, tries = row
        self._sum(did, status="running")
        try:
            doc = ops.doc(did)
        except Exception as e:  # noqa: BLE001
            self._sum(did, status="queued" if tries < 3 else "failed", error=str(e)[:200], tries=tries + 1)
            return True
        self.state["current"] = str(doc.get("title") or "")[:120]
        if not str(doc.get("content") or "").strip():
            self._sum(did, status="skipped", error="no readable text", summary="")
            self.state["current"] = ""
            return True
        try:
            r = self.chat(prompt(doc, self.lang))
        except Exception as e:  # noqa: BLE001 - localai.Disabled / Unavailable: put it back, wait a while
            self._sum(did, status="queued", error=str(e)[:200])
            self.state.update(summary_error=str(e)[:200], ai_wait_until=time.time() + 600, current="")
            return False
        p = parse(r.get("text", ""))
        if not p["summary"]:
            self._sum(did, status="queued" if tries < 2 else "failed", error="the model gave no summary", tries=tries + 1)
            self.state["current"] = ""
            return True
        note_id = self._write(ops, doc, p, old_note)
        self._sum(did, status="done", summary=p["summary"], suggest=json.dumps({k: p[k] for k in ("title", "correspondent", "type", "tags")}),
                  src=str(r.get("where", "")), ms=int(r.get("ms") or 0), note_id=note_id, error="")
        self.state.update(summary_error="", current="", last=int(time.time()))
        self.after_change()
        return True

    def _write(self, ops: PaperlessOps, doc: dict[str, Any], p: dict[str, Any], old_note: int | None) -> int | None:
        did = int(doc["id"])
        if old_note:
            try:
                ops.delete_note(did, old_note)
            except Exception:  # noqa: BLE001 - already gone
                pass
        note_id = None
        try:
            note_id = ops.add_note(did, f"{NOTE_HEAD}\n{p['summary']}")
        except Exception as e:  # noqa: BLE001 - notes switched off in Paperless: the custom field still has it
            self.state["summary_error"] = f"note: {e}"[:200]
        body: dict[str, Any] = {}
        try:
            fid = ops.summary_field()
            fields = [f for f in (doc.get("custom_fields") or []) if int(f.get("field", -1)) != fid]
            body["custom_fields"] = fields + [{"field": fid, "value": p["summary"]}]
        except Exception as e:  # noqa: BLE001
            self.state["summary_error"] = f"custom field: {e}"[:200]
        try:
            if p["title"] and auto_title(str(doc.get("title") or ""), str(doc.get("original_file_name") or "")):
                body["title"] = p["title"]
            if p["correspondent"] and not doc.get("correspondent"):
                body["correspondent"] = ops.ensure("correspondents", p["correspondent"])
            if p["type"] and p["type"] != "other" and not doc.get("document_type"):
                body["document_type"] = ops.ensure("document_types", p["type"].capitalize())
            tags = {t for t in (ops.find("tags", n) for n in p["tags"]) if t is not None and n_ok(ops, t)}
            if tags - set(doc.get("tags") or []):
                body["tags"] = sorted(set(doc.get("tags") or []) | tags)
        except Exception as e:  # noqa: BLE001 - suggestions are extras
            self.state["summary_error"] = f"suggestions: {e}"[:200]
        if body:
            try:
                ops.patch(did, body)
            except Exception as e:  # noqa: BLE001
                self.state["summary_error"] = f"saving: {e}"[:200]
        return note_id

    def _sum(self, did: int, **kw: Any) -> None:
        kw["t"] = int(time.time())
        with self._con() as c:
            c.execute(f"UPDATE summaries SET {', '.join(f'{k} = ?' for k in kw)} WHERE doc_id = ?", [*kw.values(), int(did)])

    # ------------------------------------------------------------------ one round (the background thread calls this)
    def round(self, max_summaries: int = 1) -> dict[str, Any]:
        if not self._lock.acquire(blocking=False):
            return {"busy": True}
        try:
            ops = self._ops()
            if ops is None:
                return {"connected": False}
            out: dict[str, Any] = {"connected": True}
            if self.import_on():
                try:
                    out["import"] = self.import_step(ops)
                except Exception as e:  # noqa: BLE001
                    self.state["import_error"] = str(e)[:200]
            if self.summary_on():
                try:
                    out["queued"] = self.queue_new(ops)
                    n = 0
                    while n < max_summaries and self.summary_step(ops):
                        n += 1
                    out["summarized"] = n
                except Exception as e:  # noqa: BLE001
                    self.state["summary_error"] = str(e)[:200]
            return out
        finally:
            self._lock.release()

    # ------------------------------------------------------------------ for the app
    def summaries(self, ids: Iterable[int]) -> dict[int, dict[str, Any]]:
        ids = [int(i) for i in ids if i is not None]
        if not ids:
            return {}
        with self._con() as c:
            rows = c.execute(f"SELECT doc_id, status, summary, suggest, src, t, error FROM summaries WHERE doc_id IN ({','.join('?' * len(ids))})",
                             ids).fetchall()
        return {d: {"state": s, "summary": su or "", "suggest": json.loads(sg) if sg else None, "where": src or "", "t": t, "error": e or ""}
                for d, s, su, sg, src, t, e in rows}

    def status(self) -> dict[str, Any]:
        with self._con() as c:
            imp = dict(c.execute("SELECT status, count(*) FROM imports GROUP BY status").fetchall())
            summ = dict(c.execute("SELECT status, count(*) FROM summaries GROUP BY status").fetchall())
            looked = c.execute("SELECT count(*) FROM seen").fetchone()[0]
        reading = summ.get("queued", 0) + summ.get("running", 0)
        on = self.summary_on()
        line = (f"AI is reading {reading} document{'s' if reading != 1 else ''}" if reading and on else
                ("AI summaries are switched off" if not on else ("Every document has a summary" if summ.get("done") else "No documents to read yet")))
        if imp.get("sent"):
            line += f" · {imp['sent']} on the way into Paperless"
        return {"line": line, "reading": reading if on else 0, "summaries": summ, "imports": imp, "files_checked": looked,
                "summary_on": on, "import_on": self.import_on(), **self.state}


def n_ok(ops: PaperlessOps, tag_id: int) -> bool:
    """Our own import tags are never 'suggested'."""
    return tag_id != ops.find("tags", IMPORT_TAG)
