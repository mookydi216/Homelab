import class_notes as cn


def test_paragraphs_split_on_pauses_and_key_terms():
    segs = [{"start": 0, "end": 5, "text": "Today we study photosynthesis."}, {"start": 5.5, "end": 9, "text": "Photosynthesis makes glucose in the chloroplast."},
            {"start": 30, "end": 34, "text": "Next the chloroplast structure and glucose storage."}]
    p = cn.paragraphs(segs)
    assert [m for m, _ in p] == [0, 30] and "glucose" in p[0][1]
    md = cn.note_markdown("Biology 3", "Biology", "2026-12-04", "en", segs)
    assert "## Key terms" in md and "photosynthesis" in md and "**00:30**" in md and md.startswith("# Biology 3")


def test_lesson_states_and_note_names(tmp_path, monkeypatch):
    import os
    (tmp_path / "config.toml").write_text('name = "T"\ntoken = "t"\n', encoding="utf-8")
    for k, v in {"HOMELAB_AGENT_CONFIG": "config.toml", "HOMELAB_ACCESS": "access.json", "HOMELAB_SECURITY": "security.json",
                 "HOMELAB_PROFILES": "profiles.json", "HOMELAB_CLOUD": "cloud"}.items():
        os.environ.setdefault(k, str(tmp_path / v))
    os.environ.setdefault("HOMELAB_FILES_INDEX", "0")
    import asyncio

    import routes_classes as rc
    import routes_whisper
    import server_app
    monkeypatch.setattr(rc, "META", tmp_path / "classes.json")
    monkeypatch.setattr(server_app, "NOTES_DIR", tmp_path / "notes")
    for cid in ("lesson01", "lesson02", "lesson03"):
        rc._set(cid, state="queued", subject="Maths", day="2026-12-04")
        (tmp_path / cid).write_bytes(b"x")
        rc.on_transcribed({"cid": cid, "audio": str(tmp_path / cid), "out": str(tmp_path / "none")}, {"segments": []})
    assert sorted(p.name for p in (tmp_path / "notes/Classes").iterdir()) == [
        "2026-12-04 Maths (2).md", "2026-12-04 Maths (3).md", "2026-12-04 Maths.md"]
    rc._set("lesson04", state="queued")
    monkeypatch.setattr(routes_whisper.queue, "get", lambda jid: {"state": "failed", "error": "boom"})
    states = [r["state"] for r in asyncio.run(rc.class_list())["items"]]
    assert states == ["failed", "done", "done", "done"]
