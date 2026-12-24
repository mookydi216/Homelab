"""Route tests for the no-download manga liked / want-to-read shelf.

Run standalone so the temporary agent config never leaks into other test modules (they pollute each
other's globals in this suite).
"""
from __future__ import annotations

import subprocess
import sys


def test_manga_likes_routes_script() -> None:
    subprocess.run([sys.executable, __file__], check=True, timeout=120)


def main() -> None:
    import os
    import tempfile
    from pathlib import Path

    tmp = Path(tempfile.mkdtemp())
    (tmp / "config.toml").write_text('name = "TestServer"\ntoken = "testtoken"\n')
    os.environ["HOMELAB_AGENT_CONFIG"] = str(tmp / "config.toml")
    os.environ["HOMELAB_ACCESS"] = str(tmp / "access.json")
    os.environ["HOMELAB_SECURITY"] = str(tmp / "security.json")
    os.environ["HOMELAB_PROFILES"] = str(tmp / "profiles.json")
    os.environ["HOMELAB_CLOUD"] = str(tmp / "cloud")

    import server_app as agent  # noqa: PLC0415
    agent.load_routes()
    import manga  # noqa: PLC0415
    from fastapi.testclient import TestClient  # noqa: PLC0415

    def check(cond: bool, msg: str) -> None:
        if not cond:
            raise SystemExit(f"FAIL: {msg}")
        print(f"  ok  {msg}")

    c = TestClient(agent.app)
    H = {"authorization": "Bearer testtoken", "x-device-id": "test-device", "x-device-kind": "phone"}
    manga._st["likes"] = {}
    manga._save = lambda: None
    manga.download = lambda *a, **k: (_ for _ in ()).throw(AssertionError("liking must never download"))
    manga.follow = lambda *a, **k: (_ for _ in ()).throw(AssertionError("liking must never follow"))

    r = c.post("/v1/manga/likes", headers=H, json={
        "id": "weebcentral:01J76XY8YF0SQ6YVAF9H0D2AW1", "title": "No Game No Life", "status": "want"})
    check(r.status_code == 200, "POST /v1/manga/likes saves a namespaced series")
    saved = r.json()["saved"]
    check(saved["key"] == "weebcentral:01J76XY8YF0SQ6YVAF9H0D2AW1" and saved["status"] == "want",
          "the server keeps the source prefix and the want-to-read status")

    rows = c.get("/v1/manga/likes", headers=H)
    check(rows.status_code == 200 and len(rows.json()["items"]) == 1, "GET /v1/manga/likes returns the shelf")

    changed = c.post("/v1/manga/likes/status", headers=H,
                     json={"key": saved["key"], "status": "liked"})
    check(changed.status_code == 200 and changed.json()["saved"]["status"] == "liked",
          "POST /v1/manga/likes/status changes liked / want")

    check(c.post("/v1/manga/likes/status", headers=H,
                 json={"key": saved["key"], "status": "downloading"}).status_code == 400,
          "an unknown status is refused")

    removed = c.post("/v1/manga/likes/remove", headers=H, json={"key": saved["key"]})
    check(removed.status_code == 200 and removed.json()["removed"] is True,
          "POST /v1/manga/likes/remove removes only the saved row")
    check(c.get("/v1/manga/likes", headers=H).json()["items"] == [], "the shelf is empty after removal")


if __name__ == "__main__":
    main()
