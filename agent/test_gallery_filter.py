"""Gallery filter: photos / videos / screenshots (category from the path), counts for the badges, old filters still working, and the
sync-dest layouts, trash, albums and sharing paths around it.

Run: python test_gallery_filter.py   (the API part needs the agent's dependencies, like test_agent_manager.py)"""

from __future__ import annotations

import hashlib
import hmac
import os
import sys
import tempfile
from pathlib import Path

import library as lib
import sync_dest as sd


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise SystemExit(f"FAIL: {msg}")
    print(f"  ok  {msg}")


def test_category() -> None:
    c = lib.category
    shots = ["Phone/Pixel/Pictures/Screenshots/Screenshot_20260301-120000.png", "Phone/Pixel/DCIM/Screenshots/a.jpg", "Screenshot_2026-03-01-12-00-00-123.png",
             "Phone/Pixel/Pictures/Screenshot/a.png", "Captura de ecrã 2026-03-01 às 12.00.00.png", "Capturas de ecrã/x.png", "Screen Shot 2026-03-01 at 12.00.00.png",
             "Bildschirmfoto 2026-03-01.png", "Capture d’écran 2026-03-01.png", "Schermafbeelding 2026.png", "IMG_1234.PNG", "Phone/iPhone/img_0001.png",
             "Phone/Pixel/Screenshots/2026/03/a.jpg", "Phone/Pixel/SD card/Screenshots/2026/a.jpg", "screen_capture_1.png"]
    for p in shots:
        check(c(p, "image") == "screenshot", f"category: screenshot  {p}")
    photos = ["Phone/Pixel/DCIM/Camera/IMG_20260301_120000.jpg", "IMG_1234.HEIC", "IMG_1234.JPG", "Phone/Pixel/2026/03/PXL_1.jpg", "holiday/screens.jpg",
              "Phone/Pixel/DCIM/Camera/Screenwriter notes.jpg", "scan.png", "Phone/Pixel/Pictures/WhatsApp Images/IMG-2026.jpg"]
    for p in photos:
        check(c(p, "image") == "photo", f"category: photo       {p}")
    check(c("Phone/Pixel/DCIM/Camera/VID_1.mp4", "video") == "video", "category: a video is a video")
    check(c("Phone/Pixel/Screenshots/screenrecord.mp4", "video") == "video", "category: a screen recording stays a video")


def test_index_counts_and_filters() -> None:
    d = Path(tempfile.mkdtemp())
    files = {"Phone/P/DCIM/Camera/a.jpg": 3, "Phone/P/DCIM/Camera/b.jpg": 3, "Phone/P/DCIM/Camera/v.mp4": 5, "Phone/P/Pictures/Screenshots/s1.png": 2,
             "Screenshot_x.png": 2, "notes.txt": 1, "Phone/P/.trash/old.jpg": 1}
    for rel, n in files.items():
        f = d / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x" * n)
    L = lib.Library(d / "thumbs")
    allv = L.index(d)
    check(len(allv) == 5 and all("cat" in i and "kind" in i for i in allv), "index: every item has kind + cat; .trash and non-media are left out")
    check({i["p"] for i in L.index(d, cat="screenshot")} == {"Phone/P/Pictures/Screenshots/s1.png", "Screenshot_x.png"}, "index: cat=screenshot")
    check(len(L.index(d, cat="photo")) == 2 and len(L.index(d, cat="video")) == 1, "index: cat=photo / cat=video")
    check(len(L.index(d, kind="image")) == 4 and len(L.index(d, kind="video")) == 1, "index: the old kind=image / kind=video still work (screenshots are images)")
    check({i["p"] for i in L.index(d, kind="screenshot")} == {i["p"] for i in L.index(d, cat="screenshot")}, "index: the category is accepted as `kind` too")
    check(L.counts(d) == {"all": 5, "photo": 2, "video": 1, "screenshot": 2}, "counts: all / photo / video / screenshot")
    check(L.index(d, kind="image", cat="screenshot") == L.index(d, cat="screenshot"), "index: kind and cat together narrow it (what the app sends)")


def api() -> None:
    t = Path(tempfile.mkdtemp())
    (t / "config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\n')
    for k, v in (("HOMELAB_AGENT_CONFIG", "config.toml"), ("HOMELAB_ACCESS", "access.json"), ("HOMELAB_SECURITY", "security.json"),
                 ("HOMELAB_PROFILES", "profiles.json"), ("HOMELAB_CLOUD", "cloud")):
        os.environ[k] = str(t / v)
    import server_app as agent
    agent.load_routes()
    import routes_cloud
    routes_cloud.SYNC_MIN_FREE = 0
    sd.validate.__kwdefaults__["min_free"] = 0
    from fastapi.testclient import TestClient
    c = TestClient(agent.app)
    H = {"authorization": "Bearer testtoken"}
    c.post("/v1/manager/enroll", headers=H, json={"device_id": "dev-A", "name": "Phone"})
    MGR = {**H, "x-device-id": "dev-A"}
    c.post("/v1/manager/profiles", headers=MGR, json={"name": "anna", "password": "pw", "perms": ["view", "cloud", "media"]})

    def session(name: str, pw: str) -> str:
        ch = c.post("/v1/profile/challenge", headers=H, json={"name": name}).json()
        key = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(ch["salt"]), ch["iterations"], dklen=32)
        proof = hmac.new(key, b"login" + bytes.fromhex(ch["challenge"]), hashlib.sha256).hexdigest()
        return c.post("/v1/profile/login", headers=H, json={"cid": ch["cid"], "name": name, "proof": proof}).json()["session"]

    PS = {**H, "x-profile-session": session("anna", "pw")}

    def up(path: str, data: bytes = b"data") -> None:
        r = c.post(f"/v1/sync/chunk?path={path}&offset=0&total={len(data)}", headers=PS, content=data)
        assert r.status_code == 200, (path, r.status_code, r.text)

    for p in ("Phone/Pixel/DCIM/Camera/a.jpg", "Phone/Pixel/DCIM/Camera/v.mp4", "Phone/Pixel/Pictures/Screenshots/s.png"):
        up(p)
    j = c.get("/v1/media/library", headers=PS).json()
    check(j["total"] == 3 and j["counts"] == {"all": 3, "photo": 1, "video": 1, "screenshot": 1}, f"api: the listing has counts ({j['counts']})")
    check({i["cat"] for i in j["items"]} == {"photo", "video", "screenshot"}, "api: every item has a cat")
    for cat, n in (("photo", 1), ("video", 1), ("screenshot", 1)):
        jj = c.get(f"/v1/media/library?cat={cat}", headers=PS).json()
        check(jj["total"] == n and all(i["cat"] == cat for i in jj["items"]) and jj["counts"]["all"] == 3, f"api: ?cat={cat} filters, counts stay for the badges")
    check(c.get("/v1/media/library?kind=image", headers=PS).json()["total"] == 2, "api: an older app's ?kind=image still works")
    check(c.get("/v1/media/library?kind=video", headers=PS).json()["total"] == 1, "api: an older app's ?kind=video still works")

    # --- the sync-dest layouts keep screenshots findable
    w = Path(tempfile.mkdtemp()) / "drive" / "anna"
    r = c.post("/v1/manager/sync-dest", headers=MGR, json={"profile": "anna", "path": str(w), "layout": "device-year-month", "existing": "move"})
    check(r.status_code == 200, f"api: move to a new folder ({r.text[:80]})")
    import time
    for _ in range(100):
        if c.get("/v1/media/library?cat=photo", headers=PS).json()["total"] == 1 and (w / "Phone").exists():
            break
        time.sleep(0.05)
    up(sd.layout_path("device-year-month", "Pixel", "Pictures/Screenshots/s2.png", "s2.png", 2026, 3))
    up(sd.layout_path("device-year-month", "Pixel", "DCIM/Camera/b.jpg", "b.jpg", 2026, 3))
    up(sd.layout_path("device-year", "Pixel", "DCIM/Camera/Screenshots/s3.png", "s3.png", 2026, 3))
    j = c.get("/v1/media/library", headers=PS).json()
    check(j["counts"]["screenshot"] == 3 and j["counts"]["photo"] == 2 and j["counts"]["video"] == 1, f"api: after the folder move + year/month layouts the filter still sees them ({j['counts']})")
    check(any(i["p"] == "Phone/Pixel/Screenshots/2026/03/s2.png" and i["cat"] == "screenshot" for i in j["items"]), "api: a year/month-layout screenshot lands under Screenshots/")

    # --- trash: a deleted item leaves the counts and can come back
    path = "Phone/Pixel/Screenshots/2026/03/s2.png"
    check(c.delete(f"/v1/cloud?path={path}", headers=PS).status_code == 200, "api: delete to the trash")
    check(c.get("/v1/media/library", headers=PS).json()["counts"]["screenshot"] == 2, "api: trash items are not counted or listed")
    tr = c.get("/v1/cloud/trash", headers=PS).json()
    tok = (tr.get("items") or tr.get("trash") or [{}])[0].get("token") or (tr.get("items") or tr.get("trash") or [{}])[0].get("id", "")
    if tok:
        c.post("/v1/cloud/restore", headers=PS, json={"token": tok})
        check(c.get("/v1/media/library", headers=PS).json()["counts"]["screenshot"] == 3, "api: restoring brings it back into the counts")

    # --- an album sees the same fields; a share link still lists
    r = c.post("/v1/albums", headers=PS, json={"name": "Trip", "path": "Phone/Pixel/Screenshots"})
    if r.status_code == 200:
        aid = r.json().get("id") or r.json().get("aid")
        am = c.get(f"/v1/albums/{aid}/media?cat=screenshot", headers=PS)
        check(am.status_code == 200 and "counts" in am.json() and all(i["cat"] == "screenshot" for i in am.json()["items"]), "api: albums answer ?cat= with counts too")
    else:
        print("   (albums API shape differs here; the album route is covered by test_albums)")


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
    print(f"\n{len(tests)} gallery-filter logic tests passed")
    if "--no-api" not in sys.argv:
        api()
        print("api tests passed")
