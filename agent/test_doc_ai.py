"""Tests for doc_ai.py (documents into Paperless + AI summaries) - run: python test_doc_ai.py"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import doc_ai


def test_judge_is_conservative():
    ok = lambda rel, size=50_000, pages=None: doc_ai.judge(rel, size, pages)[0]  # noqa: E731
    assert ok("Downloads/fatura-edp.pdf") and ok("Phone/x/report.docx") and ok("a/contrato.odt")
    assert not ok("Paperless/inbox.pdf")  # Paperless's own inbox
    assert not ok("Phone/SM/Folders/Camera/20261106_195835.jpg")  # a photo
    assert ok("Phone/SM/Folders/Scans/20261106_195835.jpg") and ok("Phone/SM/Documents/x.png")
    assert ok("Phone/SM/Folders/Camera/CamScanner 11-12-2026.jpg") and ok("Phone/scan_0001.jpg")
    assert not ok("notes.txt") and ok("Documentos/leia-me.txt")
    assert not ok("x/Books/novel.pdf") and not ok("x/[Bob] -- Anna’s Archive_print.pdf")
    assert not ok("x/long.pdf", pages=300) and ok("x/short.pdf", pages=3)
    assert not ok("x/tiny.pdf", 10) and not ok("x/huge.pdf", 200 * 1024 * 1024)
    assert not ok("x/.hidden/a.pdf") and not ok("x/song.mp3") and not ok("x/book.epub")


def test_hash_and_pages():
    d = Path(tempfile.mkdtemp())
    p = d / "a.pdf"
    p.write_bytes(b"%PDF-1.4\n1 0 obj << /Type /Pages /Kids [2 0 R 3 0 R] /Count 2 >>\n2 0 obj << /Type /Page >>\n3 0 obj << /Type /Page >>\n")
    sha, pages = doc_ai.hash_and_pages(p)
    assert len(sha) == 64 and pages == 2
    t = d / "a.txt"
    t.write_text("hello")
    assert doc_ai.hash_and_pages(t)[1] is None


def test_parse_and_titles():
    reply = """Here you go:
SUMMARY:
- What it is: An electricity bill for October.
- From: EDP Comercial
- Key dates and amounts: issued 2026-10-05, total 54,20 EUR
- Deadline: pay by 2026-10-25
TITLE: EDP electricity bill October 2026
CORRESPONDENT: EDP Comercial
TYPE: Invoice
TAGS: electricity, home, none"""
    p = doc_ai.parse(reply)
    assert p["summary"].splitlines()[0] == "- What it is: An electricity bill for October." and len(p["summary"].splitlines()) == 4
    assert p["title"] == "EDP electricity bill October 2026" and p["correspondent"] == "EDP Comercial" and p["type"] == "invoice"
    assert p["tags"] == ["electricity", "home"]
    assert doc_ai.parse("CORRESPONDENT: unknown\nTYPE: banana")["correspondent"] == "" and doc_ai.parse("TYPE: banana")["type"] == ""
    assert doc_ai.parse("Just a plain answer.\nSecond line.")["summary"] == "- Just a plain answer.\n- Second line."
    assert doc_ai.auto_title("scan_0001", "scan_0001.pdf") and doc_ai.auto_title("IMG_20261106_195835", "x.jpg")
    assert doc_ai.auto_title("fatura", "fatura.pdf") and not doc_ai.auto_title("EDP bill", "fatura.pdf")
    assert doc_ai.dup_of("Not consuming x.pdf: It is a duplicate of Bill (#12).") == 12
    msgs = doc_ai.prompt({"title": "t", "original_file_name": "f.pdf", "content": "word " * 5000})
    assert len(msgs[1]["content"]) < doc_ai.TEXT_CHARS + 200 and "SUMMARY:" in msgs[0]["content"]


class FakePaperless:
    """Just enough of Paperless's API: documents, tasks, tags, correspondents, document types, custom fields, notes."""

    def __init__(self):
        self.docs, self.tasks, self.calls = {}, {}, []
        self.names = {"tags": {}, "correspondents": {}, "document_types": {}, "custom_fields": {}}
        self.http = self
        self.next_id = 1

    # paperless.Paperless.upload
    def upload(self, name, data, title=""):
        uid = f"task-{len(self.tasks) + 1}"
        dup = next((d for d in self.docs.values() if d["_data"] == data), None)
        if dup:
            self.tasks[uid] = {"status": "FAILURE", "result": f"{name}: Not consuming {name}: It is a duplicate of x (#{dup['id']})"}
        else:
            did = self.next_id
            self.next_id += 1
            self.docs[did] = {"id": did, "title": Path(name).stem, "original_file_name": name, "content": data.decode(errors="replace"),
                              "tags": [], "correspondent": None, "document_type": None, "custom_fields": [], "notes": [], "_data": data}
            self.tasks[uid] = {"status": "SUCCESS", "related_document": str(did)}
        return {"task": uid, "name": name}

    def call(self, path, body=None, method=None, headers=None):
        self.calls.append((method or ("POST" if body is not None else "GET"), path, body))
        for kind in self.names:
            if path.startswith(f"/api/{kind}/?"):
                return {"next": None, "results": [{"id": i, "name": n} for n, i in self.names[kind].items()]}
            if path == f"/api/{kind}/" and body is not None:
                i = 100 + sum(len(v) for v in self.names.values())
                self.names[kind][body["name"]] = i
                return {"id": i, "name": body["name"]}
        if path.startswith("/api/tasks/?task_id="):
            t = self.tasks.get(path.split("=", 1)[1])
            return [t] if t else []
        if path.startswith("/api/documents/?"):
            return {"next": None, "results": [{"id": i} for i in sorted(self.docs, reverse=True)]}
        if path.endswith("/notes/") and body is not None:
            did = int(path.split("/")[3])
            n = {"id": 500 + len(self.docs[did]["notes"]), "note": body["note"]}
            self.docs[did]["notes"].append(n)
            return self.docs[did]["notes"]
        if "/notes/?id=" in path and method == "DELETE":
            did, nid = int(path.split("/")[3]), int(path.rsplit("=", 1)[1])
            self.docs[did]["notes"] = [n for n in self.docs[did]["notes"] if n["id"] != nid]
            return {}
        if path.startswith("/api/documents/"):
            did = int(path.split("/")[3])
            if method == "PATCH":
                self.docs[did].update(body)
            return {k: v for k, v in self.docs[did].items() if k != "_data"}
        raise OSError(path)


def _pipe(tmp, pl, files, replies, on=True):
    def chat(m):
        if not replies:
            raise OSError("no AI")
        return {"text": replies.pop(0), "where": "this server", "ms": 5}
    rows = lambda: [{"root": "cloud:me", "root_name": "Cloud", "path": rel, "size": (tmp / "files" / rel).stat().st_size,  # noqa: E731
                     "mtime": int((tmp / "files" / rel).stat().st_mtime)} for rel in files]
    return doc_ai.DocAI(tmp / "s.db", paperless=lambda: pl, candidates=rows, resolve=lambda root, rel: tmp / "files" / rel, chat=chat,
                        summary_on=lambda: on)


REPLY = "SUMMARY:\n- What it is: a water bill\n- From: Águas\n- Key dates and amounts: 12,00 EUR\n- Deadline: none\nTITLE: Water bill\nCORRESPONDENT: Águas do Porto\nTYPE: bill\nTAGS: home"


def test_import_dedupe_tag_and_summary():
    tmp = Path(tempfile.mkdtemp())
    (tmp / "files" / "Phone" / "Scans").mkdir(parents=True)
    (tmp / "files" / "Phone" / "Camera").mkdir(parents=True)
    body = b"Water bill 12,00 EUR " * 100
    (tmp / "files" / "Phone" / "Scans" / "scan_0001.pdf").write_bytes(body)
    (tmp / "files" / "copy.pdf").write_bytes(body)  # the same content in a second place
    (tmp / "files" / "Phone" / "Camera" / "IMG_1.jpg").write_bytes(b"x" * 5000)  # a photo: never sent
    pl = FakePaperless()
    pl.names["tags"]["home"] = 7
    files = ["Phone/Scans/scan_0001.pdf", "copy.pdf", "Phone/Camera/IMG_1.jpg"]
    p = _pipe(tmp, pl, files, [REPLY])
    ops = doc_ai.PaperlessOps(pl)
    assert p.import_step(ops)["sent"] == 1 and len(pl.docs) == 1
    assert p.import_step(ops)["done"] == 1  # task finished -> tagged; the copy has the same SHA-256 -> not sent again
    assert len(pl.tasks) == 1 and len(pl.docs) == 1
    doc = pl.docs[1]
    tag_names = {i: n for n, i in pl.names["tags"].items()}
    assert {tag_names[t] for t in doc["tags"]} == {doc_ai.IMPORT_TAG, "Scans"}
    assert p.status()["imports"] == {"done": 1}
    assert p.import_step(ops) == {"checked": 0, "sent": 0, "done": 0}  # nothing new: no file is read again
    # the summary
    assert p.queue_new(ops) == 1 and p.status()["reading"] == 1 and "AI is reading 1 document" in p.status()["line"]
    assert p.summary_step(ops)
    doc = pl.docs[1]
    assert doc["notes"][0]["note"].startswith(doc_ai.NOTE_HEAD) and "water bill" in doc["notes"][0]["note"]
    fid = pl.names["custom_fields"][doc_ai.SUMMARY_FIELD]
    assert doc["custom_fields"] == [{"field": fid, "value": p.summaries([1])[1]["summary"]}]
    assert doc["title"] == "Water bill"  # the title was just the file name
    assert doc["correspondent"] == pl.names["correspondents"]["Águas do Porto"] and doc["document_type"] == pl.names["document_types"]["Bill"]
    assert 7 in doc["tags"]  # an existing tag the model named
    s = p.summaries([1])[1]
    assert s["state"] == "done" and s["where"] == "this server" and s["suggest"]["type"] == "bill"
    assert p.status()["reading"] == 0 and p.status()["line"] == "Every document has a summary"
    # again: the old note goes, a new one comes; a title the owner set is kept
    doc["title"] = "My title"
    p.again(1)
    p.chat = lambda m: {"text": REPLY.replace("12,00", "13,00"), "where": "Gaming PC", "ms": 3}
    assert p.summary_step(ops)
    assert len(doc["notes"]) == 1 and "13,00" in doc["notes"][0]["note"] and doc["title"] == "My title"
    assert p.summaries([1])[1]["where"] == "Gaming PC"


def test_duplicate_from_paperless_and_ai_away():
    tmp = Path(tempfile.mkdtemp())
    (tmp / "files").mkdir()
    (tmp / "files" / "a.pdf").write_bytes(b"same bytes " * 200)
    pl = FakePaperless()
    pl.upload("earlier.pdf", b"same bytes " * 200)  # already in Paperless (sent from the phone's share menu, say)
    p = _pipe(tmp, pl, ["a.pdf"], [])
    ops = doc_ai.PaperlessOps(pl)
    p.import_step(ops)
    p.import_step(ops)
    with p._con() as c:
        assert c.execute("SELECT status, doc_id FROM imports").fetchone() == ("dup", 1)
    p.queue_new(ops)
    assert not p.summary_step(ops)  # the AI does not answer: put back, wait
    assert p.summaries([1])[1]["state"] == "queued" and p.state["ai_wait_until"] > 0
    assert not p.summary_step(ops)  # waiting


def test_round_switches():
    tmp = Path(tempfile.mkdtemp())
    (tmp / "files").mkdir()
    pl = FakePaperless()
    p = _pipe(tmp, pl, [], [], on=False)
    assert p.round() == {"connected": True, "import": {"checked": 0, "sent": 0, "done": 0}}
    assert p.status()["line"] == "AI summaries are switched off"
    p2 = doc_ai.DocAI(tmp / "t.db", paperless=lambda: None, candidates=list, resolve=None, chat=None, summary_on=lambda: True)
    assert p2.round() == {"connected": False}
    assert json.loads(json.dumps(p.status()))


def test_a_refused_file_does_not_hold_up_the_others():
    import urllib.error
    tmp = Path(tempfile.mkdtemp())
    (tmp / "files").mkdir()
    (tmp / "files" / "bad.pdf").write_bytes(b"bad bytes " * 200)
    (tmp / "files" / "good.pdf").write_bytes(b"good bytes " * 200)
    pl = FakePaperless()
    upload, down = pl.upload, []

    def picky(name, data):
        if down:
            raise OSError("connection refused")
        if name == "bad.pdf":
            raise urllib.error.HTTPError("http://x", 400, "Bad Request", {}, None)
        return upload(name, data)
    pl.upload = picky
    p = _pipe(tmp, pl, ["bad.pdf", "good.pdf"], [])
    ops = doc_ai.PaperlessOps(pl)
    down.append(1)
    assert p.import_step(ops)["sent"] == 0 and p.status()["imports"] == {}  # Paperless away: nothing is written off
    down.clear()
    assert p.import_step(ops)["sent"] == 1
    assert p.status()["imports"] == {"failed": 1, "sent": 1}


def test_a_summary_cut_off_by_a_restart_is_queued_again():
    tmp = Path(tempfile.mkdtemp())
    p = _pipe(tmp, FakePaperless(), [], [])
    p.again(5)
    p._sum(5, status="running")
    assert _pipe(tmp, FakePaperless(), [], []).summaries([5])[5]["state"] == "queued"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
    print(f"\n{len(fns)}/{len(fns)} doc_ai tests passed")
