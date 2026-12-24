import os
import time

import pytest

import sentinel as sn


def make(tmp_path):
    root = tmp_path / "cold"
    root.mkdir()
    (root / "a.bin").write_bytes(b"A" * 5000)
    (root / "b.bin").write_bytes(b"B" * 5000)
    (root / ".hidden").write_bytes(b"x")
    return root, sn.Sentinel(tmp_path / "s.db", [str(root)])


def test_first_audit_builds_baseline_and_second_is_clean(tmp_path):
    root, s = make(tmp_path)
    assert s.audit()["new"] == 2
    r = s.audit(now=time.time() + 5)
    assert r["new"] == 0 and r["checked"] == 2 and r["corrupt"] == 0 and not s.issues()


def test_silent_corruption_is_found_and_legit_edit_is_not(tmp_path):
    root, s = make(tmp_path)
    s.audit()
    a, b = root / "a.bin", root / "b.bin"
    st = a.stat()
    a.write_bytes(b"A" * 4999 + b"Z")  # flip a byte ...
    os.utime(a, (st.st_atime, st.st_mtime))  # ... without touching the modification time = bit rot
    b.write_bytes(b"B" * 6000)  # a normal edit
    os.utime(b, (st.st_atime, st.st_mtime + 100))
    r = s.audit(now=time.time() + 5)
    assert r["corrupt"] == 1 and r["updated"] == 1
    iss = s.issues()
    assert len(iss) == 1 and iss[0]["path"].endswith("a.bin") and iss[0]["kind"] == "corrupt"
    assert s.alerts() and "bit rot" in s.alerts()[0]["x"]


def test_missing_file(tmp_path):
    root, s = make(tmp_path)
    s.audit()
    (root / "a.bin").unlink()
    r = s.audit(now=time.time() + 5)
    assert r["missing"] == 1 and s.issues()[0]["kind"] == "missing"


def test_symlinked_watched_folder_is_guarded_without_looping(tmp_path):
    root = tmp_path / "cold"
    root.mkdir()
    outside = tmp_path / "SafeBox"
    outside.mkdir()
    (outside / "kept.bin").write_bytes(b"K" * 5000)
    (root / "MyPhone").symlink_to(outside, target_is_directory=True)
    (root / "back-to-root").symlink_to(root, target_is_directory=True)
    s = sn.Sentinel(tmp_path / "s.db", [str(root)])
    assert s.audit()["new"] == 1          # the symlinked folder is walked exactly once
    guarded = str(root / "MyPhone" / "kept.bin")
    assert [r[0] for r in s.db.execute("SELECT path FROM f")] == [guarded]
    assert s.audit(now=time.time() + 5)["checked"] == 1
    assert not s.issues()                  # no false "File missing" for a symlinked folder


def test_missing_warning_self_heals_when_file_is_back(tmp_path):
    root, s = make(tmp_path)
    s.audit()
    gone = root / "a.bin"
    gone.unlink()
    assert s.audit(now=time.time() + 5)["missing"] == 1
    assert len(s.issues()) == 1
    gone.write_bytes(b"A" * 5000)
    assert s.issues() == []                # readable again: warning and stale baseline are gone
    assert s.alerts() == []
    assert s.audit(now=time.time() + 10)["new"] == 1
    assert s.status()["files"] == 2 and not s.issues()


def test_clean_all_forgets_stale_warnings_but_keeps_live_files(tmp_path):
    root, s = make(tmp_path)
    s.audit()
    (root / "a.bin").unlink()                       # stale "missing" after a move
    s.audit(now=time.time() + 5)
    assert len(s.issues()) == 1
    cleared = s.clean_all()
    assert cleared == {"warnings": 1, "forgotten": 1}
    assert not s.issues()
    r = s.audit(now=time.time() + 10)
    assert r["missing"] == 0 and not s.issues()    # the gone file is not re-flagged
    assert (root / "b.bin").exists() and s.status()["files"] == 1  # live baseline kept


def test_repair_from_mirror_checks_checksum(tmp_path):
    root, s = make(tmp_path)
    mirror = tmp_path / "mirror.bin"
    mirror.write_bytes(b"A" * 5000)
    s.audit()
    a = root / "a.bin"
    st = a.stat()
    a.write_bytes(b"A" * 4999 + b"Z")
    os.utime(a, (st.st_atime, st.st_mtime))
    s.audit(now=time.time() + 5)
    opts = s.options(str(a), copies=[str(mirror), str(tmp_path / "nope")], backups=["nightly"])
    ids = [o["id"] for o in opts]
    assert ids[0] == "mirror" and "backup" in ids and "accept" in ids and ids.count("mirror") == 1
    bad = tmp_path / "bad.bin"
    bad.write_bytes(b"A" * 4999 + b"Q")
    with pytest.raises(ValueError):
        s.repair_from(str(a), str(bad))
    s.repair_from(str(a), str(mirror))
    assert a.read_bytes() == b"A" * 5000 and (root / "a.bin.corrupt").exists() and not s.issues()


def test_budget_limits_work_and_resolve(tmp_path):
    root, s = make(tmp_path)
    r = s.audit(budget_bytes=6000)
    assert r["new"] == 1  # the second file waits for the next audit
    assert s.audit(now=time.time() + 5)["new"] == 1
    p = str(root / "a.bin")
    s.resolve(p, "forget")
    assert s.status()["files"] == 1


def test_build_output_is_not_guarded(tmp_path):
    root, s = make(tmp_path)
    b = root / "app" / "build" / "tmp"
    b.mkdir(parents=True)
    (b / "X.class").write_bytes(b"x")
    s.audit()
    assert not any("build" in i["path"] for i in s.issues())
    (b / "X.class").unlink()
    r = s.audit(now=time.time() + 5)
    assert r["missing"] == 0 and s.issues() == []


def test_missing_alert_has_one_tap_forget_action(tmp_path):
    root, s = make(tmp_path)
    s.audit()
    gone = root / "a.bin"
    gone.unlink()
    s.audit(now=time.time() + 5)
    al = s.alerts()[0]
    assert "File missing" in al["x"] and len(al["actions"]) == 1
    a = al["actions"][0]
    assert a["label"] == "Deleted on purpose — forget it" and a["method"] == "POST"
    assert a["path"] == "/v1/sentinel/resolve" and a["body"]["how"] == "forget"
    assert a["body"]["path"] == str(gone)
    s.resolve(a["body"]["path"], a["body"]["how"])
    assert s.issues() == [] and s.alerts() == [] and s.status()["files"] == 1


def test_generated_project_folders_are_skipped(tmp_path, monkeypatch):
    projects = tmp_path / "projects"
    monkeypatch.setattr(sn, "PROJECTS_ROOT", projects)
    root = projects / "kicad-projects" / "ship"
    root.mkdir(parents=True)
    generated = [root / "apks" / "ChameleonWatch-debug.apk", root / "outputs" / "firmware.bin",
                 root / "app" / "assets" / "firmware" / "tracker.zip", root / "build" / "X.class"]
    for p in generated:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"generated")
    keep = root / "keep.bin"
    keep.write_bytes(b"keep")
    s = sn.Sentinel(tmp_path / "s.db", [str(projects)])
    assert s.audit()["new"] == 1
    assert s.status()["files"] == 1 and not s.issues()
    assert all(sn.skipped(p, [projects]) for p in generated)
    assert not sn.skipped(keep, [projects])
    for p in generated:
        p.unlink()
    assert s.audit(now=time.time() + 5)["missing"] == 0
    assert s.issues() == []


def test_apks_outside_projects_are_still_guarded(tmp_path, monkeypatch):
    monkeypatch.setattr(sn, "PROJECTS_ROOT", tmp_path / "projects")
    root = tmp_path / "other"
    p = root / "apks" / "app.apk"
    p.parent.mkdir(parents=True)
    p.write_bytes(b"keep")
    s = sn.Sentinel(tmp_path / "s.db", [str(root)])
    assert s.audit()["new"] == 1
    assert not sn.skipped(p, [root])


def test_moved_and_on_purpose_files_are_not_missing(tmp_path):
    """2026-11-30: files our tools moved (same checksum / same name+size) or replaced on purpose never alert."""
    import sentinel as sm
    root = tmp_path / "Books"
    (root / "a").mkdir(parents=True)
    moved = root / "a" / "book.epub"
    moved.write_bytes(b"epub-bytes")
    part = root / "a" / "Part01.mp3"
    part.write_bytes(b"audio")
    real = root / "a" / "design.step"
    real.write_bytes(b"cad")
    s = sm.Sentinel(tmp_path / "s.db", [str(root)])
    s.audit()
    (root / "series").mkdir()
    moved.rename(root / "series" / "book.epub")          # moved into a series folder
    part.unlink()                                         # replaced by a joined audiobook
    real.unlink()                                         # a real loss
    s.intentional = lambda: {str(part)}
    s.audit()
    missing = [i["path"] for i in s.issues() if i["kind"] == "missing"]
    assert missing == [str(real)]


def test_many_missing_become_one_summary_alert(tmp_path):
    import sentinel as sm
    root = tmp_path / "Books"
    root.mkdir()
    for i in range(8):
        (root / f"f{i}.mp3").write_bytes(bytes([i]) * (i + 1))
    s = sm.Sentinel(tmp_path / "s.db", [str(root)])
    s.audit()
    for i in range(8):
        (root / f"f{i}.mp3").unlink()
    s.audit()
    alerts = s.alerts()
    assert len(alerts) == 1 and "8 files are missing" in alerts[0]["x"]
    assert alerts[0]["actions"][0]["body"] == {"only": "missing"}
    assert s.clean_missing()["warnings"] == 8 and s.issues() == []


def test_files_in_trash_were_deleted_on_purpose(tmp_path):
    import sentinel as sm
    root = tmp_path / "Books"
    root.mkdir()
    (root / "book.epub").write_bytes(b"x" * 10)
    s = sm.Sentinel(tmp_path / "s.db", [str(root)])
    s.audit()
    (root / ".trash").mkdir()
    (root / "book.epub").rename(root / ".trash" / "book.epub")
    s.audit()
    assert [i for i in s.issues() if i["kind"] == "missing"] == []


def test_alert_text_and_issue_detail_are_specific():
    import time
    import sentinel as sn
    now = time.time()
    miss = [{"path": f"/home/user/homelab/agent/file{i}.py", "kind": "missing", "since": now - 3 * 86400, "size": 2048} for i in range(7)]
    t = sn.summary_text(miss, now)
    assert "7 files are missing" in t and "homelab/agent" in t and "file0.py" in t and "View" in t and "14.0 KB" in t
    d = sn.describe(miss[0], now)
    assert d["name"] == "file0.py" and d["folder"].endswith("agent") and "Missing" in d["detail"] and "3 d ago" in d["detail"]


def test_a_merged_folder_is_not_reported_as_missing(tmp_path):
    import sentinel as sn
    notes = tmp_path / "notes"
    (notes / "accounts" / "me.merged-2026").mkdir(parents=True)
    (notes / "accounts" / "me").mkdir(parents=True)
    (notes / "note-1.md").write_text("hello")                                   # merged copy
    (notes / "accounts" / "me.merged-2026" / "note-2.md").write_text("world!")   # renamed source folder
    gone1 = str(notes / "accounts" / "me" / "note-1.md")
    gone2 = str(notes / "accounts" / "me" / "note-2.md")
    gone3 = str(notes / "accounts" / "me" / "note-3.md")
    assert sn.moved_nearby(gone1, 5) and sn.moved_nearby(gone2, 6)
    assert not sn.moved_nearby(gone1, 99)          # same name, different size: a real change
    assert not sn.moved_nearby(gone3, 4)           # nothing like it anywhere: really missing
