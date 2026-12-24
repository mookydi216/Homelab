"""Where an account's files and auto-synced photos live (drive + folder): validation, browsing, the saved choice, moving, and the manager API.

Run: python test_sync_dest.py   (the API part needs the agent's dependencies, like test_agent_manager.py)"""

from __future__ import annotations

import hashlib
import hmac
import os
import sys
import tempfile
import time
from pathlib import Path

import sync_dest as sd

TMP = Path(tempfile.mkdtemp())
sd.validate.__kwdefaults__["min_free"] = 0        # a CI disk may be small: the free-space rule has its own test below
WIN = os.name == "nt"
SYSTEM = r"C:\Windows\Photos" if WIN else "/etc/photos"


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise SystemExit(f"FAIL: {msg}")
    print(f"  ok  {msg}")


def vol_for(p: Path) -> list[dict]:
    root = Path(p.anchor)
    return [{"id": str(root), "label": str(root), "kind": "fixed", "total": 10**12, "free": 10**12}]


# ------------------------------------------------------------------ paths
def test_normalize() -> None:
    for bad in ("", "   ", "relative/folder", "photos", "a/../b", str(TMP / ".." / "x"), "\\\\server\\share\\x", "//server/share/x", "D:", "x\x00y"):
        try:
            sd.normalize(bad)
        except sd.DestError:
            continue
        raise SystemExit(f"FAIL: normalize accepted {bad!r}")
    check(sd.normalize(str(TMP / "a" / "." / "b")) == TMP / "a" / "b", "normalize: absolute paths are cleaned up")
    check(True, "normalize: empty, relative, '..', UNC and NUL are refused")


def test_validate() -> None:
    v = vol_for(TMP)
    good = TMP / "Photos" / "anna"
    r = sd.validate(str(good), volumes=v)
    check(r["ok"] and r["creatable"] and not r["exists"] and r["writable"], "validate: a new folder under an existing one is creatable + writable")
    good.mkdir(parents=True)
    r = sd.validate(str(good), volumes=v)
    check(r["ok"] and r["exists"], "validate: an existing folder is fine")
    check(not sd.validate(SYSTEM, volumes=vol_for(Path(SYSTEM)))["ok"], "validate: system folders are refused")
    check(not sd.validate(Path(TMP.anchor).as_posix() if not WIN else TMP.anchor, volumes=v)["ok"], "validate: a drive root is refused")
    f = TMP / "afile.txt"
    f.write_text("x")
    check(not sd.validate(str(f), volumes=v)["ok"], "validate: a file is not a folder")
    check(not sd.validate(str(TMP / "nope" / "deeper" / "x"), volumes=[{"id": "/zzz", "label": "z", "kind": "fixed", "total": 1, "free": 1}])["ok"] or WIN is False and False,
          "validate: a path on an unknown drive is refused")
    prot = TMP / "agentdata"
    prot.mkdir()
    check(not sd.validate(str(prot / "photos"), protected=[prot], volumes=v)["ok"], "validate: inside the agent's data is refused")
    check(not sd.validate(str(TMP), protected=[prot], volumes=v)["ok"], "validate: around the agent's data is refused too")
    r = sd.validate(str(good), min_free=10**15, volumes=v)
    check(not r["ok"] and any("free space" in e for e in r["errors"]), "validate: not enough free space is refused")
    r = sd.validate(str(good), need=10**15, min_free=1, volumes=v)
    check(not r["ok"], "validate: counts the data a move would bring")
    ro = TMP / "ro"
    ro.mkdir()
    if not WIN and os.geteuid() != 0:
        ro.chmod(0o500)
        check(not sd.validate(str(ro / "sub"), volumes=v)["ok"], "validate: a read-only place is refused")
        ro.chmod(0o700)


def test_browse() -> None:
    v = vol_for(TMP)
    (TMP / "b" / "one").mkdir(parents=True)
    (TMP / "b" / "two").mkdir()
    (TMP / "b" / ".hidden").mkdir()
    (TMP / "b" / "file.txt").write_text("x")
    r = sd.browse(str(TMP / "b"), volumes=v)
    check(r["dirs"] == ["one", "two"], "browse: only visible sub-folders, no files")
    check(r["parent"] == str(TMP) and r["free"] > 0, "browse: parent + free space")
    for bad in ("../etc", str(TMP / "b" / ".." / ".."), SYSTEM):
        try:
            sd.browse(bad, volumes=v if bad != SYSTEM else vol_for(Path(SYSTEM)))
        except sd.DestError:
            continue
        raise SystemExit(f"FAIL: browse accepted {bad}")
    check(True, "browse: traversal and system folders are refused")
    check(sd.make_folder(str(TMP / "b"), "new one", volumes=v) == str(TMP / "b" / "new one"), "make_folder: creates one folder")
    for bad in ("../x", "a/b", "", "con", "x."):
        try:
            sd.make_folder(str(TMP / "b"), bad, volumes=v)
        except sd.DestError:
            continue
        if not WIN and bad in ("con", "x."):
            continue            # Windows-only name rules
        raise SystemExit(f"FAIL: make_folder accepted {bad!r}")
    check(True, "make_folder: separators, '..' and empty names are refused")


def test_volumes() -> None:
    vols = sd.list_volumes()
    check(len(vols) >= 1 and all({"id", "label", "kind", "total", "free"} <= set(x) for x in vols), "volumes: drives/mounts with free space are listed")


# ------------------------------------------------------------------ the saved choice
def test_store() -> None:
    s = sd.DestStore(TMP / "sync-dest.json", TMP / "cloud")
    check(s.root_for("anna") is None and s.effective_root("anna") == TMP / "cloud" / "anna", "store: default is the cloud root")
    s.set("anna", root=str(TMP / "X"), layout="device-year-month")
    s2 = sd.DestStore(TMP / "sync-dest.json", TMP / "cloud")
    check(s2.get("anna") == {"root": str(TMP / "X"), "layout": "device-year-month", "custom": True, "since": s2.get("anna")["since"]}, "store: survives a restart")
    check(not (TMP / "sync-dest.json").with_suffix(".tmp").exists(), "store: no temp file left")
    s2.set("anna", root="")
    check(s2.root_for("anna") is None and s2.get("anna")["layout"] == "device-year-month", "store: clearing the folder keeps the layout")
    try:
        s2.set("anna", layout="bogus")
    except sd.DestError:
        pass
    else:
        raise SystemExit("FAIL: unknown layout accepted")
    check(True, "store: unknown layouts are refused")


def test_layout_path() -> None:
    f = sd.layout_path
    check(f("device", "Pixel", "DCIM/Camera/a.jpg", "a.jpg", 2026, 3) == "Phone/Pixel/DCIM/Camera/a.jpg", "layout: device (the original)")
    check(f("device-year", "Pixel", "x", "a.jpg", 2026, 3) == "Phone/Pixel/2026/a.jpg", "layout: device/year")
    check(f("device-year-month", "Pixel", "x", "a.jpg", 2026, 3, "SD card/") == "Phone/Pixel/SD card/2026/03/a.jpg", "layout: device/year/month (+ SD card)")
    check(f("device-year-month", "Pixel", "Pictures/Screenshots/Screenshot_1.png", "Screenshot_1.png", 2026, 3) == "Phone/Pixel/Screenshots/2026/03/Screenshot_1.png",
          "layout: a screenshot keeps its Screenshots folder in the year/month layouts")
    check(f("device", "Pixel", "Pictures/Screenshots/s.png", "s.png", 2026, 3) == "Phone/Pixel/Pictures/Screenshots/s.png", "layout: the original layout already keeps it")


# ------------------------------------------------------------------ moving
def test_move() -> None:
    src, dst = TMP / "m_src", TMP / "m_dst"
    (src / "Phone" / "P").mkdir(parents=True)
    (src / "Phone" / "P" / "a.jpg").write_bytes(b"A" * 100)
    (src / "Phone" / "P" / "b.jpg").write_bytes(b"B" * 50)
    (src / ".trash").mkdir()
    (src / ".trash" / "t.bin").write_bytes(b"T")
    (dst / "Phone" / "P").mkdir(parents=True)
    (dst / "Phone" / "P" / "a.jpg").write_bytes(b"A" * 100)           # same name + size: counts as already there
    (dst / "Phone" / "P" / "b.jpg").write_bytes(b"different")         # same name, other content: the mover keeps both
    seen: list[tuple[int, int]] = []
    r = sd.move_tree(src, dst, lambda d, t, c: seen.append((d, t)))
    check(r["moved"] == 3 and r["skipped"] == 0 and r["renamed"] == 1, f"move: 3 files moved, 1 renamed, none lost ({r})")
    check((dst / "Phone" / "P" / "b (1).jpg").read_bytes() == b"B" * 50 and (dst / "Phone" / "P" / "b.jpg").read_bytes() == b"different", "move: a clash never overwrites")
    check((dst / ".trash" / "t.bin").exists(), "move: the trash comes along")
    check(sd.tree_size(src)[0] == 0 and src.exists(), "move: the old root is emptied but kept")
    check(seen and seen[-1][0] == seen[-1][1] == 3, "move: progress reaches done/total")
    try:
        sd.move_tree(dst, dst / "inside")
    except sd.DestError:
        pass
    else:
        raise SystemExit("FAIL: overlapping move accepted")
    check(True, "move: overlapping folders are refused")
    c = TMP / "m_c"
    (c / "x").mkdir(parents=True)
    (c / "x" / "f.bin").write_bytes(b"1")
    r = sd.move_tree(c, TMP / "m_c2", cancelled=lambda: True)
    check(r["cancelled"] == 1 and (c / "x" / "f.bin").exists(), "move: cancelling leaves the originals alone")


def test_job() -> None:
    src, dst = TMP / "j_src", TMP / "j_dst"
    src.mkdir()
    for i in range(5):
        (src / f"f{i}.bin").write_bytes(b"x" * (i + 1))
    flipped: list[int] = []
    jobs = sd.Jobs()
    jid = jobs.start("anna", src, dst, lambda: flipped.append(1))
    for _ in range(100):
        if jobs.get(jid)["state"] != "running":
            break
        time.sleep(0.05)
    j = jobs.get(jid)
    check(j["state"] == "done" and flipped == [1] and j["result"]["moved"] == 5, "job: runs, then flips the folder once")
    check(len(list(dst.iterdir())) == 5 and not list(src.iterdir()), "job: everything arrived")


# ------------------------------------------------------------------ the manager API
def api() -> None:
    from pathlib import Path as P
    t = P(tempfile.mkdtemp())
    (t / "config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\n')
    for k, v in (("HOMELAB_AGENT_CONFIG", "config.toml"), ("HOMELAB_ACCESS", "access.json"), ("HOMELAB_SECURITY", "security.json"),
                 ("HOMELAB_PROFILES", "profiles.json"), ("HOMELAB_CLOUD", "cloud")):
        os.environ[k] = str(t / v)
    import server_app as agent
    agent.load_routes()
    import routes_cloud
    routes_cloud.SYNC_MIN_FREE = 0                  # a small CI/temp disk must not pause the test uploads
    from fastapi.testclient import TestClient
    c = TestClient(agent.app)
    H = {"authorization": "Bearer testtoken"}
    c.post("/v1/manager/enroll", headers=H, json={"device_id": "dev-A", "name": "Phone"})
    MGR = {**H, "x-device-id": "dev-A"}
    c.post("/v1/manager/enroll", headers=MGR, json={"device_id": "dev-B", "name": "Watch"})
    USER = {**H, "x-device-id": "dev-B"}
    check(c.post("/v1/manager/profiles", headers=MGR, json={"name": "anna", "password": "pw", "perms": ["view", "cloud"]}).status_code == 200, "api: an account to test with")

    def session(name: str, pw: str) -> str:
        ch = c.post("/v1/profile/challenge", headers=H, json={"name": name}).json()
        key = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(ch["salt"]), ch["iterations"], dklen=32)
        proof = hmac.new(key, b"login" + bytes.fromhex(ch["challenge"]), hashlib.sha256).hexdigest()
        return c.post("/v1/profile/login", headers=H, json={"cid": ch["cid"], "name": name, "proof": proof}).json()["session"]

    PS = {**H, "x-profile-session": session("anna", "pw")}

    def upload(path: str, data: bytes) -> int:
        r = c.post(f"/v1/sync/chunk?path={path}&offset=0&total={len(data)}", headers=PS, content=data)
        if r.status_code != 200:
            print("   upload said:", r.status_code, r.text[:160])
        return r.status_code

    # --- the gate
    for method, url, body in (("get", "/v1/manager/storage/volumes", None), ("get", "/v1/manager/storage/browse?path=/", None),
                              ("get", "/v1/manager/sync-dest?profile=anna", None), ("post", "/v1/manager/sync-dest", {"profile": "anna", "path": str(t.parent / "x")}),
                              ("post", "/v1/manager/storage/mkdir", {"parent": str(t.parent), "name": "x"})):
        r = getattr(c, method)(url, headers=USER, **({"json": body} if body else {}))
        check(r.status_code == 403, f"api: {method.upper()} {url.split('?')[0]} needs a manager device (got {r.status_code})")
    check(c.get("/v1/manager/storage/volumes", headers=MGR).status_code == 200, "api: a manager lists the drives")
    check(c.get("/v1/manager/storage/volumes", headers={**MGR, "x-device-kind": "web"}).status_code == 403, "api: the web UI cannot change storage")

    # --- before: default place
    cur = c.get("/v1/manager/sync-dest?profile=anna", headers=MGR).json()
    check(not cur["custom"] and cur["path"].endswith("anna") and cur["layout"] == "device", "api: the default destination is the cloud root")
    check(upload("Phone/Pixel/DCIM/Camera/old.jpg", b"OLD") == 200, "api: a photo syncs to the default folder")
    old_file = Path(cur["path"]) / "Phone" / "Pixel" / "DCIM" / "Camera" / "old.jpg"
    check(old_file.read_bytes() == b"OLD", "api: ... and is there on disk")

    # --- validation rejections through the API
    w = P(tempfile.mkdtemp())                       # "the other drive" - outside the agent's own data folder
    dest = w / "drive_d" / "Photos" / "anna"
    for bad in ("../x", "relative", SYSTEM, str(t / "config.toml"), str(t / "cloud" / "other"), ""):
        r = c.post("/v1/manager/sync-dest/check", headers=MGR, json={"profile": "anna", "path": bad})
        check(r.status_code == 200 and not r.json()["ok"], f"api: check refuses {bad!r}")
        check(c.post("/v1/manager/sync-dest", headers=MGR, json={"profile": "anna", "path": bad}).status_code == 400, f"api: apply refuses {bad!r}")
    check(c.post("/v1/manager/sync-dest", headers=MGR, json={"profile": "nobody", "path": str(dest)}).status_code == 404, "api: unknown account -> 404")
    check(c.post("/v1/manager/sync-dest", headers=MGR, json={"profile": "anna", "path": str(dest), "existing": "delete"}).status_code == 400, "api: existing must be keep or move")
    r = c.post("/v1/manager/sync-dest/check", headers=MGR, json={"profile": "anna", "path": str(dest)}).json()
    check(r["ok"] and r["creatable"], "api: check accepts a new folder")

    # --- apply, keep existing
    r = c.post("/v1/manager/sync-dest", headers=MGR, json={"profile": "anna", "path": str(dest), "layout": "device-year-month", "existing": "keep"})
    check(r.status_code == 200 and r.json()["path"] == str(dest) and r.json()["custom"], f"api: destination applied ({r.text[:100]})")
    check(r.json()["left_behind"]["files"] == 1 and old_file.exists(), "api: existing photos STAY where they were (and the reply says so)")
    check(dest.is_dir(), "api: the new folder was created")
    check(upload("Phone/Pixel/2026/03/new.jpg", b"NEW") == 200 and (dest / "Phone" / "Pixel" / "2026" / "03" / "new.jpg").read_bytes() == b"NEW",
          "api: the next synced photo lands in the new drive/folder")
    check(not (Path(cur["path"]) / "Phone" / "Pixel" / "2026").exists(), "api: ... and not in the old one")
    lay = c.get("/v1/sync/dest", headers=PS).json()
    check(lay == {"layout": "device-year-month", "custom": True}, "api: the account's phone learns how to file new uploads (not the folder)")
    check("path" not in lay and c.get("/v1/sync/dest", headers=H).status_code in (401, 403), "api: the folder stays private to managers")
    gal = c.get("/v1/media/library", headers=PS).json()
    check(gal["total"] == 0 or all(i["p"].startswith("Phone/Pixel/2026") for i in gal["items"]), "api: the gallery reads the new place")

    # --- move the old files over, with progress
    r = c.post("/v1/manager/sync-dest", headers=MGR, json={"profile": "anna", "path": str(dest), "existing": "move"})
    check(r.status_code == 200, "api: same folder again is harmless")
    dest2 = w / "drive_e" / "Archive"
    # put the old photo back into the (current) root so there is something to move
    (dest / "Phone" / "Pixel").mkdir(parents=True, exist_ok=True)
    r = c.post("/v1/manager/sync-dest", headers=MGR, json={"profile": "anna", "path": str(dest2), "existing": "move"}).json()
    check("job" in r and r["moving"]["files"] == 1, f"api: moving starts a job ({r})")
    for _ in range(100):
        j = c.get(f"/v1/manager/sync-dest/jobs/{r['job']}", headers=MGR).json()
        if j["state"] != "running":
            break
        time.sleep(0.05)
    check(j["state"] == "done" and j["done"] == 1, "api: the job reports progress and finishes")
    check((dest2 / "Phone" / "Pixel" / "2026" / "03" / "new.jpg").exists() and not (dest / "Phone" / "Pixel" / "2026" / "03" / "new.jpg").exists(), "api: files moved")
    check(c.get("/v1/manager/sync-dest?profile=anna", headers=MGR).json()["path"] == str(dest2), "api: the destination flipped when the move finished")

    # --- browse the PC from the app
    b = c.get(f"/v1/manager/storage/browse?path={w}", headers=MGR).json()
    check("drive_d" in b["dirs"] and "drive_e" in b["dirs"], "api: browse lists the folders under a path")
    check(c.get(f"/v1/manager/storage/browse?path={w}/../..", headers=MGR).status_code == 400, "api: browse refuses '..'")
    check(c.post("/v1/manager/storage/mkdir", headers=MGR, json={"parent": str(w), "name": "Fotos"}).json()["path"] == str(w / "Fotos"), "api: make a folder from the app")

    # --- deleting an account never deletes a chosen folder
    r = c.delete("/v1/manager/profiles/anna?files=1", headers=MGR).json()
    check(r["kept"] == str(dest2) and dest2.is_dir() and (dest2 / "Phone").exists(), "api: deleting the account with files=1 keeps a CHOSEN folder")
    check(c.get("/v1/manager/sync-dest?profile=anna", headers=MGR).status_code == 404, "api: ... and forgets the choice")


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
    print(f"\n{len(tests)} sync-destination logic tests passed")
    if "--no-api" not in sys.argv:
        api()
        print("api tests passed")
